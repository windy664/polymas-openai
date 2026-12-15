//! Python `_human(rec)`（`polymas_log.py` 第 89~144 行）—— **给人看的一行**。
//!
//! ⚠️ 判据逐字对齐（含单位 / 顺序 / 分隔符 ` │ ` / 空值显示）。
//! ⚠️ 非 request 事件：字段顺序 = rec 的插入序；跳过 `ts` / `event`；跳过 `None` 与 `""`。
//! ⚠️ 时间戳由调用方给（`hms`）：本函数**不读时钟、不碰时区**，判据才能逐字节对拍。

use crate::log::cap::reasoning_cap;
use crate::log::format::{PyError, py_as_float, py_fixed1, py_int_or_zero, py_scale};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_slice, py_truthy};
use crate::protocol::pystr::py_str;
use num_bigint::BigInt;

/// Python `x or dflt`
fn py_or<'a>(v: &'a PyVal, dflt: &'a PyVal) -> &'a PyVal {
    if py_truthy(v) { v } else { dflt }
}

/// request 事件末尾按固定顺序追加的字段（顺序是契约）
const TAIL: [&str; 10] = [
    "status",
    "tool_calls",
    "auto",
    "ct",
    "agent",
    "stream",
    "proto_broken",
    "truncated",
    "loose_json",
    "finish",
];

fn get<'a>(d: &'a PyDict, k: &str) -> &'a PyVal {
    static NONE: PyVal = PyVal::None;
    d.get(k).unwrap_or(&NONE)
}

/// Python `_human(rec)`（`cap_fn` = reasoning 封顶值来源，缺省走全局 provider）
pub fn human(
    rec: &PyDict,
    hms: &str,
    cap_fn: &mut dyn FnMut() -> BigInt,
) -> Result<String, PyError> {
    let zero = PyVal::Num(PyNum::new("0"));
    let ev = get(rec, "event");

    if !matches!(ev, PyVal::Str(s) if s == "request") {
        let mut parts: Vec<String> = Vec::new();
        // ⚠️ Python: `rec.get("event", "ev")` —— 键**缺失**才是 "ev"；键在但值是 None ⇒ "None"
        let name = if rec.has("event") {
            py_str(ev)
        } else {
            "ev".to_owned()
        };
        parts.push(format!("[polymas-{name}]"));
        parts.push(hms.to_owned());
        for k in rec.keys() {
            if k == "ts" || k == "event" {
                continue;
            }
            let v = get(rec, k);
            // ⚠️ Python: `if v is None or v == ""` ⇒ 0 / False / [] 都不等于 ""，会被打印
            if v.is_none() || matches!(v, PyVal::Str(s) if s.is_empty()) {
                continue;
            }
            parts.push(format!("{k}={}", py_str(v)));
        }
        return Ok(parts.join(" "));
    }

    let ok = py_int_or_zero(get(rec, "ok"))?;
    let mark = if ok != BigInt::ZERO { "OK " } else { "FAIL" };
    let model = py_str(py_or(get(rec, "model"), &PyVal::Str("-".to_owned())));
    let up = py_str(py_or(get(rec, "upstream"), &PyVal::Str("-".to_owned())));
    let pair = if model == up {
        model
    } else {
        format!("{model}→{up}")
    };
    let total = {
        let ms = py_int_or_zero(get(rec, "ms"))?;
        ms.to_string().parse::<f64>().unwrap_or(f64::NAN) / 1000.0
    };

    let sec = |key: &str| -> Result<String, PyError> {
        let v = get(rec, key);
        if v.is_none() {
            return Ok("-".to_owned());
        }
        // ⚠️ Python: `(v or 0) / 1000.0` ⇒ v 是真值字符串时抛 TypeError
        Ok(py_fixed1(py_as_float(py_or(v, &zero))? / 1000.0))
    };

    let mut segs: Vec<String> = Vec::new();
    segs.push(format!("[polymas-req] {hms} {mark} {pair}"));
    segs.push(format!("{}s", py_fixed1(total)));
    segs.push(format!(
        "首字{} 思考{}",
        sec("first_r_ms")?,
        sec("think_ms")?
    ));
    segs.push(format!(
        "{}字",
        py_scale(py_or(get(rec, "prompt_chars"), &zero))?
    ));
    // ⚠️ %s of None ⇒ "None"（不是 "-"）
    segs.push(format!(
        "in={} out={}",
        py_str(get(rec, "tokens_in")),
        py_str(get(rec, "tokens_out"))
    ));
    segs.push(format!(
        "思考={}字",
        py_scale(py_or(get(rec, "reasoning_chars"), &zero))?
    ));

    let cap = cap_fn();
    let rc = py_int_or_zero(get(rec, "reasoning_chars"))?;
    if cap != BigInt::ZERO && rc > cap {
        segs.push(format!(
            "✂思考封顶(客户端只收到前{}字)",
            py_scale(&PyVal::Num(PyNum::new(cap.to_string())))?
        ));
    }

    let mut tail: Vec<String> = Vec::new();
    for k in TAIL.iter() {
        let v = get(rec, k);
        if v.is_none() || matches!(v, PyVal::Str(s) if s.is_empty()) {
            continue;
        }
        tail.push(format!("{k}={}", py_str(v)));
    }

    let mut line = segs.join(" │ ");
    if !tail.is_empty() {
        line.push_str(" │ ");
        line.push_str(&tail.join(" "));
    }
    if py_truthy(get(rec, "error")) {
        // ⚠️ str(...)[:120] 是**码点**切片
        line.push_str(" │ ⚠ ");
        line.push_str(&py_slice(&py_str(get(rec, "error")), 0, Some(120)));
    }
    Ok(line)
}

/// 生产用：cap 取全局 provider
pub fn human_default(rec: &PyDict, hms: &str) -> Result<String, PyError> {
    human(rec, hms, &mut || reasoning_cap())
}
