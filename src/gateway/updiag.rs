//! updiag —— 上游原始响应的「形状」留痕。
//!
//! ⭐⭐⭐ 为什么需要它（2026-12-17 用户要求）：
//!   生产里有 125 条 `empty_answer`，日志只写「上游未返回任何内容」
//!   ⇒ **分不清**是上游 200 空流、还是返回了一段我们不认识的载荷（限流 / 审核 / 非 SSE JSON）。
//!   ⇒ 这里把「状态码 / content-type / 字节数 / 事件数 / 前 512 字节原文」记在
//!   **thread-local**（一个 worker 线程一次只处理一个请求），由调用方在空答复时写进 trace。
//!
//! ⚠️ 纪律⑦：这些**只进 trace/日志**，一个字都不许进客户端对话流。
//! ⚠️ 纪律③：留痕本身不许静默失败（`begin` 在拿到响应头时必调）。
//!
//! ⚠️ 与 `clean_time` 同款一次性上下文：读走**不清**（同一轮可能要看两次），
//!   但下一个请求的 `begin` 会重置。

use std::cell::RefCell;

/// 只保留前 512 字节（够看清是 SSE 帧、JSON 错误、还是 HTML）。
const HEAD_MAX: usize = 512;

#[derive(Clone, Debug, Default)]
pub struct UpDiag {
    /// 是否已经 `begin` 过（没发过上游请求 ⇒ false）。
    pub active: bool,
    pub status: i64,
    pub content_type: String,
    pub bytes: usize,
    pub events: usize,
    /// 前 512 字节原文（**原始字节，未做编码修复**）。
    pub head: Vec<u8>,
    /// 头部是否被截断（超过 HEAD_MAX）。
    pub head_truncated: bool,
}

impl UpDiag {
    /// 前 512 字节按 UTF-8 宽松解码（非法字节替换成 `�`，不 panic）。
    pub fn head_text(&self) -> String {
        String::from_utf8_lossy(&self.head).into_owned()
    }

    /// trace / 日志用的一行形状描述（**没有正文**）。
    pub fn shape(&self) -> String {
        format!(
            "HTTP {} / {} 字节 / {} 事件 / content-type={}",
            self.status,
            self.bytes,
            self.events,
            if self.content_type.is_empty() {
                "(空)"
            } else {
                &self.content_type
            }
        )
    }
}

thread_local! {
    static DIAG: RefCell<UpDiag> = RefCell::new(UpDiag::default());
}

/// 拿到响应头时调用（**每个上游请求一次**，重置上一轮）。
pub fn begin(status: i64, headers: &[(String, String)]) {
    let content_type = headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case("content-type"))
        .map(|(_, v)| v.clone())
        .unwrap_or_default();
    DIAG.with(|d| {
        *d.borrow_mut() = UpDiag {
            active: true,
            status,
            content_type,
            ..UpDiag::default()
        };
    });
}

/// 收到一段响应体字节（只统计 + 留头 512 字节）。
pub fn push(chunk: &[u8]) {
    DIAG.with(|d| {
        let mut d = d.borrow_mut();
        d.bytes += chunk.len();
        let room = HEAD_MAX.saturating_sub(d.head.len());
        if room > 0 {
            let take = room.min(chunk.len());
            d.head.extend_from_slice(&chunk[..take]);
            if take < chunk.len() {
                d.head_truncated = true;
            }
        } else if !chunk.is_empty() {
            d.head_truncated = true;
        }
    });
}

/// 解析出一条 SSE 事件。
pub fn event() {
    DIAG.with(|d| d.borrow_mut().events += 1);
}

/// 当前请求的留痕快照（没发过上游 ⇒ `active=false`）。
pub fn snapshot() -> UpDiag {
    DIAG.with(|d| d.borrow().clone())
}
