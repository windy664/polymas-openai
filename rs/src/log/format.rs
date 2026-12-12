//! 日志层需要的 Python 格式化语义（`%.1f` / `round(x, 3)` / `int()` / `strftime`）。
//!
//! ⭐⭐ 三个必须自己写的（JS/Rust 的内建都不是这个语义）：
//!   ① `%.1f`：按**精确二进制值**四舍六入五成双（`toFixed` 是「五入」⇒ 1.25 会变 1.3，
//!      Python 是 1.2）⇒ 用 BigInt 精确有理数实现
//!   ② `round(x, 3)`：同样是精确值 + 银行家舍入（0.0005 → 0.001、2.675 → 2.67）
//!   ③ `int(x or 0)`：字符串 / 布尔 / 浮点的强制转换与**逐字相同的报错**

use crate::protocol::pyjson::{PyNum, PyVal, py_truthy};
use crate::protocol::pystr::{py_repr, py_repr_str};
use num_bigint::BigInt;
use num_traits::{FromPrimitive, ToPrimitive};

/// 带 Python 异常类名的错误（判据要逐字比对 `类型: 文案`）
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PyError {
    pub py_name: &'static str,
    pub msg: String,
}

impl std::fmt::Display for PyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.py_name, self.msg)
    }
}

impl std::error::Error for PyError {}

impl PyError {
    pub fn value(msg: impl Into<String>) -> Self {
        Self {
            py_name: "ValueError",
            msg: msg.into(),
        }
    }
    pub fn type_err(msg: impl Into<String>) -> Self {
        Self {
            py_name: "TypeError",
            msg: msg.into(),
        }
    }
    pub fn overflow(msg: impl Into<String>) -> Self {
        Self {
            py_name: "OverflowError",
            msg: msg.into(),
        }
    }
}

/// Python `type(x).__name__`（对 `py_loads` 出来的值）
pub fn py_type_name(v: &PyVal) -> &'static str {
    match v {
        PyVal::None => "NoneType",
        PyVal::Bool(_) => "bool",
        PyVal::Str(_) => "str",
        PyVal::List(_) => "list",
        PyVal::Dict(_) => "dict",
        PyVal::Num(n) => {
            if n.is_float {
                "float"
            } else {
                "int"
            }
        }
    }
}

/// 把 `|a|` 精确拆成 `num/den`（den = 2^k）
fn exact_rational(a: f64) -> (BigInt, BigInt) {
    let bits = a.to_bits();
    let exp = ((bits >> 52) & 0x7ff) as i64;
    let frac = BigInt::from(bits & 0x000f_ffff_ffff_ffff);
    let one = || BigInt::from(1);
    if exp == 0 {
        // 0 / 次正规数
        return (frac, one() << 1074);
    }
    let frac = frac | (one() << 52);
    let e = exp - 1075;
    if e >= 0 {
        (frac << e, one())
    } else {
        (frac, one() << (-e))
    }
}

/// 把 `|x| * 10^digits` 按银行家舍入取整
fn round_scaled_half_even(a: f64, digits: u32) -> BigInt {
    let (num, den) = exact_rational(a);
    let n = num * BigInt::from(10).pow(digits);
    let q = &n / &den;
    let r = &n % &den;
    let twice = &r * 2;
    // 银行家舍入：超过一半进位；正好一半时**只往偶数**进位
    let round_up = twice > den || (twice == den && (&q % 2) != BigInt::ZERO);
    if round_up { q + 1 } else { q }
}

/// Python `"%.1f" % x`（精确值 + 五成双）
pub fn py_fixed1(x: f64) -> String {
    if x.is_nan() {
        return "nan".to_owned();
    }
    if x.is_infinite() {
        return if x > 0.0 { "inf" } else { "-inf" }.to_owned();
    }
    let neg = x < 0.0 || x.is_sign_negative();
    let q = round_scaled_half_even(x.abs(), 1); // 单位：0.1
    let ip = &q / 10;
    let fp = &q % 10;
    format!("{}{}.{}", if neg { "-" } else { "" }, ip, fp)
}

/// Python `round(x, digits)` ⇒ float
pub fn py_round_to(x: f64, digits: u32) -> f64 {
    if !x.is_finite() {
        return x;
    }
    let neg = x < 0.0 || x.is_sign_negative();
    let q = round_scaled_half_even(x.abs(), digits);
    let mut s = q.to_string();
    let want = digits as usize + 1;
    if s.len() < want {
        s = format!("{}{}", "0".repeat(want - s.len()), s);
    }
    let body = if digits == 0 {
        s
    } else {
        let cut = s.len() - digits as usize;
        format!("{}.{}", &s[..cut], &s[cut..])
    };
    format!("{}{}", if neg { "-" } else { "" }, body)
        .parse::<f64>()
        .unwrap_or(f64::NAN)
}

