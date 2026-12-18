//! PyVal 取值小工具（统一口径，取代各模块私有的 `get` / `s_of` / `i_of` …）。
//!
//! ⭐ 2026-12-18（重构 P3）：同一个「按 JSON 语义取值」在 `logview`、`stream`、
//!   对拍装置里各写了一份，还出现同名不同义（`py_int` 两处）。这里收成一份：
//!
//! - `get`：字典取值（不是 dict / 没这个键 ⇒ `None`）
//! - `str_of` / `i64_of` / `f64_of` / `bool_of`：按 JSON 值的真实类型取
//! - `hex_of`：字节 ⇒ 小写十六进制（对拍 fixture 的通用表示）
//!
//! ⚠️ 不做 Python `str()` 的隐式转换（那是 `pystr::py_str` 的职责）；
//!    `str_of` 只对 `Str` 返回值，其它类型走 `py_str`（与旧实现逐字一致）。

use crate::protocol::pyjson::PyVal;

/// 字典取值。`v` 不是字典或没有 `key` ⇒ `None`。
pub fn get<'a>(v: &'a PyVal, key: &str) -> Option<&'a PyVal> {
    v.as_dict().and_then(|d| d.get(key))
}

/// 取字符串（缺省/None ⇒ 空串；其它类型按 Python `str()`）。
pub fn str_of(v: &PyVal, key: &str) -> String {
    match get(v, key) {
        Some(PyVal::Str(s)) => s.clone(),
        Some(PyVal::None) | None => String::new(),
        Some(other) => crate::protocol::pystr::py_str(other),
    }
}

/// 取整数（缺省/类型不对 ⇒ 0；浮点截断，与 Python `int()` 同向）。
pub fn i64_of(v: &PyVal, key: &str) -> i64 {
    match get(v, key) {
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().map(|f| f as i64).unwrap_or(0),
        Some(PyVal::Bool(b)) => i64::from(*b),
        Some(PyVal::Str(s)) => s.parse().unwrap_or(0),
        _ => 0,
    }
}

/// 取浮点（缺省/类型不对 ⇒ `None`）。
pub fn f64_of(v: &PyVal, key: &str) -> Option<f64> {
    match get(v, key) {
        Some(PyVal::Num(n)) => n.raw.parse().ok(),
        Some(PyVal::Str(s)) => s.parse().ok(),
        _ => None,
    }
}

/// 取布尔（日志里 `proto_broken` 可能是 0/1 也可能是 bool）。
pub fn bool_of(v: &PyVal, key: &str) -> bool {
    match get(v, key) {
        Some(PyVal::Bool(b)) => *b,
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(false),
        Some(PyVal::Str(s)) => !s.is_empty() && s != "0",
        _ => false,
    }
}

/// 取数组（缺省/不是数组 ⇒ 空切片）。
pub fn list_of<'a>(v: &'a PyVal, key: &str) -> &'a [PyVal] {
    get(v, key).and_then(PyVal::as_list).unwrap_or(&[])
}

/// 字节 ⇒ 小写十六进制。
pub fn hex_of(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{b:02x}"));
    }
    s
}
