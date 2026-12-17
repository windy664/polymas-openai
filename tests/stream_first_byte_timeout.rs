//! 判据：流式请求等首字节的上限不能是 reqwest 的默认 30 秒（2026-12-16 事故）。
use polymas::gateway::net_http::stream_first_byte_timeout;

#[test]
fn follows_request_timeout_within_cap() {
    assert_eq!(stream_first_byte_timeout(120), 120);
    assert_eq!(
        stream_first_byte_timeout(600),
        180,
        "长 prompt 也要封顶 180s"
    );
    assert_eq!(stream_first_byte_timeout(0), 1);
    assert_eq!(stream_first_byte_timeout(-5), 1);
}

#[test]
fn never_the_reqwest_default_30() {
    // 事故形状：默认 30s 会把「32~42 秒才出首字」的上游请求全砍掉
    for t in [60, 120, 600] {
        assert_ne!(stream_first_byte_timeout(t), 30);
    }
}
