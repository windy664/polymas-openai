//! tags —— 协议 v2：`<tool name="工具名">` 标签信封 + 自由文本参数。
//!
//! TS `src/protocol/tags.ts`（393 行）的逐条移植。规则**按生产实证**长出来，
//! 每一条都保留了 TS 注释里的时间与现象 —— 别凭直觉「顺手放宽」：
//! 删一条容忍规则 = 用户看到「说一半停住了」；多加一条 = 把正文整段吃掉。
//!
//! ## 参数识别兜底顺序（判不出来就拒派，绝不静默派错）
//! ① `<tool>` 上的属性（name 除外） ② `<arg name="k">…</arg>`（覆盖①）
//! ③ body 本身是 JSON 对象 ④ 工具有且仅有一个参数 ⑤ 有且仅有一个必填参数
//!
//! ## 与 TS 的两处**口径差异**（有意，且已写进判据）
//! - span 用**码点**下标（TS 是 UTF-16 下标）⇒ 含 emoji 的正文两边也能对上；
//!   期望表已由生成器换算成码点。
//! - 返回值用 Rust 结构体而不是 `{ok}` 对象。
//!
//! 判据：`tools/gen_tag_vectors.mjs` 用 **TS 实现**产出期望表
//! （`tools/fixtures/tag_vectors.json`：44 条合成 + corpus 199 条），
//! 对拍见 `rs/tests/tag_vectors.rs`。

use std::sync::OnceLock;

use regex::Regex;

use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps, py_loads, py_strip};

// ── 返回类型 ────────────────────────────────────────────────────────────

/// 一次工具调用：`(名字, 参数 JSON 串)`，参数串与 Python `json.dumps` 逐字一致。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Call {
    pub name: String,
    pub args: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Blocked {
    pub name: String,
    pub reason: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct TagParse {
    pub calls: Vec<Call>,
    /// 认出了标签块但**不能派发**（白名单外 / 参数判不出来 / 截断）
    pub blocked: Vec<Blocked>,
    pub truncated: bool,
    /// 要从正文里剥掉的区间（**码点**下标，[start, end)）
    pub spans: Vec<(usize, usize)>,
}

/// 诊断账目：同一个键下**去重**追加（TS `noteList`）。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Diag(pub indexmap::IndexMap<String, Vec<String>>);

impl Diag {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn note(&mut self, key: &str, value: &str) {
        let list = self.0.entry(key.to_owned()).or_default();
        if !list.iter().any(|v| v == value) {
            list.push(value.to_owned());
        }
    }

    pub fn get(&self, key: &str) -> Option<&[String]> {
        self.0.get(key).map(|v| v.as_slice())
    }

    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

/// 工具参数规格：props 保持 schema 里的**声明顺序**（④ 取第一个用得到）。
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct ToolSpec {
    pub props: Vec<(String, String)>,
    pub required: Vec<String>,
}

impl ToolSpec {
    pub fn prop_type(&self, key: &str) -> Option<&str> {
        self.props
            .iter()
            .find(|(k, _)| k == key)
            .map(|(_, t)| t.as_str())
    }
}

pub type ToolSpecs = indexmap::IndexMap<String, ToolSpec>;

// ── 从客户端 tools 里取规格 ──────────────────────────────────────────────

fn fn_of(t: &PyVal) -> Option<&PyDict> {
    match t {
        PyVal::Dict(d) => Some(match d.get("function") {
            Some(PyVal::Dict(f)) => f,
            _ => d,
        }),
        _ => None,
    }
}

fn prop_type_of(prop: &PyVal) -> String {
    match prop {
        PyVal::Dict(d) => {
            if let Some(PyVal::Str(t)) = d.get("type")
                && !t.is_empty()
            {
                return t.clone();
            }
            if d.has("properties") {
                return "object".into();
            }
            if d.has("items") {
                return "array".into();
            }
            "any".into()
        }
        _ => "any".into(),
    }
}

/// 从客户端下发的 tools 里取参数规格（类型转换 + 判「唯一必填参数」用）。
pub fn tool_specs(tools: &PyVal) -> ToolSpecs {
    let mut out = ToolSpecs::new();
    let PyVal::List(items) = tools else {
        return out;
    };
    for t in items.iter().take(64) {
        let Some(f) = fn_of(t) else { continue };
        let Some(PyVal::Str(name)) = f.get("name") else {
            continue;
        };
        if name.is_empty() {
            continue;
        }
        let mut props: Vec<(String, String)> = Vec::new();
        let mut required: Vec<String> = Vec::new();
        if let Some(PyVal::Dict(params)) = f.get("parameters") {
            if let Some(PyVal::Dict(p)) = params.get("properties") {
                for (k, v) in p.iter() {
                    props.push((k.clone(), prop_type_of(v)));
                }
            }
            if let Some(PyVal::List(rq)) = params.get("required") {
                required = rq
                    .iter()
                    .filter_map(|x| x.as_str())
                    .filter(|k| props.iter().any(|(pk, _)| pk == k))
                    .map(|k| k.to_owned())
                    .collect();
            }
        }
        out.entry(name.clone())
            .or_insert(ToolSpec { props, required });
    }
    out
}

// ── 正则（编译一次，之后复用；这里缓存的是**规则**不是 env）────────────────

macro_rules! re {
    ($cell:ident, $pat:expr) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new($pat).expect("tags: 正则写错了"))
    }};
}

