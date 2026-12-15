//! retry —— 「上游答复不可用 ⇒ 把**同一个请求**重发一次」的触发判定（纯函数）。
//!
//! TS `src/prompt/retry.ts`（96 行）的逐条移植。
//!
//! ⭐ 2026-12-07 用户拍板：不要让下游停住，实在用不了就**让上游重发一次**。
//! 触发条件收窄到两类（都只判「这一轮能不能用」，不判「模型好不好」）：
//! ① 解析层拒派（`proto_broken` 且一个调用都没派出去）；
//! ② 派得出调用，但**有**调用缺必填参数（键缺失 / 值为空）。
//! ⚠️ 限 1 次（原生调用被写断时 2 次，见 [`max_retries_for`]）。
//! ⛔ 重发 = 把**逐字相同的请求**再发一次，一个字节都不许加。

use crate::protocol::index::JsonDiag;
use crate::protocol::pyjson::{PyVal, py_dumps_compact, py_truthy};
use crate::protocol::tags::{Call, ToolSpecs};
use crate::protocol::usable::unusable_calls;

/// 重发触发原因：机器可读的 `reason` 进请求日志，`detail` **只进日志**。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetryTrigger {
    /// 机器可读原因（进请求日志 `retry_reason`）
    pub reason: String,
    /// 给人看的说明（**只进日志**，绝不进发给上游的 question，也不进客户端流）
    pub detail: String,
}

/// JS `String(v)` 的够用版：只覆盖 diag 里会出现的类型。
///
/// ⚠️ 别换成 `py_str`：JS 的 `String(true)` 是 `"true"`，Python 的 `str(True)` 是 `"True"`。
fn js_string(v: &PyVal) -> String {
    match v {
        PyVal::Str(s) => s.clone(),
        PyVal::Bool(b) => b.to_string(),
        PyVal::None => "null".to_owned(),
        PyVal::Num(n) => n.raw.clone(),
        other => py_dumps_compact(other).unwrap_or_default(),
    }
}

/// `diag["proto_shape"] ?? "unknown"` 的 JS 语义：缺键 / null ⇒ `"unknown"`，空串仍是空串。
fn proto_shape_of(diag: &JsonDiag) -> String {
    match diag.get("proto_shape") {
        None | Some(PyVal::None) => "unknown".to_owned(),
        Some(v) => js_string(v),
    }
}

/// 这一轮要不要重发；`None` = 不重发。
pub fn retry_trigger_of(
    diag: Option<&JsonDiag>,
    calls: &[Call],
    specs: &ToolSpecs,
    upstream_empty: bool,
) -> Option<RetryTrigger> {
    if calls.is_empty() {
        if let Some(d) = diag
            && d.get("proto_broken").is_some_and(py_truthy)
        {
            let shape = proto_shape_of(d);
            return Some(RetryTrigger {
                reason: format!("refused:{shape}"),
                detail: format!("工具调用块没写完整（{shape}）"),
            });
        }

        // ⭐ 2026-12-07 生产实证：上游对长上下文偶发「静默 180 秒后关流」——
        // 14 条精确 180.1~180.5s、零事件、零首字节、proto_broken=0，网关当正常 EOF 记成
        // 空答复，而 broken_retry 一次都没兜住（原先不在触发条件里）。
        // ⇒「上游这一轮没给任何内容」原样重发一次；正常正文（false）行为逐字不变。
        if upstream_empty {
            return Some(RetryTrigger {
                reason: "upstream_empty".to_owned(),
                detail: "上游这一轮没给任何内容".to_owned(),
            });
        }
        return None; // 正常正文 ⇒ 不重发
    }

    let bad = unusable_calls(calls, specs);
    if bad.is_empty() {
        return None;
    }
    let parts: Vec<String> = bad
        .iter()
        .map(|b| {
            let names: Vec<&str> = b
                .missing
                .iter()
                .chain(b.empty.iter())
                .map(String::as_str)
                .collect();
            let tail = if b.missing.is_empty() {
                " 为空"
            } else {
                " 缺失"
            };
            format!("{} 的必填参数 {}{tail}", b.name, names.join("/"))
        })
        .collect();
    Some(RetryTrigger {
        reason: format!(
            "missing_required:{}",
            bad.iter()
                .map(|b| b.name.as_str())
                .collect::<Vec<_>>()
                .join(",")
        ),
        detail: parts.join("；"),
    })
}

/// 该触发原因最多重发几次（2026-12-13 用户要求）。
///
/// ⭐ 原生调用被上游**写断**（`refused:native_truncated` / `refused:native_no_name` …）是**随机**退化：
/// 同样的输入下一轮常常就好，与内容无关 ⇒ 值得多给一次。
/// 其余原因（缺必填参数 / 空答复）仍是 1 次 —— 那两类重发一次没救回来，多半重发第二次也没用。
pub fn max_retries_for(reason: Option<&str>) -> i64 {
    if reason.is_some_and(|r| r.starts_with("refused:native_")) {
        return 2;
    }
    1
}

/// 臂 + 第一轮耗时 → 这次到底重不重发（纯函数，便于判据）。
///
/// `arm`：`broken_retry_arm` 的结果：`off` / `on` / `a` / `b`。
/// `cap_ms`：`retry_max_first_ms` 的结果；`<= 0` = 不限。
pub fn retry_allowed(arm: &str, first_ms: i64, cap_ms: i64) -> bool {
    if arm != "on" && arm != "a" {
        return false;
    }
    if cap_ms > 0 && first_ms > cap_ms {
        return false;
    }
    true
}

/// 重发以后「这一轮算不算可用」（纯函数，进日志 `retry_ok`）。
///
/// ⭐ 2026-12-07 用户要求把「上游零内容」纳入重发 ⇒ `retry_ok` 不能再只认 tool_calls：
/// 重发拿到**非空正文**也算救回来了；拿到可用调用也算；调用缺参/仍然空正文才算失败。
///
/// - `kind`：解析结果类型：`calls` / `text`
/// - `proto_broken`：这一轮协议是否坏 ⇒ 文本不算救回
pub fn retry_ok_for(
    kind: &str,
    calls: &[Call],
    specs: &ToolSpecs,
    text_non_empty: bool,
    proto_broken: bool,
) -> i64 {
    if kind == "calls" {
        return if unusable_calls(calls, specs).is_empty() {
            1
        } else {
            0
        };
    }
    // ⭐⭐ 协议坏（模型本来要调工具、块没写完整）时，拿到正文**不算**救回
    //    —— 那正是「只发文本、没有工具调用」，必须记成失败。
    if proto_broken {
        return 0;
    }
    if text_non_empty { 1 } else { 0 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn max_retries_native_gets_two() {
        assert_eq!(max_retries_for(Some("refused:native_truncated")), 2);
        assert_eq!(max_retries_for(Some("refused:no_candidate")), 1);
        assert_eq!(max_retries_for(None), 1);
    }
}
