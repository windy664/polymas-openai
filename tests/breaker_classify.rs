//! 判据：熔断只统计「上游不可用」；4xx 与凭证类错误不许把全站打停。
use polymas::gateway::gateway::counts_toward_breaker;
use polymas::gateway::upstreamclient::UpstreamError;

#[test]
fn client_errors_do_not_open_breaker() {
    for code in [400, 401, 403, 404, 422, 429] {
        assert!(
            !counts_toward_breaker(&UpstreamError::HttpStatus(code, "x".into())),
            "{code} 不该熔断"
        );
    }
    assert!(!counts_toward_breaker(&UpstreamError::AuthExpired(
        "x".into()
    )));
}

#[test]
fn upstream_failures_do_open_breaker() {
    for code in [500, 502, 503, 504] {
        assert!(counts_toward_breaker(&UpstreamError::HttpStatus(
            code,
            "x".into()
        )));
    }
    assert!(counts_toward_breaker(&UpstreamError::Timeout("t".into())));
    assert!(counts_toward_breaker(&UpstreamError::Transport("e".into())));
}