/// 零宽字符（上游偶尔会夹在标签名里）
const ZW: &str = r"[\u{200b}-\u{200d}\u{feff}]*";
/// DSML 前缀（deepseek 混写参数标签）。⚠️ 只认官方**单竖线**：双竖线是我们教错过的形状。
const DSMLP: &str = r"(?:[｜|]{1,2}\s*DSML\s*[｜|]{1,2}\s*)?";

macro_rules! re_fmt {
    ($cell:ident, $($arg:tt)*) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new(&format!($($arg)*)).expect("tags: 正则写错了"))
    }};
}

fn open_re() -> &'static Regex {
    // ⚠️ 开标签必须在**行首**（前导只允许空白）⇒ 正文里「提到」标签不会被误判成调用
    re!(OPEN_RE, r"(?im)^[ \t]*<tool(?-u:\b)([^>]*)>")
}

fn attr_re() -> &'static Regex {
    re!(
        ATTR_RE,
        r#"([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#
    )
}

fn arg_close_re() -> &'static Regex {
    re!(ARG_CLOSE_RE, r"(?i)</arg[a-z]*\s*>")
}

fn close_re() -> &'static Regex {
    re!(CLOSE_RE, r"(?i)</tool\s*>")
}

/// `</tool>` 缺失时认外来收尾（只按实证：invoke / function / tool_call）
fn foreign_block_close_re() -> &'static Regex {
    re_fmt!(
        FOREIGN_BLOCK_CLOSE_RE,
        r"(?i)</{ZW}(?:invoke|function|tool_call){ZW}\s*>"
    )
}

/// 参数收尾写成 `</parameter>`（模型混写也得认）
fn foreign_arg_close_re() -> &'static Regex {
    re_fmt!(
        FOREIGN_ARG_CLOSE_RE,
        r"(?i)</{ZW}(?:{DSMLP}parameter|parameter){ZW}s*>"
    )
}

/// 参数开标签：`<arg…>` / `<argument…>` / `<parameter …>`（+ 零宽 / DSML 前缀）
fn arg_open_any_re() -> &'static Regex {
    re_fmt!(
        ARG_OPEN_ANY_RE,
        r"(?i)<(?:{ZW}arg[a-z]*|{ZW}parameter|{DSMLP}(?:arg[a-z]*|parameter))(?-u:\b)([^>]*)>"
    )
}

