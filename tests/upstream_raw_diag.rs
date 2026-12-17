//! 判据：空答复时的「上游原始响应留痕」（`gateway::updiag`）。
//!
//! 2026-12-17 用户要求：125 条 `empty_answer` 只写「上游未返回任何内容」，
//! 分不清空流 / 限流 / 审核 / 非 SSE JSON。留痕必须能回答：
//! 状态码、content-type、字节数、事件数、前 512 字节原文。
use polymas::gateway::updiag;

fn ct(s: &str) -> Vec<(String, String)> {
    vec![("Content-Type".to_owned(), s.to_owned())]
}

#[test]
fn records_status_bytes_and_head() {
    updiag::begin(200, &ct("application/json"));
    updiag::push(b"{\"code\":500,\"msg\":\"\xe9\x99\x90\xe6\xb5\x81\"}");
    let d = updiag::snapshot();
    assert!(d.active);
    assert_eq!(d.status, 200);
    assert_eq!(d.content_type, "application/json");
    assert_eq!(d.bytes, 27);
    assert_eq!(d.events, 0, "没解析出 SSE 事件");
    assert!(
        d.head_text().contains("\"code\":500"),
        "头部原文丢了：{:?}",
        d.head_text()
    );
    assert!(d.shape().contains("27 字节"));
}

#[test]
fn head_is_capped_at_512_and_flags_truncation() {
    updiag::begin(200, &ct("text/event-stream"));
    let big = vec![b'x'; 600];
    updiag::push(&big);
    let d = updiag::snapshot();
    assert_eq!(d.bytes, 600, "字节数要统计全量，不是只数头部");
    assert_eq!(d.head.len(), 512, "只留前 512 字节");
    assert!(
        d.head_truncated,
        "超长必须标出来（否则会以为上游就发了这么多）"
    );
}

#[test]
fn events_are_counted_and_begin_resets() {
    updiag::begin(200, &ct("text/event-stream"));
    updiag::push(b"event:ANSWER\ndata:{}\n\n");
    updiag::event();
    let d = updiag::snapshot();
    assert_eq!(d.events, 1);

    // 下一个请求必须从零开始（thread-local 不能带着上一轮的头）
    updiag::begin(502, &[]);
    let d2 = updiag::snapshot();
    assert!(d2.active);
    assert_eq!(d2.status, 502);
    assert_eq!(d2.bytes, 0);
    assert_eq!(d2.events, 0);
    assert!(d2.head.is_empty());
    assert!(d2.content_type.is_empty());
}

#[test]
fn no_upstream_call_means_inactive() {
    // 全新线程 ⇒ 没有 begin ⇒ active=false（调用方据此决定要不要写 trace）
    std::thread::spawn(|| {
        let d = updiag::snapshot();
        assert!(!d.active);
    })
    .join()
    .unwrap();
}
