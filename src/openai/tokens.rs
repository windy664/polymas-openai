//! token 估算（TS `src/openai/tokens.ts` / Python `polymas_tokens.py` 逐字照搬）。
//!
//! ⭐⭐ 口径必须和 opencode 一致：`round(len(text) / 4)`
//!   ⚠️ 两处 Python 语义在别的语言里会做错：
//!     ① `len()` 数**码点**（emoji 是 1 个字符，UTF-16 是 2 个）
//!     ② `round()` 是**银行家舍入**（round(2.5)==2、round(3.5)==4）
//!   ⇒ 判据里两条都要有独立用例（见 `tools/fixtures/openai_vectors.json` 的 `tokens`）。

use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_len};

/// opencode 的字符→token 换算（实测自 v2.4.3 二进制：`var Nj=4`）
pub const CHARS_PER_TOKEN: usize = 4;

/// Python `round()`：四舍六入五成双。
///
/// `floor` 取整点，再看小数部分；正好 .5 时**取偶数**那一侧（Python 3 的语义）。
/// 负数同样成立（`round(-0.5) == 0`、`round(-2.5) == -2`）。
pub fn py_round_half_even(x: f64) -> f64 {
    let f = x.floor();
    let d = x - f;
    if d < 0.5 {
        f
    } else if d > 0.5 {
        f + 1.0
    } else if (f as i64) % 2 == 0 {
        f
    } else {
        f + 1.0
    }
}

/// Python `estimate_tokens(text)`（`None` 与空串都是 0）。
pub fn estimate_tokens(text: Option<&str>) -> i64 {
    match text {
        None => 0,
        Some("") => 0,
        Some(t) => {
            let n = py_round_half_even(py_len(t) as f64 / CHARS_PER_TOKEN as f64);
            // Python: max(0, ...)
            if n < 0.0 { 0 } else { n as i64 }
        }
    }
}

/// Python `estimate_tokens_of(parts)`：逐段估算再求和。
pub fn estimate_tokens_of(parts: &[Option<&str>]) -> i64 {
    let mut s = 0;
    for p in parts {
        s += estimate_tokens(*p);
    }
    s
}

/// Python `usage_for(prompt, completion)`
///
/// ⚠️ 键序是 `prompt_tokens` / `completion_tokens` / `total_tokens`（插入序，不许排序）。
pub fn usage_for(prompt: Option<&str>, completion: Option<&str>) -> PyDict {
    let p = estimate_tokens(prompt);
    let c = estimate_tokens(completion);
    let mut d = PyDict::new();
    d.set("prompt_tokens", PyVal::Num(PyNum::from_i64(p)));
    d.set("completion_tokens", PyVal::Num(PyNum::from_i64(c)));
    d.set("total_tokens", PyVal::Num(PyNum::from_i64(p + c)));
    d
}