/// 块收尾之后紧跟的外来标签残片（`</function>` / `<tool_call>` …）
fn junk_re() -> &'static Regex {
    re_fmt!(
        JUNK_RE,
        r"(?i)(?:\s*</?(?:{ZW}(?:tool_call|function_call|function|invoke|calls|parameter|argument|arg))(?-u:\b)[^>\n]*>|\s*</{ZW}tool\s*>)+"
    )
}

// ── 小工具 ──────────────────────────────────────────────────────────────

/// 字节下标 → 码点下标（TS 侧是 UTF-16 下标，Rust 侧统一用码点；见模块注释）
pub(crate) struct CpIndex {
    starts: Vec<usize>,
}

impl CpIndex {
    pub(crate) fn new(text: &str) -> Self {
        let mut starts: Vec<usize> = Vec::new();
        for (b, _) in text.char_indices() {
            starts.push(b);
        }
        Self { starts }
    }

    pub(crate) fn of(&self, byte: usize) -> usize {
        match self.starts.binary_search(&byte) {
            Ok(i) => i,
            Err(i) => i,
        }
    }
}

/// 标签上的全部属性 ⇒ [(名, 值)]
fn attrs_of(s: &str) -> Vec<(String, String)> {
    let mut out = Vec::new();
    for cap in attr_re().captures_iter(s) {
        let name = cap.get(1).map(|m| m.as_str()).unwrap_or("");
        let value = cap
            .get(2)
            .or_else(|| cap.get(3))
            .or_else(|| cap.get(4))
            .map(|m| m.as_str())
            .unwrap_or("");
        out.push((name.to_owned(), value.to_owned()));
    }
    out
}

/// 参数名：属性名 name / key 都认（取**第一个**命中的）
fn attr_name(attrs: &str) -> String {
    for (k, v) in attrs_of(attrs) {
        if k == "name" || k == "key" {
            return py_strip(&v).to_owned();
        }
    }
    String::new()
}

/// 标签单独占一行时，去掉紧邻开/闭标签的那**一个**换行（保留其余缩进与内容）
pub(crate) fn trim_tag_value(raw: &str) -> &str {
    let mut s = raw;
    if let Some(rest) = s.strip_prefix("\r\n") {
        s = rest;
    } else if let Some(rest) = s.strip_prefix('\n') {
        s = rest;
    }
    if let Some(rest) = s.strip_suffix("\r\n") {
        s = rest;
    } else if let Some(rest) = s.strip_suffix('\n') {
        s = rest;
    }
    s
}

fn int_re() -> &'static Regex {
    re!(INT_RE, r"^[+-]?[0-9]+$")
}

fn float_re() -> &'static Regex {
    re!(
        FLOAT_RE,
        r"^[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$"
    )
}

/// 按 schema 声明的类型转换参数值；转不动就**原样保留字符串**并记 diag（不许静默丢）。
pub fn coerce(raw: &str, ty: &str, diag: &mut Diag, where_: &str) -> PyVal {
    let t = if ty.is_empty() {
        "any".to_owned()
    } else {
        ty.to_lowercase()
    };
    if t == "string" || t == "any" || t.is_empty() {
        return PyVal::Str(raw.to_owned());
    }
    let s = py_strip(raw);
    if t == "integer" || t == "number" {
        let is_int = int_re().is_match(s);
        let is_float = float_re().is_match(s);
        if is_int || (t == "number" && is_float) {
            return PyVal::Num(PyNum::new(s));
        }
        diag.note("arg_type_fallback", where_);
        return PyVal::Str(raw.to_owned());
    }
    if t == "boolean" {
        match s.to_lowercase().as_str() {
            "true" => return PyVal::Bool(true),
            "false" => return PyVal::Bool(false),
            _ => {
                diag.note("arg_type_fallback", where_);
                return PyVal::Str(raw.to_owned());
            }
        }
    }
    if t == "object" || t == "array" {
        match py_loads(s) {
            Ok(v) => return v,
            Err(_) => {
                diag.note("arg_json_fallback", where_);
                return PyVal::Str(raw.to_owned());
            }
        }
    }
    PyVal::Str(raw.to_owned())
}

