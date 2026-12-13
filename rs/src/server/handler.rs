//! handler —— OpenAI 兼容层的响应外壳（TS `src/server/handler.ts`，452 行）。
//!
//! ⚠️ **本刀只搬 `fmtStreamEvents`**（gateway 需要它把上游非答复事件压成一句）。
//! 其余（鉴权 / 路由 / 早退）仍未搬 ⇒ 本文件**不打勾**。

use crate::protocol::pyjson::py_slice;

/// Python `_fmt_stream_events(events)`：上游非答复事件压成一句（最多 4 条，截 200 码点）。
pub fn fmt_stream_events(events: &[(String, String)]) -> String {
    if events.is_empty() {
        return String::new();
    }
    let parts: Vec<String> = events
        .iter()
        .take(4)
        .map(|(kind, text)| {
            if text.is_empty() {
                kind.clone()
            } else {
                format!("{kind}={text}")
            }
        })
        .collect();
    py_slice(&parts.join("; "), 0, Some(200))
}
