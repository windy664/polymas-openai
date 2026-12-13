//! 判据：Rust 的 `prompt/history` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_prompt_history_vectors.mjs` 直接 import
//! `src/prompt/history.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_prompt_history_vectors.mjs --write`；校验：`--check`。
//!
//! ⚠️ 值输入存 **JSON 文本**，Rust 侧用 `py_loads` 还原（IndexMap 保序）。
//! ⚠️ 每个用例可带 `env`：TS 侧临时改 `process.env`，Rust 侧用 `MapEnv` —— 同一组键。

use polymas::config::MapEnv;
use polymas::prompt::family::HistCallFmt;
use polymas::prompt::history::{
    ClipResult, clip_history, format_env_facts, is_toolish_user_text, pick_quest,
    render_history_parts, text_of, tool_call_summary,
};
use polymas::protocol::pyjson::{PyVal, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_history_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_history_vectors.mjs --write）")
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

fn strs(v: &Value) -> Vec<String> {
    v.as_array()
        .unwrap_or_else(|| panic!("应是数组：{v}"))
        .iter()
        .map(|x| x.as_str().unwrap().to_owned())
        .collect()
}

#[test]
fn text_of_matches_ts() {
    let t = table();
    let cases = arr(&t, "textOf");
    assert!(cases.len() >= 10, "textOf 用例被删了（应 ≥10）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let got = text_of(&v);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.ok().as_deref(), c["expect"].as_str(), "{}", c["input"]);
        } else {
            assert!(got.is_err(), "{} 应抛异常", c["input"]);
        }
    }
}

#[test]
fn tool_call_summary_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolCallSummary");
    assert!(cases.len() >= 27, "toolCallSummary 用例被删了（应 ≥27）");
    for c in cases {
        let env = env_of(c);
        let v = load(c["input"].as_str().unwrap());
        let got = tool_call_summary(&env, &v);
        match c["expect"].as_str() {
            None => assert_eq!(got.expect("不该抛异常"), None, "{}", c["input"]),
            Some(want) => assert_eq!(
                got.expect("不该抛异常").as_deref(),
                Some(want),
                "{}（env {:?}）",
                c["input"],
                c["env"]
            ),
        }
    }
}

#[test]
fn clip_history_matches_ts() {
    let t = table();
    let cases = arr(&t, "clip");
    assert!(cases.len() >= 120, "clip 用例被删了（应 ≥120）");
    for c in cases {
        let env = env_of(c);
        let parts = strs(&c["parts"]);
        let ratio = c["ratio"].as_f64();
        match clip_history(&env, &parts, c["limit"].as_i64().unwrap(), ratio) {
            Ok(ClipResult {
                head,
                tail,
                omitted,
            }) => {
                assert!(
                    c["expect"].is_object(),
                    "TS 抛异常而 Rust 成功：{:?}",
                    c["parts"]
                );
                assert_eq!(head, strs(&c["expect"]["head"]), "{:?}", c["parts"]);
                assert_eq!(tail, strs(&c["expect"]["tail"]), "{:?}", c["parts"]);
                assert_eq!(
                    omitted as i64,
                    c["expect"]["omitted"].as_i64().unwrap(),
                    "{:?}",
                    c["parts"]
                );
            }
            Err(_) => assert!(
                !c["expect"].is_object(),
                "TS 成功而 Rust 抛异常：{:?} / env {:?}",
                c["parts"],
                c["env"]
            ),
        }
    }
}

#[test]
fn toolish_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolish");
    for c in cases {
        assert_eq!(
            is_toolish_user_text(c["input"].as_str().unwrap()),
            c["expect"].as_bool().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn pick_quest_matches_ts() {
    let t = table();
    let cases = arr(&t, "pickQuest");
    for c in cases {
        let env = env_of(c);
        let v = load(c["messages"].as_str().unwrap());
        let got = pick_quest(&env, &v, c["fallback"].as_str().unwrap());
        assert_eq!(got.0, c["expect"][0].as_i64().unwrap(), "{}", c["label"]);
        assert_eq!(
            got.1,
            c["expect"][1].as_str().unwrap(),
            "{}（env {:?}）",
            c["label"],
            c["env"]
        );
    }
}

#[test]
fn render_history_matches_ts() {
    let t = table();
    let cases = arr(&t, "renderHistoryParts");
    assert!(
        cases.len() >= 130,
        "renderHistoryParts 用例被删了（应 ≥130）"
    );
    for c in cases {
        let env = env_of(c);
        let v = load(c["messages"].as_str().unwrap());
        let PyVal::List(msgs) = v else {
            panic!("messages 应是数组");
        };
        let fmt = match c["fmt"].as_str().unwrap() {
            "dsml" => HistCallFmt::Dsml,
            _ => HistCallFmt::Prose,
        };
        let got = render_history_parts(
            &env,
            &msgs,
            c["lastUser"].as_i64().unwrap(),
            c["forwardSystem"].as_bool().unwrap(),
            fmt,
        );
        match c["expect"].as_array() {
            None => assert!(got.is_err(), "{} 应抛异常", c["label"]),
            Some(_) => assert_eq!(
                got.expect("不该抛异常"),
                strs(&c["expect"]),
                "{}（env {:?}）",
                c["label"],
                c["env"]
            ),
        }
    }
}

#[test]
fn env_facts_match_ts() {
    let t = table();
    let cases = arr(&t, "formatEnvFacts");
    for c in cases {
        let v = load(c["facts"].as_str().unwrap());
        let PyVal::List(items) = v else {
            panic!("facts 应是数组");
        };
        let facts: Vec<(String, String)> = items
            .iter()
            .map(|it| {
                let PyVal::List(pair) = it else {
                    panic!("fact 应是二元组");
                };
                let PyVal::Str(k) = &pair[0] else {
                    panic!("键应是字符串");
                };
                let PyVal::Str(v) = &pair[1] else {
                    panic!("值应是字符串");
                };
                (k.clone(), v.clone())
            })
            .collect();
        assert_eq!(
            format_env_facts(&facts, c["extra"].as_str().unwrap()),
            c["expect"].as_str().unwrap(),
            "{:?}",
            c["facts"]
        );
    }
}
