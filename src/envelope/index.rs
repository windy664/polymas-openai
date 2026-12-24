//! index —— 协议 v2 总入口：`parse_agent_reply` / `parse_agent_reply_safe`。
//!
//! ⭐ 入向**并联全收**（2026-12-07 用户拍板：「上游给你的不论什么协议，你都收」）：
//! 三个协议库（`<tool>` 标签 / 各家原生信封 / 裸参数签名反推）**都跑**，
//! 只要某一个解析出可派发的调用就派发；**不因为另一个库认不出或拒派就把整轮判成坏**。
//!
//! ⛔ 协议失败**不许**往正文里写网关说明（opencode 会把它当 assistant 正文存进历史）：
//! 失败只记 diag（进日志）；正文一个字节都不加。

use indexmap::IndexMap;
use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;

use super::bareargs::recover_bare_calls;
use super::native::extract_native_calls;
use super::repair::repair_answer;
use super::tags::{Call, Diag, ToolSpecs, extract_tag_calls, strip_all_tag_blocks, strip_spans};
use crate::protocol::pyjson::{PyNum, PyVal, py_rstrip, py_strip};

// ── diag（可观测出口：混合类型的键值表）──────────────────────────────────

/// 解析过程的可观测账目。值是 `PyVal`（字符串 / 布尔 / 整数 / 字符串数组 / 小对象）。
#[derive(Debug, Clone, Default, PartialEq)]
pub struct JsonDiag(pub IndexMap<String, PyVal>);

impl JsonDiag {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn get(&self, k: &str) -> Option<&PyVal> {
        self.0.get(k)
    }

    pub fn contains(&self, k: &str) -> bool {
        self.0.contains_key(k)
    }

    pub fn set(&mut self, k: &str, v: PyVal) {
        self.0.insert(k.to_owned(), v);
    }

    pub fn set_str(&mut self, k: &str, v: &str) {
        self.set(k, PyVal::Str(v.to_owned()));
    }

    pub fn set_bool(&mut self, k: &str, v: bool) {
        self.set(k, PyVal::Bool(v));
    }

    pub fn set_int(&mut self, k: &str, v: usize) {
        self.set(k, PyVal::Num(PyNum::from_i64(v as i64)));
    }

    pub fn set_strs(&mut self, k: &str, v: &[String]) {
        self.set(
            k,
            PyVal::List(v.iter().map(|s| PyVal::Str(s.clone())).collect()),
        );
    }

    /// TS `setDefault`：键不存在才写
    pub fn set_default(&mut self, k: &str, v: PyVal) {
        self.0.entry(k.to_owned()).or_insert(v);
    }

    /// 把 tags / native 的字符串数组账目并进来（同一键去重追加）
    pub fn merge(&mut self, other: &Diag) {
        for (k, vals) in other.0.iter() {
            let entry = self
                .0
                .entry(k.clone())
                .or_insert_with(|| PyVal::List(Vec::new()));
            if let PyVal::List(list) = entry {
                for v in vals {
                    let existing = PyVal::Str(v.clone());
                    if !list.contains(&existing) {
                        list.push(existing);
                    }
                }
            }
        }
    }
}

// ── 平台装饰剥离 ─────────────────────────────────────────────────────────

/// Python `\s` 的字符类（**不能用 JS/Rust 的 `\s`**：少了 `\x1c`-`\x1f` 会漏、多了 `\ufeff` 会误伤）
const PY_S_CLASS: &str = concat!(
    "[\\t\\n\\u{0b}\\u{0c}\\r \\u{1c}\\u{1d}\\u{1e}\\u{1f}\\u{85}\\u{a0}",
    "\\u{1680}\\u{2000}-\\u{200a}\\u{2028}\\u{2029}\\u{202f}\\u{205f}\\u{3000}]"
);

macro_rules! re {
    ($cell:ident, $pat:expr) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new($pat).expect("index: 正则写错了"))
    }};
}

macro_rules! re_fmt {
    ($cell:ident, $($arg:tt)*) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new(&format!($($arg)*)).expect("index: 正则写错了"))
    }};
}

fn decor_span_re() -> &'static Regex {
    re_fmt!(
        DECOR_SPAN_RE,
        "(?:<br{ws}*/?>{ws}*)?<span[^>]*>{ws}*（AI生成）{ws}*</span>",
        ws = PY_S_CLASS
    )
}

fn decor_bare_re() -> &'static Regex {
    re_fmt!(
        DECOR_BARE_RE,
        "(?:<br{ws}*/?>{ws}*)?（AI生成）",
        ws = PY_S_CLASS
    )
}

fn decor_tail_re() -> &'static Regex {
    //: TS 用的是 `(?=\\n?$)` 前瞻；Rust 没有前瞻 ⇒ 用 `$` 等价（实测两者对末尾空白 br 的结果一致）
    re_fmt!(
        DECOR_TAIL_RE,
        "(?:{ws}*<br{ws}*/?>{ws}*)+$",
        ws = PY_S_CLASS
    )
}

