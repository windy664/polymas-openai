//! 判据：凭证「启动时过期、后来被 sidecar 刷新」后，网关要能自己补一次预热。
//!
//! 2026-12-15 生产事故：warmup 拿到空课程列表却把 warmed 置 true ⇒
//! 之后每个请求都报「拿不到课程列表（凭证可能已过期）」，直到手动重启。
use polymas::gateway::gateway::{catalog_ready, needs_rewarm};

#[test]
fn rewarm_when_warmed_but_catalog_empty() {
    assert!(needs_rewarm(true, true), "热身过但目录为空 ⇒ 必须补一次");
}

#[test]
fn no_rewarm_in_other_cases() {
    assert!(!needs_rewarm(true, false), "正常运行时零额外请求");
    // ⚠️ 「还没热身过」保持旧行为（TS 对拍判据钉着它：resolve 应失败）
    assert!(!needs_rewarm(false, false));
    assert!(!needs_rewarm(false, true));
}

/// 请求入口的判断：只有「热身成功 + 目录非空」才算可用
#[test]
fn catalog_ready_only_when_warmed_and_non_empty() {
    assert!(catalog_ready(true, false));
    assert!(!catalog_ready(true, true));
    assert!(!catalog_ready(false, false));
    assert!(!catalog_ready(false, true));
}
