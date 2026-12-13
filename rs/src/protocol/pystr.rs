//! Python 的 `repr()` / `str()` 语义（TS `src/prompt/pystr.ts` 的对应部分）。
//!
//! ⚠️ 为什么不复用 `pyjson::py_str`：那份对 list/dict 退回 `py_dumps`（**双引号**），
//!    而 Python 的 `repr` 用**单引号**，且引号选择规则不同 ⇒ 日志里一行字的字节就不一样。
//!    这一段是给「给人看的一行」用的，必须逐字节对齐。

use crate::protocol::pyjson::{PyNum, PyVal, py_num_repr};
use regex::Regex;
use std::sync::OnceLock;

/// Python `str.isprintable()` 的近似：`\p{C}` 与 `\p{Z}` 都不可打印（U+0020 除外）。
///
/// ⚠️ 与 TS 版同一条正则（TS 用的就是 `/[\p{C}\p{Z}]/u`）。
fn non_printable_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[\p{C}\p{Z}]$").expect("内置正则"))
}

/// Python `repr(s)`（单个字符串）
///
/// 规则（与 CPython 一致）：
///   · 有单引号且无双引号 ⇒ 用双引号包；否则一律单引号
///   · 只转义「所选的引号」、反斜杠、\n \r \t、<0x20、0x7f、不可打印（\x/\u/\U）
///   · 可打印的非 ASCII **原样**
pub fn py_repr_str(s: &str) -> String {
    let has_single = s.contains('\'');
    let has_double = s.contains('"');
    let q = if has_single && !has_double { '"' } else { '\'' };
    let mut out = String::with_capacity(s.len() + 2);
    out.push(q);
    for ch in s.chars() {
        let cp = ch as u32;
        if ch == q {
            out.push('\\');
            out.push(q);
        } else if ch == '\\' {
            out.push_str("\\\\");
        } else if cp == 0x0a {
            out.push_str("\\n");
        } else if cp == 0x0d {
            out.push_str("\\r");
        } else if cp == 0x09 {
            out.push_str("\\t");
        } else if cp < 0x20 || cp == 0x7f {
            out.push_str(&format!("\\x{cp:02x}"));
        } else if non_printable_re().is_match(ch.encode_utf8(&mut [0u8; 4])) {
            if cp < 0x100 {
                out.push_str(&format!("\\x{cp:02x}"));
            } else if cp < 0x10000 {
                out.push_str(&format!("\\u{cp:04x}"));
            } else {
                out.push_str(&format!("\\U{cp:08x}"));
            }
        } else {
            out.push(ch);
        }
    }
    out.push(q);
    out
}

/// Python `repr(v)`（对 `py_loads` 出来的值）
pub fn py_repr(v: &PyVal) -> String {
    match v {
        PyVal::None => "None".to_owned(),
        PyVal::Bool(true) => "True".to_owned(),
        PyVal::Bool(false) => "False".to_owned(),
        PyVal::Str(s) => py_repr_str(s),
        PyVal::Num(n) => py_num_repr(n).unwrap_or_else(|_| n.raw.clone()),
        PyVal::List(items) => {
            let parts: Vec<String> = items.iter().map(py_repr).collect();
            format!("[{}]", parts.join(", "))
        }
        PyVal::Dict(d) => {
            let parts: Vec<String> = d
                .iter()
                .map(|(k, v)| format!("{}: {}", py_repr_str(k), py_repr(v)))
                .collect();
            format!("{{{}}}", parts.join(", "))
        }
    }
}

/// Python `str(v)`：字符串**不加引号**，其余与 repr 相同。
pub fn py_str(v: &PyVal) -> String {
    match v {
        PyVal::Str(s) => s.clone(),
        other => py_repr(other),
    }
}

/// 便捷：`PyNum` 的 repr（失败退回原文）
pub fn py_num_str(n: &PyNum) -> String {
    py_num_repr(n).unwrap_or_else(|_| n.raw.clone())
}

// ── 复用 pyjson，不重写 ────────────────────────────────────────────────
//
// `py_strip` / `py_lstrip` / `py_rstrip` / `py_len` / `py_lower` / `py_slice` /
// `py_truthy` / `py_quote` 的定义在 `pyjson`（TS 侧的 `protocol/pyjson.ts`）。
// 这里只 re-export，**不写第二份**：两份等价实现一旦分支，没有任何判据会失败。
pub use crate::protocol::pyjson::{
    py_len, py_lower, py_lstrip, py_quote, py_rstrip, py_slice, py_strip, py_truthy,
};