// ── 主入口：从正文里取调用 ──────────────────────────────────────────────

/// 从正文里取 `<tool>` 调用（顺序保持；多个块 ⇒ 多个调用）。
pub fn extract_tag_calls(
    text: &str,
    allowed: &[String],
    specs: &ToolSpecs,
    diag: &mut Diag,
) -> TagParse {
    let mut out = TagParse::default();
    if text.is_empty() {
        return out;
    }
    let idx = CpIndex::new(text);

    for cap in open_re().captures_iter(text) {
        let open = cap.get(0).expect("group 0");
        let open_start = open.start();
        let open_end = open.end();
        let tag_attrs = attrs_of(cap.get(1).map(|g| g.as_str()).unwrap_or(""));

        let mut name = String::new();
        for (k, v) in &tag_attrs {
            if k == "name" {
                name = py_strip(v).to_owned();
                break;
            }
        }

        let rest = &text[open_end..];
        let mut close: Option<(usize, usize)> = close_re().find(rest).map(|m| (m.start(), m.end()));
        if close.is_none() {
            // ⭐ `</tool>` 缺失时认外来收尾，且只在**下一个 <tool 开标签之前**找（不许跨块吞）
            let scoped = match open_re().find(rest) {
                Some(nx) => &rest[..nx.start()],
                None => rest,
            };
            close = foreign_block_close_re()
                .find(scoped)
                .map(|m| (m.start(), m.end()));
        }
        let Some((close_start, close_end)) = close else {
            // ⚠️ 没闭合 ⇒ 上游输出被截断：整块**不派发**（半截命令不许执行）
            out.truncated = true;
            out.blocked.push(Blocked {
                name: if name.is_empty() { "?".into() } else { name },
                reason: "truncated_tag".into(),
            });
            out.spans.push((idx.of(open_start), idx.of(text.len())));
            break;
        };

        let body = &rest[..close_start];
        let mut block_end = open_end + close_end;

        // ⭐ 收尾之后紧跟的外来标签残片一并剥掉（不许漏进正文）
        if let Some(jm) = junk_re().find_at(text, block_end)
            && jm.start() == block_end
        {
            block_end += jm.end() - jm.start();
        }
        out.spans.push((idx.of(open_start), idx.of(block_end)));

        if name.is_empty() {
            out.blocked.push(Blocked {
                name: "?".into(),
                reason: "no_name".into(),
            });
            continue;
        }
        if !allowed.contains(&name) {
            out.blocked.push(Blocked {
                name,
                reason: "name_rejected".into(),
            });
            continue;
        }

        let empty_spec = ToolSpec::default();
        let spec = specs.get(&name).unwrap_or(&empty_spec);
        let mut args = PyDict::new();

        // ① 开标签上的属性（除 name 外）当参数
        for (k, v) in &tag_attrs {
            if k == "name" {
                continue;
            }
            let ty = spec.prop_type(k).unwrap_or("any").to_owned();
            let where_ = format!("{name}.{k}");
            args.set(k.clone(), coerce(v, &ty, diag, &where_));
        }

        // ② `<arg name="k">…</arg>`（覆盖同名属性）
        let mut bad = "";
        for am in arg_open_any_re().captures_iter(body) {
            let whole = am.get(0).expect("group 0");
            let k = attr_name(am.get(1).map(|g| g.as_str()).unwrap_or(""));
            let after = &body[whole.end()..];
            let mut ac = arg_close_re().find(after).map(|m| (m.start(), m.end()));
            if ac.is_none() {
                // ⭐ 参数用 `</parameter>` 收尾（模型混写）也认
                ac = foreign_arg_close_re()
                    .find(after)
                    .map(|m| (m.start(), m.end()));
            }
            let Some((cs, _ce)) = ac else {
                bad = "arg_unclosed";
                break;
            };
            if k.is_empty() {
                bad = "arg_no_name";
                break;
            }
            let raw = trim_tag_value(&after[..cs]);
            let ty = spec.prop_type(&k).unwrap_or("any").to_owned();
            let where_ = format!("{name}.{k}");
            args.set(k, coerce(raw, &ty, diag, &where_));
        }
        if !bad.is_empty() {
            out.blocked.push(Blocked {
                name,
                reason: bad.to_owned(),
            });
            continue;
        }

        if args.is_empty() {
            let raw = py_strip(body);
            // ③ body 本身是 JSON 对象 ⇒ 当参数表（键必须在 schema 里，否则明说）
            let mut handled = false;
            if !raw.is_empty()
                && let Ok(PyVal::Dict(jd)) = py_loads(raw)
            {
                let unknown: Vec<&String> = jd
                    .keys()
                    .filter(|k| !spec.props.is_empty() && spec.prop_type(k).is_none())
                    .collect();
                if !unknown.is_empty() {
                    out.blocked.push(Blocked {
                        name,
                        reason: "arg_unknown_keys".into(),
                    });
                    continue;
                }
                for (k, v) in jd.iter() {
                    args.set(k.clone(), v.clone());
                }
                diag.note("args_json_body", &name);
                handled = true;
            }
            if !handled {
                // ④ 工具有且仅有一个参数 ⑤ 有且仅有一个必填参数
                if spec.props.len() == 1 {
                    let (k, ty) = spec.props[0].clone();
                    let where_ = format!("{name}.{k}");
                    args.set(k, coerce(raw, &ty, diag, &where_));
                } else if spec.required.len() == 1 {
                    let k = spec.required[0].clone();
                    let ty = spec.prop_type(&k).unwrap_or("any").to_owned();
                    let where_ = format!("{name}.{k}");
                    args.set(k, coerce(raw, &ty, diag, &where_));
                    diag.note("args_single_required", &name);
                } else {
                    out.blocked.push(Blocked {
                        name,
                        reason: "arg_ambiguous".into(),
                    });
                    continue;
                }
            }
        }

        let dumped =
            py_dumps(&PyVal::Dict(args)).expect("args 里的数字都来自解析，dumps 不可能失败");
        out.calls.push(Call { name, args: dumped });
    }
    out
}

