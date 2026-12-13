//! catalog —— 自动探测课程与上游模型，生成跨学期稳定的别名（TS `src/catalog/catalog.ts`）。
//!
//! ⚠️ **本刀只搬 select 依赖的部分**（Python 语义辅助 + 别名表核心）：
//! `truthy` / `strOf` / `strOr` / `pyIter` / `pyIterStrict` / `CatalogPyError`。
//! 课程/模型别名（含 GB2312 拼音表）与 tier 选路留到 catalog 那一刀 ——
//! 它们依赖 `gb2312.ts` 的 7445 条区位表，必须单独对拍，别混在 select 里。

use crate::protocol::pyjson::PyVal;
use crate::protocol::pystr::py_str;

/// 带 Python 异常类名的错误（判据逐字比「抛不抛 + 类名」）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CatalogPyError {
    pub py_name: String,
    pub message: String,
}

impl CatalogPyError {
    pub fn new(py_name: &str, message: impl Into<String>) -> Self {
        Self {
            py_name: py_name.to_owned(),
            message: message.into(),
        }
    }
}

impl std::fmt::Display for CatalogPyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.py_name, self.message)
    }
}

impl std::error::Error for CatalogPyError {}

/// Python `bool(v)`。
///
/// ⚠️ 不直接用 `pystr::py_truthy`：它对 **NaN 返回 false**，而 Python
///    `bool(float("nan"))` 是 True。这里按 Python 语义本地覆盖。
pub fn truthy(v: &PyVal) -> bool {
    match v {
        PyVal::None => false,
        PyVal::Bool(b) => *b,
        PyVal::Str(s) => !s.is_empty(),
        PyVal::Num(n) => {
            if n.is_float {
                // ⚠️ NaN / ±Infinity 都是 truthy；只有 0.0 / -0.0 是 falsy
                n.raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(true)
            } else {
                n.raw != "0" && n.raw != "-0"
            }
        }
        PyVal::List(items) => !items.is_empty(),
        PyVal::Dict(d) => !d.is_empty(),
    }
}

/// Python `str(v)`（float 的 NaN / ±Infinity 必须是小写 nan / inf / -inf）。
pub fn str_of(v: &PyVal) -> String {
    if let PyVal::Num(n) = v
        && n.is_float
    {
        let f = n.raw.parse::<f64>().unwrap_or(f64::NAN);
        if f.is_nan() {
            return "nan".to_owned();
        }
        if f == f64::INFINITY {
            return "inf".to_owned();
        }
        if f == f64::NEG_INFINITY {
            return "-inf".to_owned();
        }
    }
    py_str(v)
}

/// Python `str(v or "")`。
pub fn str_or(v: &PyVal) -> String {
    if truthy(v) { str_of(v) } else { String::new() }
}

/// Python `for c in x`（`x or []`）⇒ 元素列表。
pub fn py_iter(v: &PyVal) -> Result<Vec<PyVal>, CatalogPyError> {
    if !truthy(v) {
        return Ok(Vec::new());
    }
    match v {
        PyVal::List(items) => Ok(items.clone()),
        PyVal::Dict(d) => Ok(d.keys().map(|k| PyVal::Str(k.clone())).collect()),
        PyVal::Str(s) => Ok(s.chars().map(|c| PyVal::Str(c.to_string())).collect()),
        PyVal::Bool(_) => Err(CatalogPyError::new(
            "TypeError",
            "'bool' object is not iterable",
        )),
        PyVal::Num(n) => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object is not iterable",
                if n.is_float { "float" } else { "int" }
            ),
        )),
        PyVal::None => Ok(Vec::new()),
    }
}

/// Python `for c in x`（**没有** `or []` 兜底）⇒ 元素列表。
pub fn py_iter_strict(v: &PyVal) -> Result<Vec<PyVal>, CatalogPyError> {
    match v {
        PyVal::List(items) => Ok(items.clone()),
        PyVal::Dict(d) => Ok(d.keys().map(|k| PyVal::Str(k.clone())).collect()),
        PyVal::Str(s) => Ok(s.chars().map(|c| PyVal::Str(c.to_string())).collect()),
        PyVal::None => Err(CatalogPyError::new(
            "TypeError",
            "'NoneType' object is not iterable",
        )),
        PyVal::Bool(_) => Err(CatalogPyError::new(
            "TypeError",
            "'bool' object is not iterable",
        )),
        PyVal::Num(n) => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object is not iterable",
                if n.is_float { "float" } else { "int" }
            ),
        )),
    }
}
