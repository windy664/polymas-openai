//! bareargs —— 「外壳丢失的裸参数块」⇒ 用工具 schema **签名反推**工具名，重建调用。
//!
//! ⭐⭐ 用户 2026-12-07 要求：**修转换层本身，不许逐个形状打补丁**。
//! 生产实证（deepseek-v4.1-flash，12-07 15:13:55）：模型把 `<tool name="run_code">` 外壳整个丢掉，
//! 只剩一串 `<arg key="description" string="true">…</arg>` ⇒ 旧链路认不出调用 ⇒ 判协议坏
//! ⇒ 重发还是同样形状 ⇒ **502，deepseek 直接不可用**。
//!
//! 做法：外壳丢了但**参数名集合还在**，客户端下发的 tools 里每个工具都有 schema
//! ⇒ 用「参数名集合」当签名去匹配：① 全部 key ∈ properties ② required 全给
//! ③ 唯一命中 ⇒ 重建调用。多个命中 ⇒ ambiguous（不猜）；一个不中 ⇒ no_schema_hit。
//!
//! ⛔ 只在「认不出任何调用」的兜底路径上跑，`<tool>` 主路径一个字节都不改。

use regex::Regex;
use std::sync::OnceLock;

use super::tags::{Call, CpIndex, Diag, ToolSpecs, coerce, trim_tag_value};
use crate::protocol::pyjson::{PyDict, PyVal, py_dumps};

macro_rules! re {
    ($cell:ident, $pat:expr) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new($pat).expect("bareargs: 正则写错了"))
    }};
}

fn open_re() -> &'static Regex {
    re!(OPEN_RE, r"(?i)<(arg[a-z]*|parameter)(?-u:\b)([^>]*)>")
}

fn close_re() -> &'static Regex {
    re!(CLOSE_RE, r"(?i)</(?:arg[a-z]*|parameter)\s*>")
}

fn all_close_re() -> &'static Regex {
    re!(ALL_CLOSE_RE, r"(?i)</(?:arg[a-z]*|parameter)\s*>")
}

fn attr_re() -> &'static Regex {
    re!(
        ATTR_RE,
        r#"([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#
    )
}

fn tail_tool_re() -> &'static Regex {
    re!(TAIL_TOOL_RE, r"(?i)</tool\s*>[ \t\r\n]*$")
}

fn any_tool_open_re() -> &'static Regex {
    re!(ANY_TOOL_OPEN_RE, r"(?i)<tool(?-u:\b)[^>]*>")
}

fn tail_after_orphan_re() -> &'static Regex {
    re!(TAIL_AFTER_ORPHAN_RE, r"(?i)^[ \t\r\n]*</tool\s*>")
}

/// JS `String.prototype.trim()`：Unicode 空白 **外加 U+FEFF**（Rust 的 trim 不认 BOM）
fn js_trim(s: &str) -> &str {
    s.trim_matches(|c: char| c.is_whitespace() || c == '\u{feff}')
}

fn attr_name(attrs: &str) -> String {
    for cap in attr_re().captures_iter(attrs) {
        let k = cap.get(1).map(|m| m.as_str()).unwrap_or("");
        if k == "name" || k == "key" {
            return cap
                .get(2)
                .or_else(|| cap.get(3))
                .or_else(|| cap.get(4))
                .map(|m| m.as_str())
                .unwrap_or("")
                .to_owned();
        }
    }
    String::new()
}

struct RawArg {
    key: String,
    raw: String,
    span: (usize, usize),
}

struct ScanArgs {
    args: Vec<RawArg>,
    unclosed: bool,
    orphans: Vec<(usize, usize)>,
}