// ── 正文清理 ────────────────────────────────────────────────────────────

fn block_re() -> &'static Regex {
    re!(
        BLOCK_RE,
        r"(?is)<(tool|arg|argument|parameter|invoke|calls|function|tool_call)(?-u:\b)[^>]*>.*?</(?:tool|arg|argument|parameter|invoke|calls|function|tool_call)\s*>"
    )
}

/// 调用场景下**剥掉所有完整标签块**（含未被识别成调用的孤儿块）。
///
/// ⭐ 2026-12-08 真实语料抓到：派出 1 个调用后，后面还有一段 `<arg name="path">…</arg>`
/// （没有 `<tool>` 外壳）⇒ 标签计数平衡 ⇒ 孤立残片规则剥不掉 ⇒ 漏给用户。
/// ⚠️ 只在**已确认是调用场景**时用（正文里不会出现完整标签块）。
pub fn strip_all_tag_blocks(text: &str) -> String {
    if text.is_empty() {
        return text.to_owned();
    }
    let mut out = text.to_owned();
    for _ in 0..8 {
        let before = out.clone();
        out = block_re().replace_all(&out, "").into_owned();
        if out == before {
            break;
        }
    }
    strip_dangling_tags(&out, true)
}

fn fenced_re() -> &'static Regex {
    re!(FENCED_RE, r"(?s)\x60[^\x60]*\x60")
}