/// Python `str.strip()` 认的空白（含 \x1c-\x1f / \x85 / 各种 Unicode 空格）
fn is_py_strip_ws(c: char) -> bool {
    matches!(
        c,
        '\u{09}'..='\u{0d}'
            | '\u{1c}'..='\u{1f}'
            | '\u{20}'
            | '\u{85}'
            | '\u{a0}'
            | '\u{1680}'
            | '\u{2000}'..='\u{200a}'
            | '\u{2028}'
            | '\u{2029}'
            | '\u{202f}'
            | '\u{205f}'
            | '\u{3000}'
    )
}

/// Python `int(s)`：严格，失败报 `invalid literal for int() with base 10: <repr>`
pub fn py_int_from_str(s: &str) -> Result<BigInt, PyError> {
    let t = s.trim_matches(is_py_strip_ws).replace('_', "");
    let body = t.strip_prefix(['+', '-']).unwrap_or(&t);
    let digits_ok = !body.is_empty() && body.bytes().all(|b| b.is_ascii_digit());
    if !digits_ok {
        return Err(PyError::value(format!(
            "invalid literal for int() with base 10: {}",
            py_repr_str(s)
        )));
    }
    t.parse::<BigInt>().map_err(|_| {
        PyError::value(format!(
            "invalid literal for int() with base 10: {}",
            py_repr_str(s)
        ))
    })
}

/// Python `int(x or 0)` ⇒ 任意精度整数
pub fn py_int_or_zero(v: &PyVal) -> Result<BigInt, PyError> {
    if !py_truthy(v) {
        return Ok(BigInt::ZERO);
    }
    match v {
        PyVal::Bool(true) => Ok(BigInt::from(1)),
        PyVal::Str(s) => py_int_from_str(s),
        PyVal::Num(n) => {
            if !n.is_float {
                return n.raw.parse::<BigInt>().map_err(|_| {
                    PyError::value(format!(
                        "invalid literal for int() with base 10: {}",
                        py_repr_str(&n.raw)
                    ))
                });
            }
            let f = n.raw.parse::<f64>().unwrap_or(f64::NAN);
            if f.is_nan() {
                return Err(PyError::value("cannot convert float NaN to integer"));
            }
            if f.is_infinite() {
                return Err(PyError::overflow(
                    "cannot convert float infinity to integer",
                ));
            }
            BigInt::from_f64(f.trunc())
                .ok_or_else(|| PyError::overflow("cannot convert float infinity to integer"))
        }
        other => Err(PyError::type_err(format!(
            "int() argument must be a string, a bytes-like object or a real number, not '{}'",
            py_type_name(other)
        ))),
    }
}

/// Python `x / 1000.0` 里的隐式 float 化（字符串 / 容器 ⇒ TypeError）
pub fn py_as_float(v: &PyVal) -> Result<f64, PyError> {
    match v {
        PyVal::Bool(true) => Ok(1.0),
        PyVal::Bool(false) => Ok(0.0),
        PyVal::Num(n) => {
            if n.is_float {
                Ok(n.raw.parse::<f64>().unwrap_or(f64::NAN))
            } else {
                Ok(n.raw
                    .parse::<BigInt>()
                    .ok()
                    .and_then(|b| b.to_f64())
                    .unwrap_or(f64::NAN))
            }
        }
        other => Err(PyError::type_err(format!(
            "unsupported operand type(s) for /: '{}' and 'float'",
            py_type_name(other)
        ))),
    }
}

/// Python `_scale(n)`：199670 ⇒ "20.0万"
pub fn py_scale(v: &PyVal) -> Result<String, PyError> {
    let n = py_int_or_zero(v)?;
    if n >= BigInt::from(10000) {
        let f = n.to_f64().unwrap_or(f64::NAN) / 10000.0;
        return Ok(format!("{}万", py_fixed1(f)));
    }
    Ok(n.to_string())
}

/// Python `time.strftime("%H:%M:%S")`。
///
/// ⚠️ **时区由调用方给**：Python/TS 用本机时区 ⇒ 判据会随机器漂移。
///    这里收一个 `offset_secs`（东八区 = 28800），秒向下取整后按 UTC 字段算 ——
///    这样期望表里只出现确定性的数字，不出现「跑在哪台机器上」。
pub fn py_strftime_hms(epoch_secs: f64, offset_secs: i64) -> String {
    let secs = epoch_secs.floor() as i64 + offset_secs;
    let s = secs.rem_euclid(86400);
    format!("{:02}:{:02}:{:02}", s / 3600, (s % 3600) / 60, s % 60)
}

/// 便捷：`py_repr` 的再导出（日志层要拼 `k=v`）
pub use crate::protocol::pystr::py_str;

/// Python `repr`（再导出，省得到处写两行 use）
pub fn repr(v: &PyVal) -> String {
    py_repr(v)
}

/// 便捷：把 `PyNum` 当 float 看（`pyFloatNum` 的对应物）
pub fn py_float_num(x: f64) -> PyNum {
    PyNum::new(crate::protocol::pyjson::py_float_repr(x))
}
