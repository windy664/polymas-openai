//! 判据：Rust 的 `prompt/kimixtml`（第一刀：模板常量 + 基础装配）必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_prompt_kimixtml_vectors.mjs` 直接 import
//! `src/prompt/kimixtml.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_prompt_kimixtml_vectors.mjs --write`；校验：`--check`。
//!
//! ⚠️ 值输入存 **JSON 文本**，Rust 侧用 `py_loads` 还原（IndexMap 保序），
//! 因为 `jsonCompact` 的输出键序是契约。

use polymas::prompt::kimixtml::{
    XTML_CLOSE, XTML_EOM, XTML_OPEN, XTML_SEP, close_tag, deep_sort_value, escape_attr_value,
    json_compact, kimi_system_note, message_block, open_tag, render_tool_declare, xtml_type,
    xtml_value,
};
use polymas::protocol::pyjson::{PyVal, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_kimixtml_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_kimixtml_vectors.mjs --write）")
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

fn attrs_of(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            let a = p.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

#[test]
fn consts_match_ts() {
    let t = table();
    assert_eq!(XTML_OPEN, t["consts"]["XTML_OPEN"].as_str().unwrap());
    assert_eq!(XTML_CLOSE, t["consts"]["XTML_CLOSE"].as_str().unwrap());
    assert_eq!(XTML_SEP, t["consts"]["XTML_SEP"].as_str().unwrap());
    assert_eq!(XTML_EOM, t["consts"]["XTML_EOM"].as_str().unwrap());
}

#[test]
fn json_compact_matches_ts() {
    let t = table();
    let cases = arr(&t, "jsonCompact");
    assert!(cases.len() >= 17, "用例被删了（应 ≥17）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            json_compact(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn deep_sort_matches_ts() {
    let t = table();
    let cases = arr(&t, "deepSort");
    assert!(cases.len() >= 17, "用例被删了（应 ≥17）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            json_compact(&deep_sort_value(&v)),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn tool_declare_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolDeclare");
    assert!(cases.len() >= 6, "用例被删了（应 ≥6）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            render_tool_declare(&v),
            c["expect"].as_str().map(str::to_owned),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn escape_matches_ts() {
    let t = table();
    let cases = arr(&t, "escape");
    assert!(cases.len() >= 7, "用例被删了（应 ≥7）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(escape_attr_value(s), c["expect"].as_str().unwrap(), "{s:?}");
    }
}

#[test]
fn tags_match_ts() {
    let t = table();
    let opens = arr(&t, "openTags");
    assert!(opens.len() >= 4, "openTags 用例被删了（应 ≥4）");
    for c in opens {
        let attrs = attrs_of(&c["attrs"]);
        let refs: Vec<(&str, &str)> = attrs
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        assert_eq!(
            open_tag(c["tag"].as_str().unwrap(), &refs),
            c["expect"].as_str().unwrap()
        );
    }
    let closes = arr(&t, "closeTags");
    assert!(closes.len() >= 4, "closeTags 用例被删了（应 ≥4）");
    for c in closes {
        assert_eq!(
            close_tag(c["tag"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
}

#[test]
fn blocks_and_notes_match_ts() {
    let t = table();
    let blocks = arr(&t, "blocks");
    assert!(blocks.len() >= 4, "blocks 用例被删了（应 ≥4）");
    for c in blocks {
        let attrs = attrs_of(&c["attrs"]);
        let refs: Vec<(&str, &str)> = attrs
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        assert_eq!(
            message_block(&refs, c["body"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
    let notes = arr(&t, "notes");
    assert!(notes.len() >= 3, "notes 用例被删了（应 ≥3）");
    for c in notes {
        assert_eq!(
            kimi_system_note(c["input"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
}

#[test]
fn xtml_value_and_type_match_ts() {
    let t = table();
    let types = arr(&t, "xtmlType");
    assert!(types.len() >= 17, "xtmlType 用例被删了（应 ≥17）");
    for c in types {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            xtml_type(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
    let values = arr(&t, "xtmlValue");
    assert!(values.len() >= 17, "xtmlValue 用例被删了（应 ≥17）");
    for c in values {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            xtml_value(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}