/// Python `str.rstrip(chars)`：`chars` 是**字符集合**，不是后缀。
///
/// ⚠️ 与 TS 的逐字对齐点：TS 写的是 `set.has(s[j - 1])`，比的是**UTF-16 码元**；
/// `Array.from(chars)` 产出的是**码点**。两者只在「`chars` 里有星平面字符」时分歧：
/// 星平面字符是 2 个码元，永远不等于 1 个码元 ⇒ TS 实际上**削不掉**它。
/// Rust 的 `str` 不能存孤立代理项，所以在 `char` 层比较、并把星平面项排除，
/// 与 TS 在一切合法输入上等价（判据 `rstrip_chars_matches_ts` 用星平面样本钉住）。
pub fn py_rstrip_chars(s: &str, chars: &str) -> String {
    let set: std::collections::HashSet<char> =
        chars.chars().filter(|c| (*c as u32) <= 0xffff).collect();
    let end = s
        .char_indices()
        .rev()
        .find(|(_, c)| !set.contains(c))
        .map(|(i, c)| i + c.len_utf8())
        .unwrap_or(0);
    s[..end].to_owned()
}

/// Python `str.rfind(sub)`：返回**码点**下标，找不到 `-1`。
///
/// `sub` 为空串时 TS 的 `lastIndexOf` 返回 `s.length`（码元长度）⇒ 前缀就是整个 `s`，
/// 于是返回 `py_len(s)`。这里用字节 `rfind` 再数码点，语义相同。
pub fn py_rfind(s: &str, sub: &str) -> i64 {
    match s.rfind(sub) {
        Some(byte_idx) => s[..byte_idx].chars().count() as i64,
        None => -1,
    }
}

/// Python `s[-1]`（最后一个**码点**）；空串返回空串。
pub fn py_last_char(s: &str) -> String {
    match s.chars().next_back() {
        Some(c) => c.to_string(),
        None => String::new(),
    }
}

/// Python `str.split()`：按 Python 空白切分并**丢掉空串**。
pub fn py_split_ws(s: &str) -> Vec<String> {
    s.split(crate::protocol::pyjson::is_py_ws)
        .filter(|p| !p.is_empty())
        .map(str::to_owned)
        .collect()
}

/// Python `\b` 的 **Unicode** 词类（TS `PY_WORD_CLASS`）。
///
/// ⚠️ JS 的 `\b` 只认 `[A-Za-z0-9_]`：`"必须must"` 在 JS 里命中、在 Python 里不命中。
pub const PY_WORD_CLASS: &str = r"[\p{L}\p{N}_]";

/// Python `$`（非 MULTILINE）：结尾**或**结尾换行之前（TS `PY_DOLLAR`）。
pub const PY_DOLLAR: &str = r"(?=\n?$)";

/// Python `int()` / `float()` 失败的两种形状（消息与 TS 逐字一致）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PyLiteralError {
    /// `invalid literal for int(): "..."`
    NotAnInt(String),
    /// `could not convert string to float: "..."`
    NotAFloat(String),
}

impl std::fmt::Display for PyLiteralError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotAnInt(s) => write!(f, "invalid literal for int(): {}", py_quote(s)),
            Self::NotAFloat(s) => {
                write!(f, "could not convert string to float: {}", py_quote(s))
            }
        }
    }
}

impl std::error::Error for PyLiteralError {}

fn int_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[+-]?[0-9]+$").expect("内置正则"))
}

/// `^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$`（TS 那条，逐字照抄）
fn float_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"^[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$").expect("内置正则")
    })
}

/// Python `int(s)` 的严格版（TS `pyIntStrict`）：非法即抛。
///
/// ⚠️ 与 `config::py_int` 的重叠是**层序逼出来的**（§6.2：`protocol` 与 `config`
/// 的允许依赖都是「无」⇒ 谁也引用不了谁）。语义差别只有一处：TS 是「先删所有
/// 下划线再校验」，所以 `"12_"` 合法；`config::py_int` 也照这个来了。
/// 返回值用 `f64` 是为了复现 JS `Number(t)` 在超大整数上的行为。
pub fn py_int_strict(s: &str) -> Result<f64, PyLiteralError> {
    let t = py_strip(s).replace('_', "");
    if !int_re().is_match(&t) {
        return Err(PyLiteralError::NotAnInt(s.to_owned()));
    }
    t.parse::<f64>()
        .map_err(|_| PyLiteralError::NotAnInt(s.to_owned()))
}

/// Python `float(s)` 的严格版（TS `pyFloatStrict`）：非法即抛，认识 `inf`/`nan` 族。
pub fn py_float_strict(s: &str) -> Result<f64, PyLiteralError> {
    let t = py_strip(s).replace('_', "");
    let low = t.to_lowercase();
    match low.as_str() {
        "inf" | "+inf" | "infinity" | "+infinity" => return Ok(f64::INFINITY),
        "-inf" | "-infinity" => return Ok(f64::NEG_INFINITY),
        "nan" | "+nan" | "-nan" => return Ok(f64::NAN),
        _ => {}
    }
    if !float_re().is_match(&t) {
        return Err(PyLiteralError::NotAFloat(s.to_owned()));
    }
    t.parse::<f64>()
        .map_err(|_| PyLiteralError::NotAFloat(s.to_owned()))
}
