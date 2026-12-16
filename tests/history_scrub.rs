//! 判据：旧会话历史里的「草稿已隐藏」标记不许再进入上游提问（否则模型会复述给下游）。
use polymas::prompt::history::text_of;
use polymas::protocol::pyjson::{PyDict, PyVal};

#[test]
fn legacy_marker_is_scrubbed_from_history_text() {
    let mut d = PyDict::new();
    d.set(
        "content",
        PyVal::Str("想\n…（此处是上游的 JSON 草稿，已隐藏）\n完".to_owned()),
    );
    assert_eq!(text_of(&PyVal::Dict(d)).unwrap(), "想完");
}

#[test]
fn multimodal_text_parts_are_scrubbed_too() {
    let mut part = PyDict::new();
    part.set(
        "text",
        PyVal::Str("a\n…（此处是上游的 JSON 草稿，已隐藏）\nb".to_owned()),
    );
    let mut d = PyDict::new();
    d.set("content", PyVal::List(vec![PyVal::Dict(part)]));
    assert_eq!(text_of(&PyVal::Dict(d)).unwrap(), "ab");
}

#[test]
fn normal_text_is_untouched() {
    let mut d = PyDict::new();
    d.set("content", PyVal::Str("  原文  ".to_owned()));
    assert_eq!(text_of(&PyVal::Dict(d)).unwrap(), "原文");
}
