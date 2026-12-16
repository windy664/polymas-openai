//! 判据：Rust 的 `reasoning/gate` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_reasoning_gate_vectors.mjs` 直接 import
//! `src/reasoning/gate.ts` 产出。

use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps};
use polymas::reasoning::gate::{
    ReasoningGate, max_reasoning_chars_from, sanitize_reasoning, strip_reasoning_drafts,
    tool_calls_of,
};
use serde_json::Value;

const TABLE: &str = "tools/fixtures/reasoning_gate_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_reasoning_gate_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn dumps(v: &PyVal) -> String {
    py_dumps(v).expect("dumps 不该失败")
}

#[test]
fn max_chars_matches_ts() {
    let t = table();
    for c in arr(&t, "maxReasoning") {
        let raw = c["input"].as_str();
        assert_eq!(
            max_reasoning_chars_from(raw),
            c["expect"].as_i64().unwrap(),
            "{:?}",
            c["input"]
        );
    }
}

#[test]
fn strip_matches_ts() {
    let t = table();
    for c in arr(&t, "strip") {
        let (out, n) = strip_reasoning_drafts(c["input"].as_str().unwrap());
        assert_eq!(out, c["out"].as_str().unwrap(), "{:?}", c["input"]);
        assert_eq!(n as u64, c["n"].as_u64().unwrap(), "{:?}（n）", c["input"]);
    }
}

#[test]
fn sanitize_matches_ts() {
    let t = table();
    for c in arr(&t, "sanitize") {
        let cap = c["cap"].as_i64();
        let mut info = PyDict::new();
        let out = sanitize_reasoning(c["input"].as_str().unwrap(), cap, Some(&mut info));
        assert_eq!(out, c["out"].as_str().unwrap(), "{:?}", c["input"]);
        assert_eq!(
            dumps(&PyVal::Dict(info)),
            c["info"].as_str().unwrap(),
            "{:?}（info）",
            c["input"]
        );
    }
}

#[test]
fn gate_sequences_match_ts() {
    let t = table();
    for c in arr(&t, "gate") {
        let cap = c["cap"].as_i64();
        let mut g = ReasoningGate::new(cap);
        for op in c["ops"].as_array().unwrap() {
            let got = if op["op"].as_str().unwrap() == "feed" {
                g.feed(op["arg"].as_str().unwrap())
            } else {
                g.flush()
            };
            assert_eq!(
                got,
                op["out"].as_str().unwrap(),
                "{:?} / {:?}",
                c["cap"],
                op["arg"]
            );
        }
        let st = &c["state"];
        assert_eq!(g.buf, st["buf"].as_str().unwrap(), "{:?}（buf）", c["cap"]);
        assert_eq!(
            g.sent,
            st["sent"].as_i64().unwrap(),
            "{:?}（sent）",
            c["cap"]
        );
        assert_eq!(g.cut, st["cut"].as_bool().unwrap(), "{:?}（cut）", c["cap"]);
        assert_eq!(
            g.drafts as u64,
            st["drafts"].as_u64().unwrap(),
            "{:?}（drafts）",
            c["cap"]
        );
        assert_eq!(
            g.pending,
            st["pending"].as_bool().unwrap(),
            "{:?}（pending）",
            c["cap"]
        );
        let total = c["cutInfo"]["total"].as_i64();
        let (cut, shown, tot) = g.cut_info(total);
        assert_eq!(
            cut,
            c["cutInfo"]["cut"].as_bool().unwrap(),
            "{:?}（cutInfo.cut）",
            c["cap"]
        );
        assert_eq!(
            shown,
            c["cutInfo"]["shown"].as_i64().unwrap(),
            "{:?}（cutInfo.shown）",
            c["cap"]
        );
        assert_eq!(
            tot,
            c["cutInfo"]["total"].as_i64().unwrap(),
            "{:?}（cutInfo.total）",
            c["cap"]
        );
    }
}

#[test]
fn tool_calls_match_ts() {
    let t = table();
    for c in arr(&t, "toolCalls") {
        let calls: Vec<(String, String)> = c["calls"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let a = p.as_array().unwrap();
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        let stamp = c["stamp"].as_str().unwrap();
        let got: Vec<String> = tool_calls_of(&calls, stamp)
            .iter()
            .map(|d| dumps(&PyVal::Dict(d.clone())))
            .collect();
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(got, want, "{:?}", c["calls"]);
    }
}

/// 2026-12-16 用户要求：**网关内部账目不进客户端思考流** —— 草稿被挖掉后
/// 不许留下「此处是上游的 JSON 草稿，已隐藏」这类说明，一个字都不许有。
#[test]
fn draft_gap_never_mentions_gateway() {
    let (out, n) = strip_reasoning_drafts("a<tool>x</tool>b");
    assert_eq!(n, 1);
    assert_eq!(out, "ab");
    assert!(!out.contains("草稿"), "{out}");

    let mut g = ReasoningGate::new(None);
    let mut all = String::new();
    for c in ["a<tool na", "me=\"read\">x</tool>b"] {
        all.push_str(&g.feed(c));
    }
    all.push_str(&g.flush());
    assert_eq!(all, "ab");
    assert!(!all.contains("草稿"), "流式也不许出现：{all}");
}
