//! 判据：Rust 的 `gateway/badanswer` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_badanswer_vectors.mjs` 直接 import
//! `src/gateway/badanswer.ts` 产出。

use polymas::gateway::badanswer::{
    is_bad_answer, is_degenerate, is_echo, is_empty_answer, is_error_object, is_persona_takeover,
    is_refusal, strip_html,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/gateway_badanswer_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_gateway_badanswer_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn s_of<'a>(c: &'a Value, k: &str) -> &'a str {
    c[k].as_str()
        .unwrap_or_else(|| panic!("字段 {k} 应是字符串"))
}

#[test]
fn strip_html_matches_ts() {
    let t = table();
    let cases = arr(&t, "stripHtml");
    assert!(cases.len() >= 22, "stripHtml 用例被删了（应 ≥22）");
    for c in cases {
        assert_eq!(
            strip_html(s_of(c, "input")),
            s_of(c, "expect"),
            "{:?}",
            c["input"]
        );
    }
}

#[test]
fn predicates_match_ts() {
    let t = table();
    let cases = arr(&t, "isEmptyAnswer");
    assert!(cases.len() >= 13, "isEmptyAnswer 用例被删了（应 ≥13）");
    for c in cases {
        assert_eq!(
            is_empty_answer(s_of(c, "input")),
            c["expect"].as_bool().unwrap(),
            "{:?}",
            c["input"]
        );
    }
    for c in arr(&t, "isErrorObject") {
        assert_eq!(
            is_error_object(s_of(c, "input")),
            c["expect"].as_bool().unwrap(),
            "{:?}",
            c["input"]
        );
    }
    for c in arr(&t, "isRefusal") {
        assert_eq!(
            is_refusal(s_of(c, "input")),
            c["expect"].as_bool().unwrap(),
            "{:?}",
            c["input"]
        );
    }
}

#[test]
fn echo_matches_ts() {
    let t = table();
    let cases = arr(&t, "isEcho");
    assert!(cases.len() >= 9, "isEcho 用例被删了（应 ≥9）");
    for c in cases {
        let a = s_of(c, "answer");
        let p = s_of(c, "prompt");
        assert_eq!(
            is_echo(a, p),
            c["expect"].as_bool().unwrap(),
            "{a:?} / {p:?}"
        );
    }
}

#[test]
fn degenerate_and_persona_match_ts() {
    let t = table();
    let cases = arr(&t, "isDegenerate");
    assert!(cases.len() >= 15, "isDegenerate 用例被删了（应 ≥15）");
    for c in cases {
        assert_eq!(
            is_degenerate(s_of(c, "input")),
            c["expect"].as_bool().unwrap(),
            "{:?}",
            c["input"]
        );
    }
    for c in arr(&t, "isPersonaTakeover") {
        assert_eq!(
            is_persona_takeover(s_of(c, "input")),
            c["expect"].as_bool().unwrap(),
            "{:?}",
            c["input"]
        );
    }
}

#[test]
fn bad_answer_matches_ts() {
    let t = table();
    let cases = arr(&t, "isBadAnswer");
    assert!(cases.len() >= 10, "isBadAnswer 用例被删了（应 ≥10）");
    for c in cases {
        let a = s_of(c, "answer");
        let p = s_of(c, "prompt");
        assert_eq!(
            is_bad_answer(a, p),
            c["expect"].as_bool().unwrap(),
            "{a:?} / {p:?}"
        );
    }
}
