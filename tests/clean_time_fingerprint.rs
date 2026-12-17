//! 判据：`POLYMAS_CLEAN_TIME=fingerprint` —— 新会话首轮清一次上游，不靠时间。
use std::collections::BTreeMap;

use polymas::server::handler::clean_time_mode;
use polymas::server::idle::{IdleStore, mark_seen};

#[test]
fn mode_is_accepted() {
    let mut env = BTreeMap::new();
    env.insert("POLYMAS_CLEAN_TIME".to_owned(), "fingerprint".to_owned());
    assert_eq!(clean_time_mode(&env), "fingerprint");
    env.insert("POLYMAS_CLEAN_TIME".to_owned(), "off".to_owned());
    assert_eq!(clean_time_mode(&env), "off");
    env.insert("POLYMAS_CLEAN_TIME".to_owned(), "wat".to_owned());
    assert_eq!(clean_time_mode(&env), "off", "未知值必须当 off");
}

#[test]
fn first_sight_is_new_session_then_not() {
    let mut s = IdleStore::new();
    assert!(mark_seen(&mut s, "k1", 100.0), "首次必须算新会话");
    assert!(!mark_seen(&mut s, "k1", 101.0), "同一指纹不再算新会话");
    assert!(mark_seen(&mut s, "k2", 102.0), "不同指纹是新会话");
}

#[test]
fn time_gap_does_not_matter() {
    let mut s = IdleStore::new();
    assert!(mark_seen(&mut s, "k", 0.0));
    // 隔一年也还是同一个会话 ⇒ 不清（15 分钟空闲判定已停用）
    assert!(!mark_seen(&mut s, "k", 31_536_000.0));
}

#[test]
fn session_reset_only_for_new_fingerprint_or_always() {
    use polymas::server::handler::session_reset;
    assert!(session_reset(false, "fingerprint", true), "新会话首轮要清");
    assert!(!session_reset(false, "fingerprint", false), "同会话不清");
    assert!(session_reset(false, "always", false));
    assert!(!session_reset(false, "off", true));
    // 兼容：空闲判定若仍被打开
    assert!(session_reset(true, "off", false));
}