/// strip_provider_decoration：只去「（AI生成）」这一段装饰，不碰其它 HTML
pub fn strip_provider_decoration(s: &str) -> String {
    if s.is_empty() {
        return s.to_owned();
    }
    let out = decor_span_re().replace_all(s, "").into_owned();
    let out = decor_bare_re().replace_all(&out, "").into_owned();
    let out = decor_tail_re().replace_all(&out, "").into_owned();
    py_rstrip(&out).to_owned()
}

// ── trace：正文里「有调用意图但外壳丢了」的探测 ───────────────────────────

fn trace_open_re() -> &'static Regex {
    // ⚠️ 不要求 `>`（上游病态输出通篇没有 >）；属性区限长 2000 防贪婪回溯
    re!(
        TRACE_OPEN_RE,
        r"(?i)<(arg[a-z]*|parameter)(?-u:\b)([^>]{0,2000})"
    )
}

fn trace_attr_re() -> &'static Regex {
    re!(
        TRACE_ATTR_RE,
        r#"(?i)(?-u:\b)(?:name|key)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#
    )
}

fn trace_ident_re() -> &'static Regex {
    re!(TRACE_IDENT_RE, r"^[A-Za-z_][A-Za-z0-9_.-]*$")
}

/// 找到一处「真调用意图」的参数**开**标签 ⇒ 返回标签名；没有 ⇒ `""`。
///
/// ⛔ 三条硬条件（防止误伤正文里的「提到」）：① 标签名必须是 arg… / parameter（收尾不算）
/// ② 属性 name/key 的值必须是**真实标识符**（`name=…` 这种带省略号的不算）
/// ③ 不能落在反引号里（摘要里把标签写在反引号内 = 提及）
pub fn trace_tag_of(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    for m in trace_open_re().captures_iter(text) {
        let whole = m.get(0).expect("group 0");
        let attrs = m.get(2).map(|g| g.as_str()).unwrap_or("");
        let Some(am) = trace_attr_re().captures(attrs) else {
            continue;
        };
        let val = am
            .get(1)
            .or_else(|| am.get(2))
            .or_else(|| am.get(3))
            .map(|g| g.as_str())
            .unwrap_or("");
        if !trace_ident_re().is_match(val) {
            continue;
        }
        let ticks = text[..whole.start()].matches('\u{60}').count();
        if ticks % 2 == 1 {
            continue;
        }
        return m
            .get(1)
            .map(|g| g.as_str().to_lowercase())
            .unwrap_or_default();
    }
    String::new()
}

// ── 解析入口 ────────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq)]
pub enum ParseOutcome {
    Calls(Vec<Call>),
    Text(String),
}

impl ParseOutcome {
    pub fn kind(&self) -> &'static str {
        match self {
            Self::Calls(_) => "calls",
            Self::Text(_) => "text",
        }
    }
}

fn dedupe(calls: Vec<Call>, seen: &mut HashSet<String>) -> Vec<Call> {
    let mut out = Vec::new();
    for c in calls {
        let key = format!("{}\u{0}{}", c.name, c.args);
        if seen.insert(key) {
            out.push(c);
        }
    }
    out
}