/// 剥掉「孤立残片」：没有配对开标签的闭合标签、没有配对闭合的开标签。
///
/// ⭐ 2026-12-08 真实语料回归（298 条）抓到：上游写残后残片会漏进正文给用户看到
/// （例：嵌套 `<tool name="a"><tool name="b">…` 只派 b，a 的开标签留在正文里）。
/// ⚠️ `aggressive=false` 时**反引号内的提及不动**（正文里讨论 `</parameter>` 是合法的）；
/// `aggressive=true`（确认是调用场景）不做反引号保护 —— 参数内容里出现反引号时，
/// 保护会让标签计数错乱、残片剥不掉（2026-12-08 真实语料回归抓到 3 条）。
pub fn strip_dangling_tags(text: &str, aggressive: bool) -> String {
    if text.is_empty() {
        return text.to_owned();
    }
    let mut keep: Vec<String> = Vec::new();
    let masked = if aggressive {
        text.to_owned()
    } else {
        fenced_re()
            .replace_all(text, |caps: &regex::Captures| {
                keep.push(caps.get(0).expect("group 0").as_str().to_owned());
                format!("\u{0}{}\u{0}", keep.len() - 1)
            })
            .into_owned()
    };
    let mut out = masked;

    const NAMES: [&str; 8] = [
        "tool",
        "arg",
        "argument",
        "parameter",
        "invoke",
        "calls",
        "function",
        "tool_call",
    ];
    for n in NAMES {
        let opens_re = Regex::new(&format!(r"(?i)<{n}(?-u:\b)[^>]*>")).expect("opens");
        let closes_re = Regex::new(&format!(r"(?i)</{n}\s*>")).expect("closes");
        let opens = opens_re.find_iter(&out).count();
        let closes = closes_re.find_iter(&out).count();
        if closes > opens {
            out = drop_first(&closes_re, &out, closes - opens);
        }
        if opens > closes {
            out = drop_first(&opens_re, &out, opens - closes);
        }
    }

    let placeholder_re = placeholder_re();
    placeholder_re
        .replace_all(&out, |caps: &regex::Captures| {
            let i: usize = caps
                .get(1)
                .and_then(|m| m.as_str().parse().ok())
                .unwrap_or(0);
            keep.get(i).cloned().unwrap_or_default()
        })
        .into_owned()
}

fn placeholder_re() -> &'static Regex {
    re!(PLACEHOLDER_RE, "[\u{0}]([0-9]+)[\u{0}]")
}

/// 删掉**最前面的** k 个匹配（与 TS `replace(cb)` 的顺序一致）
fn drop_first(re: &Regex, s: &str, k: usize) -> String {
    if k == 0 {
        return s.to_owned();
    }
    let mut n = 0usize;
    re.replace_all(s, |caps: &regex::Captures| {
        if n < k {
            n += 1;
            String::new()
        } else {
            caps.get(0).map(|m| m.as_str()).unwrap_or("").to_owned()
        }
    })
    .into_owned()
}

/// 把区间从正文里剥掉（**码点**下标，重叠区间合并），结果 `py_strip`。
pub fn strip_spans(text: &str, spans: &[(usize, usize)]) -> String {
    if spans.is_empty() {
        return text.to_owned();
    }
    let idx = CpIndex::new(text);
    let total = idx.starts.len();
    let byte_of = |cp: usize| -> usize {
        if cp >= total {
            text.len()
        } else {
            idx.starts[cp]
        }
    };
    let mut sorted: Vec<(usize, usize)> = spans.to_vec();
    sorted.sort_by_key(|(s, _)| *s);
    let mut out = String::new();
    let mut pos = 0usize;
    for (s, e) in sorted {
        // 2026-12-08: tool block 与 bare invoke block 的区间会重叠；旧逻辑 continue 会整段跳过
        if e <= pos {
            continue;
        }
        if s < pos {
            pos = pos.max(e);
            continue;
        }
        out.push_str(&text[byte_of(pos)..byte_of(s)]);
        pos = e;
    }
    out.push_str(&text[byte_of(pos)..]);
    py_strip(&out).to_owned()
}
