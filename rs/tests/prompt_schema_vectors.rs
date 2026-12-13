//! 判据：Rust 的 `prompt/schema` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_schema_vectors.mjs` 直接 import `src/prompt/schema.ts`
//! 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//!
//! ⚠️ 输入是 **JSON 文本**，不是 JSON 对象：键序参与这一层的语义
//! （`compact_params` 的输出键序是契约）⇒ Rust 侧必须用 `py_loads` 还原（IndexMap 保序），
//! 不能拿 `serde_json::Value`（默认 BTreeMap 会重排）。
//!
//! 生表：`node tools/gen_prompt_schema_vectors.mjs --write`；校验：`--check`。

use polymas::prompt::schema::{
    compact_params, declared_tool_names, dump_params_fallback, enum_suffix, param_desc, prop_type,
    prop_type_deep, tool_fn,
};
use polymas::protocol::pyjson::{py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_schema_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_schema_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn load(input: &str) -> polymas::protocol::pyjson::PyVal {
    py_loads(input).unwrap_or_else(|e| panic!("判据输入应能解析：{input:?}：{e:?}"))
}

#[test]
fn tool_fn_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolFn");
    assert!(cases.len() >= 8, "用例被删了（应 ≥8）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let got = py_dumps(&polymas::protocol::pyjson::PyVal::Dict(tool_fn(&v))).unwrap();
        assert_eq!(got, c["expect"].as_str().unwrap(), "{}", c["input"]);
    }
}

#[test]
fn declared_names_match_ts() {
    let t = table();
    let cases = arr(&t, "declared");
    assert!(cases.len() >= 7, "用例被删了（应 ≥7）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(
            declared_tool_names(&v),
            want,
            "{}",
            c["input"].as_str().unwrap()
        );
    }
}

#[test]
fn enum_suffix_matches_ts() {
    let t = table();
    let cases = arr(&t, "enumSuffix");
    assert!(cases.len() >= 18, "用例被删了（应 ≥18）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            enum_suffix(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn prop_type_matches_ts() {
    let t = table();
    let cases = arr(&t, "propType");
    assert!(cases.len() >= 20, "用例被删了（应 ≥20）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            prop_type(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn prop_type_deep_matches_ts() {
    let t = table();
    let cases = arr(&t, "propTypeDeep");
    assert!(cases.len() >= 20, "用例被删了（应 ≥20）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            prop_type_deep(&v, 0),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn param_desc_matches_ts() {
    let t = table();
    let cases = arr(&t, "paramDesc");
    assert!(cases.len() >= 10, "用例被删了（应 ≥10）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            param_desc(&v, 40),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn compact_params_matches_ts() {
    let t = table();
    let cases = arr(&t, "compact");
    assert!(cases.len() >= 24, "用例被删了（应 ≥24）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let sem = c["withSemantics"].as_bool().unwrap();
        assert_eq!(
            compact_params(&v, sem),
            c["expect"].as_str().unwrap(),
            "sem={sem} input={}",
            c["input"]
        );
    }
}

#[test]
fn dump_fallback_matches_ts() {
    let t = table();
    let cases = arr(&t, "fallback");
    assert!(cases.len() >= 11, "用例被删了（应 ≥11）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            dump_params_fallback(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}
