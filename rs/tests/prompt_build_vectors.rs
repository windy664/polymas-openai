//! 判据：Rust 的 `prompt/build` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_prompt_build_vectors.mjs` 直接 import
//! `src/prompt/build.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_prompt_build_vectors.mjs --write`；校验：`--check`。

use polymas::config::MapEnv;
use polymas::prompt::build::{AgentBuildOpts, build_agent_question, build_plain_question};
use polymas::prompt::family::ProtoFamily;
use polymas::protocol::index::JsonDiag;
use polymas::protocol::pyjson::{PyDict, PyVal, py_loads};
use polymas::protocol::tags::tool_specs;
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_build_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_build_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn load(text: &str) -> PyVal {
    py_loads(text).unwrap_or_else(|e| panic!("判据输入应能解析：{text:?}：{e:?}"))
}

fn env_of(c: &Value) -> MapEnv {
    let mut e = MapEnv::new();
    if let Some(obj) = c.get("env").and_then(Value::as_object) {
        for (k, v) in obj {
            if let Some(s) = v.as_str() {
                e = e.with(k, s);
            }
        }
    }
    e
}

fn diag_val(diag: &JsonDiag) -> PyVal {
    let mut d = PyDict::new();
    for (k, v) in diag.0.iter() {
        d.set(k.clone(), v.clone());
    }
    PyVal::Dict(d)
}

#[test]
fn plain_matches_ts() {
    let t = table();
    let cases = arr(&t, "plain");
    assert!(cases.len() >= 120, "plain 用例被删了（应 ≥120）");
    for c in cases {
        let env = env_of(c);
        let msgs = load(c["messages"].as_str().unwrap());
        let got = build_plain_question(
            &env,
            &msgs,
            "任务Q",
            c["forwardSystem"].as_bool().unwrap(),
            c["noHistory"].as_bool().unwrap(),
        );
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                got.ok().as_deref(),
                c["expect"].as_str(),
                "{} / env {:?} / noHistory {:?}",
                c["label"],
                c["env"],
                c["noHistory"]
            );
        } else {
            assert!(got.is_err(), "{} 应抛异常", c["label"]);
        }
    }
}

#[test]
fn agent_matches_ts() {
    let t = table();
    let cases = arr(&t, "agent");
    assert!(cases.len() >= 1200, "agent 用例被删了（应 ≥1200）");
    let allowed: Vec<String> = arr(&t, "allowed")
        .iter()
        .map(|x| x.as_str().unwrap().to_owned())
        .collect();
    for c in cases {
        let env = env_of(c);
        let msgs = load(c["messages"].as_str().unwrap());
        let tools = load(c["toolsV"].as_str().unwrap());
        let family = match c["family"].as_str().unwrap() {
            "kimi" => ProtoFamily::Kimi,
            "deepseek" => ProtoFamily::Deepseek,
            _ => ProtoFamily::Empty,
        };
        let mut diag = JsonDiag::new();
        let opts = AgentBuildOpts {
            kimi_native_history: c["kimiNativeHistory"].as_bool().unwrap(),
            allowed: allowed.clone(),
            specs: tool_specs(&tools),
            no_history: c["noHistory"].as_bool().unwrap(),
        };
        let got = build_agent_question(
            &env,
            &msgs,
            &tools,
            "任务Q",
            c["forwardSystem"].as_bool().unwrap(),
            c["envExtra"].as_str().unwrap(),
            family,
            &opts,
            &mut diag,
        );
        let want_diag = load(c["diag"].as_str().unwrap());
        assert_eq!(
            diag_val(&diag),
            want_diag,
            "{} / {} / {}（diag）",
            c["label"],
            c["tools"],
            c["opt"]
        );
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                got.ok().as_deref(),
                c["expect"].as_str(),
                "{} / {} / {} / env {:?}",
                c["label"],
                c["tools"],
                c["opt"],
                c["env"]
            );
        } else {
            assert!(
                got.is_err(),
                "{} / {} / {} 应抛异常",
                c["label"],
                c["tools"],
                c["opt"]
            );
        }
    }
}
