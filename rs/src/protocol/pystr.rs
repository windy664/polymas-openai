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
