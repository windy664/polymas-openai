//! 判据：Rust 的 `prompt/retry` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_retry_vectors.mjs` 直接 import `src/prompt/retry.ts`
//! 产出（只调 TS 实现，不读 `rs/` 任何代码）⇒ 期望与被测对象不同源。
//! 生表：`node tools/gen_prompt_retry_vectors.mjs --write`；校验：`--check`。

use polymas::prompt::retry::{
    RetryTrigger, max_retries_for, retry_allowed, retry_ok_for, retry_trigger_of,
};
use polymas::protocol::index::JsonDiag;
use polymas::protocol::pyjson::{PyNum, PyVal};
use polymas::protocol::tags::{Call, ToolSpec, ToolSpecs};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_retry_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_retry_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn pyval(v: &Value) -> PyVal {
    match v {
        Value::Null => PyVal::None,
        Value::Bool(b) => PyVal::Bool(*b),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                PyVal::Num(PyNum::from_i64(i))
            } else {
                PyVal::Num(PyNum::new(n.to_string()))
            }
        }
        Value::String(s) => PyVal::Str(s.clone()),
        Value::Array(a) => PyVal::List(a.iter().map(pyval).collect()),
        Value::Object(o) => {
            let mut d = polymas::protocol::pyjson::PyDict::new();
            for (k, val) in o {
                d.set(k.clone(), pyval(val));
            }
            PyVal::Dict(d)
        }
    }
}

fn diag_of(v: &Value) -> Option<JsonDiag> {
    if v.is_null() {
        return None;
    }
    let mut d = JsonDiag::new();
    for (k, val) in v.as_object().expect("diag 应是对象或 null") {
        d.set(k, pyval(val));
    }
    Some(d)
}

fn calls_of(v: &Value) -> Vec<Call> {
    v.as_array()
        .expect("calls 应是数组")
        .iter()
        .map(|pair| {
            let p = pair.as_array().expect("调用应是 [name,args]");
            Call {
                name: p[0].as_str().unwrap().to_owned(),
                args: p[1].as_str().unwrap().to_owned(),
            }
        })
        .collect()
}

fn specs_of(t: &Value) -> ToolSpecs {
    let mut out = ToolSpecs::new();
    for (name, s) in t["specs"].as_object().expect("缺 specs") {
        let required = s["required"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_owned())
            .collect();
        let props = s["props"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        out.insert(name.clone(), ToolSpec { props, required });
    }
    out
}

fn expect_trigger(v: &Value) -> Option<RetryTrigger> {
    if v.is_null() {
        return None;
    }
    Some(RetryTrigger {
        reason: v["reason"].as_str().unwrap().to_owned(),
        detail: v["detail"].as_str().unwrap().to_owned(),
    })
}

#[test]
fn trigger_matches_ts() {
    let t = table();
    let specs = specs_of(&t);
    let cases = arr(&t, "trigger");
    assert!(cases.len() >= 28, "用例被删了（应 ≥28）");
    for c in cases {
        let diag = diag_of(&c["diag"]);
        let calls = calls_of(&c["calls"]);
        let empty = c["upstreamEmpty"].as_bool().unwrap();
        assert_eq!(
            retry_trigger_of(diag.as_ref(), &calls, &specs, empty),
            expect_trigger(&c["expect"]),
            "{}",
            c["label"].as_str().unwrap()
        );
    }
}

#[test]
fn max_retries_matches_ts() {
    let t = table();
    let cases = arr(&t, "maxRetries");
    assert!(cases.len() >= 10, "用例被删了（应 ≥10）");
    for c in cases {
        let reason = c["reason"].as_str();
        assert_eq!(
            max_retries_for(reason),
            c["expect"].as_i64().unwrap(),
            "reason={reason:?}"
        );
    }
}

#[test]
fn allowed_matches_ts() {
    let t = table();
    let cases = arr(&t, "allowed");
    assert!(cases.len() >= 56, "用例被删了（应 ≥56）");
    for c in cases {
        let arm = c["arm"].as_str().unwrap();
        let first = c["firstMs"].as_i64().unwrap();
        let cap = c["capMs"].as_i64().unwrap();
        assert_eq!(
            retry_allowed(arm, first, cap),
            c["expect"].as_bool().unwrap(),
            "arm={arm:?} first={first} cap={cap}"
        );
    }
}

#[test]
fn retry_ok_matches_ts() {
    let t = table();
    let specs = specs_of(&t);
    let cases = arr(&t, "retryOk");
    assert!(cases.len() >= 9, "用例被删了（应 ≥9）");
    for c in cases {
        let kind = c["kind"].as_str().unwrap();
        let calls = calls_of(&c["calls"]);
        let text = c["textNonEmpty"].as_bool().unwrap();
        let broken = c["protoBroken"].as_bool().unwrap();
        assert_eq!(
            retry_ok_for(kind, &calls, &specs, text, broken),
            c["expect"].as_i64().unwrap(),
            "{}",
            c["label"].as_str().unwrap()
        );
    }
}