/// 扫出全部裸参数块（一个参数没闭合 ⇒ 整体放弃，半截命令不许执行）
fn scan_args(text: &str) -> ScanArgs {
    let mut args: Vec<RawArg> = Vec::new();
    let mut consumed: Vec<usize> = Vec::new();
    for cap in open_re().captures_iter(text) {
        let whole = cap.get(0).expect("group 0");
        let key = attr_name(cap.get(2).map(|m| m.as_str()).unwrap_or(""));
        let open_end = whole.end();
        let after = &text[open_end..];
        let Some(cm) = close_re().find(after) else {
            return ScanArgs {
                args: Vec::new(),
                unclosed: true,
                orphans: Vec::new(),
            };
        };
        if key.is_empty() {
            return ScanArgs {
                args: Vec::new(),
                unclosed: true,
                orphans: Vec::new(),
            };
        }
        let raw = trim_tag_value(&after[..cm.start()]).to_owned();
        let close_start = open_end + cm.start();
        let close_end = open_end + cm.end();
        args.push(RawArg {
            key,
            raw,
            span: (whole.start(), close_end),
        });
        consumed.push(close_start);
    }
    // ② 所有 </arg…> 里没被上面配对消耗掉的 = 孤儿闭合
    let mut orphans: Vec<(usize, usize)> = Vec::new();
    for m in all_close_re().find_iter(text) {
        if !consumed.contains(&m.start()) {
            orphans.push((m.start(), m.end()));
        }
    }
    ScanArgs {
        args,
        unclosed: false,
        orphans,
    }
}

/// 孤儿闭合前面的**裸文本**当参数值：从最近的空行之后切（正文一段、命令一段）。
fn orphan_value_of(text: &str, o: (usize, usize)) -> (Option<String>, Option<(usize, usize)>) {
    let head = &text[..o.0];
    let from = match head.rfind("\n\n") {
        Some(cut) => cut + 2,
        None => 0,
    };
    let val = js_trim(&head[from..]);
    if val.is_empty() {
        return (None, None);
    }
    let mut end = o.1;
    if let Some(t) = tail_after_orphan_re().find(&text[o.1..]) {
        end = o.1 + t.end();
    }
    (Some(val.to_owned()), Some((from, end)))
}

