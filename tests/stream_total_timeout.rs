//! 判据：流式请求的**总时长**上限。
//!
//! 两起事故（2026-12-16 / 12-17）都因为把 `reqwest blocking .timeout()` 当成
//! 「等首字节」用：默认 30s 砍首字慢的；后来 `clamp(1,180)` 砍总时长 >180s 的。
use polymas::gateway::net_http::stream_total_timeout;

#[test]
fn above_observed_max_round_trip() {
    // 生产实测最长**成功** 1332s（22 分钟，glm-5.3）⇒ 上限必须高于它，
    // 否则长思考/长回答的请求会被自己砍掉（2026-12-17 23:37 的 ms=180008 就是这样）。
    assert!(
        stream_total_timeout() >= 1332,
        "总时长上限 {} 低于已实测成功的 1332s",
        stream_total_timeout()
    );
    assert_eq!(stream_total_timeout(), 1800);
}

#[test]
fn never_the_reqwest_default_30() {
    // 事故形状：默认 30s 会把「32~42 秒才出首字」的上游请求全砍掉
    assert_ne!(stream_total_timeout(), 30);
}
