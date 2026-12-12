//! `reasoning_cap()`（Python `polymas_log.py` 第 78~87 行）。
//!
//! ⭐ Python 那边是「懒导入 `polymas_agent`，读它的 `MAX_REASONING_CHARS`」；
//!   Rust 侧没有那个模块 ⇒ 用**可注入的 provider** 保持「单一真相源在别处」的语义：
//!   拿不到（provider 抛 / 返回 0）就返回 0（= 不判断封顶）。

use num_bigint::BigInt;
use std::sync::Mutex;

type Provider = Box<dyn FnMut() -> f64 + Send>;

static PROVIDER: Mutex<Option<Provider>> = Mutex::new(None);

/// Python: `int(getattr(polymas_agent, "MAX_REASONING_CHARS", 0) or 0)`，异常 ⇒ 0
///
/// ⚠️ 三个口径逐条对齐：
///   · `x or 0`：0 / -0 / NaN 都当 0
///   · `Infinity` ⇒ Python 侧 `int(inf)` 抛 OverflowError ⇒ 被吞成 0
///   · 非整数（1.5）走 `int()` ⇒ **向零截断**
pub fn reasoning_cap_from(provider: &mut dyn FnMut() -> f64) -> BigInt {
    let x = provider();
    if x == 0.0 || x.is_nan() || !x.is_finite() {
        return BigInt::from(0);
    }
    BigInt::from(x.trunc() as i64)
}

/// 生产用：走全局 provider（缺省 = 0）
pub fn reasoning_cap() -> BigInt {
    let mut guard = match PROVIDER.lock() {
        Ok(g) => g,
        Err(p) => p.into_inner(), // 中毒也要能用：这里只读一个常数，没有不变量可破
    };
    match guard.as_mut() {
        Some(p) => reasoning_cap_from(p.as_mut()),
        None => BigInt::from(0),
    }
}

pub fn set_reasoning_cap_provider(f: Box<dyn FnMut() -> f64 + Send>) {
    *PROVIDER.lock().unwrap_or_else(|p| p.into_inner()) = Some(f);
}

pub fn reset_reasoning_cap_provider() {
    *PROVIDER.lock().unwrap_or_else(|p| p.into_inner()) = None;
}