/// 尾部「裸 `</tool>`」区间（开标签早就丢了）。
fn tail_tool_span(text: &str) -> Option<(usize, usize)> {
    let m = tail_tool_re().find(text)?;
    // 开标签存在（`<tool …>` 在它前面）⇒ 不是裸的，不动
    if any_tool_open_re().is_match(&text[..m.start()]) {
        return None;
    }
    Some((m.start(), m.end()))
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct BareRecover {
    pub calls: Vec<Call>,
    /// 裸参数块在原文里的区间（**码点**下标）
    pub spans: Vec<(usize, usize)>,
    /// 收集到的参数名（按出现顺序，去重）
    pub keys: Vec<String>,
    /// "" = 重建成功；否则是原因（no_args / ambiguous / no_schema_hit / arg_unclosed / missing_required）
    pub reason: String,
    /// 是否有至少一个工具的 properties 覆盖了全部 key（判定「确实是调用意图」）
    pub matched: bool,
}

/// 裸参数块 ⇒ 重建调用。
pub fn recover_bare_calls(
    text: &str,
    allowed: &[String],
    specs: &ToolSpecs,
    diag: &mut Diag,
) -> BareRecover {
    let idx = CpIndex::new(text);
    let mut out = BareRecover::default();
    if text.is_empty() {
        out.reason = "no_args".into();
        return out;
    }
    let scan = scan_args(text);
    if scan.unclosed {
        out.reason = "arg_unclosed".into();
        return out;
    }
    if scan.args.is_empty() {
        out.reason = "no_args".into();
        return out;
    }
    let mut keys: Vec<String> = Vec::new();
    for a in &scan.args {
        if !keys.contains(&a.key) {
            keys.push(a.key.clone());
        }
    }
    out.keys = keys.clone();

    // ⭐ 孤儿闭合 ⇒ 首参开标签丢了。先把它当候选值。
    let mut orphan: (Option<String>, Option<(usize, usize)>) = (None, None);
    if let Some(last) = scan.orphans.last() {
        orphan = orphan_value_of(text, *last);
    }

    // ⭐ 签名匹配：全部 key ∈ properties，且 required 全给
    let mut hits: Vec<String> = Vec::new();
    let mut loose: Vec<String> = Vec::new();
    for name in allowed {
        let Some(spec) = specs.get(name) else {
            continue;
        };
        if spec.props.is_empty() {
            continue; // 没 schema 的工具不参与反推（不许瞎猜）
        }
        let all_known = keys.iter().all(|k| spec.prop_type(k).is_some());
        if !all_known {
            continue;
        }
        loose.push(name.clone());
        if spec.required.iter().all(|r| keys.contains(r)) {
            hits.push(name.clone());
        }
    }
    out.matched = !loose.is_empty();

    // ⭐⭐ 孤儿闭合补缺：命名参数已对上、但**恰好只差一个必填字符串参数** ⇒ 用那段裸文本
    let mut orphan_key = String::new();
    if hits.is_empty()
        && loose.len() == 1
        && let Some(val) = &orphan.0
    {
        let nm = &loose[0];
        let sp = &specs[nm];
        let unfilled: Vec<&String> = sp.required.iter().filter(|r| !keys.contains(r)).collect();
        let ty = if unfilled.len() == 1 {
            sp.prop_type(unfilled[0]).unwrap_or("any").to_owned()
        } else {
            String::new()
        };
        if unfilled.len() == 1 && (ty == "string" || ty == "any") {
            hits.push(nm.clone());
            orphan_key = unfilled[0].clone();
            let _ = val;
        }
    }

    if hits.len() == 1 {
        let name = hits[0].clone();
        let spec = &specs[&name];
        let mut args = PyDict::new();
        for a in &scan.args {
            let ty = spec.prop_type(&a.key).unwrap_or("any").to_owned();
            let where_ = format!("{name}.{}", a.key);
            let v: PyVal = coerce(&a.raw, &ty, diag, &where_);
            args.set(a.key.clone(), v);
        }
        if !orphan_key.is_empty()
            && let Some(val) = &orphan.0
        {
            let ty = spec.prop_type(&orphan_key).unwrap_or("any").to_owned();
            let where_ = format!("{name}.{orphan_key}");
            let v: PyVal = coerce(val, &ty, diag, &where_);
            args.set(orphan_key.clone(), v);
            diag.note("bare_orphan_arg", &format!("{name}.{orphan_key}"));
        }
        out.calls.push(Call {
            name: name.clone(),
            args: py_dumps(&PyVal::Dict(args)).expect("dumps 不会失败"),
        });
        out.spans = scan
            .args
            .iter()
            .map(|a| (idx.of(a.span.0), idx.of(a.span.1)))
            .collect();
        if !orphan_key.is_empty()
            && let Some((s, e)) = orphan.1
        {
            out.spans.push((idx.of(s), idx.of(e)));
        }
        if let Some((s, e)) = tail_tool_span(text) {
            out.spans.push((idx.of(s), idx.of(e)));
        }
        return out;
    }

    if hits.len() > 1 || loose.len() > 1 {
        out.reason = "ambiguous".into();
        // ambiguous 也确认是调用意图 ⇒ 区间照给（剥掉残片，别把标签喂回历史）
        out.spans = scan
            .args
            .iter()
            .map(|a| (idx.of(a.span.0), idx.of(a.span.1)))
            .collect();
        return out;
    }

    if loose.len() == 1 {
        // 参数名对得上某个工具，但它的必填参数没给全 ⇒ 半截命令不许执行
        out.reason = "missing_required".into();
        out.spans = scan
            .args
            .iter()
            .map(|a| (idx.of(a.span.0), idx.of(a.span.1)))
            .collect();
        return out;
    }

    out.reason = "no_schema_hit".into();
    out
}