/// parse_agent_reply：解析上游答复 ⇒ Calls 或 Text；diag 是可观测出口。
pub fn parse_agent_reply(
    answer: &str,
    allowed: &[String],
    diag: &mut JsonDiag,
    specs: Option<&ToolSpecs>,
    repair: bool,
) -> ParseOutcome {
    let cleaned = strip_provider_decoration(answer);
    let raw = py_strip(&cleaned);
    diag.set_default("kind", PyVal::Str("text".into()));
    diag.set_default("proto_broken", PyVal::Bool(false));
    diag.set_default("truncated", PyVal::Bool(false));
    diag.set_default("stripped", PyVal::Bool(false));

    // ⭐ 协议自我修复（只修有证据的形状问题）；纪律③：修过必须留痕
    let fixed = repair_answer(raw, repair);
    if fixed.normalized > 0 {
        diag.set_int("proto_normalized", fixed.normalized);
    }
    if fixed.fixed_tags > 0 || fixed.closed_args > 0 || fixed.closed_blocks > 0 {
        let mut obj = crate::protocol::pyjson::PyDict::new();
        obj.set("tags", PyVal::Num(PyNum::from_i64(fixed.fixed_tags as i64)));
        obj.set(
            "args",
            PyVal::Num(PyNum::from_i64(fixed.closed_args as i64)),
        );
        obj.set(
            "blocks",
            PyVal::Num(PyNum::from_i64(fixed.closed_blocks as i64)),
        );
        diag.set("proto_repaired", PyVal::Dict(obj));
    }
    let text = fixed.text.as_str();

    let empty_specs = ToolSpecs::new();
    let sp: &ToolSpecs = specs.unwrap_or(&empty_specs);
    let mut notes = Diag::new();

    // ⭐ 并联全收：三个协议库都跑
    let r = extract_tag_calls(text, allowed, sp, &mut notes);
    let nv = extract_native_calls(text, allowed, sp, &mut notes);
    if !nv.families.is_empty() {
        diag.set_strs("native_family", &nv.families);
    }

    // 合并去重：同名 + 参数逐字相同 ⇒ 只留一份
    let mut seen: HashSet<String> = HashSet::new();
    let mut merged: Vec<Call> = dedupe(r.calls.clone(), &mut seen);
    merged.extend(dedupe(nv.calls.clone(), &mut seen));

    if !merged.is_empty() {
        diag.set("kind", PyVal::Str("calls".into()));
        if !r.calls.is_empty() {
            diag.set_int("tag_calls", r.calls.len());
        }
        if !nv.calls.is_empty() {
            diag.set_int("native_calls", nv.calls.len());
        }
        let mut spans: Vec<(usize, usize)> = r.spans.clone();
        spans.extend(nv.spans.iter().copied());
        let without_blocks = strip_spans(text, &spans);
        diag.set_str("answer_text", &strip_all_tag_blocks(&without_blocks));
        // ⛔ 有调用可派发、但尾部还有一块没闭合 ⇒ 不许静默
        if nv.truncated {
            diag.set_int("native_tail_truncated", 1);
        }
        if r.truncated {
            diag.set_int("tag_tail_truncated", 1);
        }
        diag.merge(&notes);
        return ParseOutcome::Calls(merged);
    }

    if !nv.blocked.is_empty() || nv.truncated {
        diag.set_bool("proto_broken", true);
        if nv.truncated {
            diag.set_bool("truncated", true);
        }
        let shape = if nv.blocked.is_empty() {
            "native_truncated".to_owned()
        } else {
            nv.blocked[0].reason.clone()
        };
        diag.set_str("proto_shape", &shape);
        let names: Vec<String> = nv.blocked.iter().take(5).map(|b| b.name.clone()).collect();
        diag.set_strs("tool_names", &names);
        diag.merge(&notes);
        return ParseOutcome::Text(strip_all_tag_blocks(&strip_spans(text, &nv.spans)));
    }

    if !r.blocked.is_empty() || r.truncated {
        diag.set_bool("proto_broken", true);
        if r.truncated {
            diag.set_bool("truncated", true);
        }
        let shape = if r.blocked.is_empty() {
            "truncated_tag".to_owned()
        } else {
            r.blocked[0].reason.clone()
        };
        diag.set_str("proto_shape", &shape);
        let names: Vec<String> = r.blocked.iter().take(5).map(|b| b.name.clone()).collect();
        diag.set_strs("tool_names", &names);
        diag.merge(&notes);
        return ParseOutcome::Text(strip_all_tag_blocks(&strip_spans(text, &r.spans)));
    }

    // ⭐ 转换层兜底：认不出任何调用，但答复里**确实有配对意图的参数标签** ⇒ 判协议坏，
    //    绝不许静默当正文；能按签名反推就重建，不能也**不许 502**（降级 + 留痕）。
    let trace = trace_tag_of(text);
    if !trace.is_empty() {
        diag.set_str("proto_shape", "trace_no_call");
        diag.set_str("proto_trace", &trace);
        let rec = recover_bare_calls(text, allowed, sp, &mut notes);
        let keys: Vec<String> = rec.keys.iter().take(8).cloned().collect();
        diag.set_strs("bare_keys", &keys);
        if !rec.calls.is_empty() {
            diag.set("kind", PyVal::Str("calls".into()));
            diag.set_int("bare_calls", rec.calls.len());
            diag.set_str("proto_recovered", "bare_args");
            diag.set_bool("proto_broken", false);
            let without_blocks = strip_spans(text, &rec.spans);
            diag.set_str("answer_text", &strip_all_tag_blocks(&without_blocks));
            diag.merge(&notes);
            return ParseOutcome::Calls(rec.calls);
        }
        diag.set_bool("proto_broken", true);
        diag.set_str("proto_rescue", &rec.reason);
        diag.set_bool("proto_degraded", true);
        diag.merge(&notes);
        // 只有「参数名确实落在某个工具的 schema 里」才敢剥
        if rec.matched {
            return ParseOutcome::Text(strip_all_tag_blocks(&strip_spans(text, &rec.spans)));
        }
        return ParseOutcome::Text(text.to_owned());
    }

    // 没有任何 <tool> 标签 ⇒ 整段就是回答正文 ⛔ 一个字都不动
    diag.merge(&notes);
    ParseOutcome::Text(text.to_owned())
}

/// parse_agent_reply_safe：兜底不许伪装成功（剥掉残片 + 记 diag；⛔ 不往正文拼网关说明）
pub fn parse_agent_reply_safe(
    answer: &str,
    allowed: &[String],
    diag: &mut JsonDiag,
    specs: Option<&ToolSpecs>,
    repair: bool,
) -> ParseOutcome {
    let out = parse_agent_reply(answer, allowed, diag, specs, repair);
    if matches!(out, ParseOutcome::Calls(_)) {
        return out;
    }
    let broken = matches!(diag.get("proto_broken"), Some(PyVal::Bool(true)));
    if broken {
        diag.set_bool("stripped", true);
        let text = match out {
            ParseOutcome::Text(t) => t,
            ParseOutcome::Calls(_) => String::new(),
        };
        return ParseOutcome::Text(text);
    }
    out
}
