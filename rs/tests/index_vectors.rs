//! 判据：Rust 的协议总入口必须与 **TS 实现**逐条一致（含 corpus 全量 × 两个 repair 臂）。

use polymas::protocol::index::{
    JsonDiag, ParseOutcome, parse_agent_reply_safe, strip_provider_decoration, trace_tag_of,
};
use polymas::protocol::pyjson::{PyVal, py_loads};
use polymas::protocol::tags::{ToolSpecs, tool_specs};
use serde_json::Value;
use std::collections::BTreeMap;

const TABLE: &str = "../tools/fixtures/index_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_index_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn specs_of(tools: &Value) -> ToolSpecs {
    let json = serde_json::to_string(tools).expect("tools 序列化");
    match py_loads(&json) {
        Ok(v) => tool_specs(&v),
        Err(_) => ToolSpecs::new(),
    }
}

fn pyval_json(v: &PyVal) -> Value {
    match v {
        PyVal::None => Value::Null,
        PyVal::Bool(b) => Value::Bool(*b),
        PyVal::Str(s) => Value::String(s.clone()),
        PyVal::Num(n) => {
            if n.is_float {
                Value::from(n.raw.parse::<f64>().unwrap_or(f64::NAN))
            } else {
                Value::from(n.raw.parse::<i64>().unwrap_or(0))
            }
        }
        PyVal::List(items) => Value::Array(items.iter().map(pyval_json).collect()),
        PyVal::Dict(d) => {
            let mut m = serde_json::Map::new();
            for (k, val) in d.iter() {
                m.insert(k.clone(), pyval_json(val));
            }
            Value::Object(m)
        }
    }
}

fn diag_json(d: &JsonDiag) -> Value {
    let mut m = serde_json::Map::new();
    for (k, v) in d.0.iter() {
        m.insert(k.clone(), pyval_json(v));
    }
    Value::Object(m)
}

fn fnv1a(s: &str) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in s.as_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{h:016x}")
}

/// 期望里的「正文摘要」：短正文存原文，长正文存 len + hash
fn check_text_summary(got: &str, want: &Value, id: &str) {
    if let Some(full) = want.get("full").and_then(|v| v.as_str()) {
        assert_eq!(got, full, "{id}：正文不一致");
    } else {
        let len = want["len"].as_u64().unwrap() as usize;
        let hash = want["hash"].as_str().unwrap();
        assert_eq!(got.chars().count(), len, "{id}：正文长度不一致");
        assert_eq!(fnv1a(got), hash, "{id}：正文 hash 不一致");
    }
}

fn check_case(
    id: &str,
    text: &str,
    allowed: &[String],
    tools: &ToolSpecs,
    repair: bool,
    want: &Value,
) {
    let mut diag = JsonDiag::new();
    let out = parse_agent_reply_safe(text, allowed, &mut diag, Some(tools), repair);
    assert_eq!(
        out.kind(),
        want["kind"].as_str().unwrap(),
        "{id}：kind 不一致"
    );
    match &out {
        ParseOutcome::Calls(calls) => {
            let got: Vec<(String, String)> = calls
                .iter()
                .map(|c| (c.name.clone(), c.args.clone()))
                .collect();
            let expected: Vec<(String, String)> = want["calls"]
                .as_array()
                .unwrap()
                .iter()
                .map(|c| {
                    let a = c.as_array().unwrap();
                    (
                        a[0].as_str().unwrap().to_owned(),
                        a[1].as_str().unwrap().to_owned(),
                    )
                })
                .collect();
            assert_eq!(got, expected, "{id}：calls 不一致");
        }
        ParseOutcome::Text(t) => check_text_summary(t, &want["text"], id),
    }
    assert_eq!(diag_json(&diag), want["diag"], "{id}：diag 不一致");
    assert_eq!(
        trace_tag_of(text),
        want["trace"].as_str().unwrap(),
        "{id}：trace 不一致"
    );
    check_text_summary(
        &strip_provider_decoration(text),
        &want["decorated"],
        &format!("{id}(decorated)"),
    );
}

#[test]
fn synthetic_cases_match_ts() {
    let t = table();
    let cases = t["cases"].as_array().unwrap();
    assert!(cases.len() >= 12, "合成用例被删了（{}）", cases.len());
    for c in cases {
        let id = c["id"].as_str().unwrap();
        check_case(
            id,
            c["text"].as_str().unwrap(),
            &c["allowed"]
                .as_array()
                .unwrap()
                .iter()
                .map(|x| x.as_str().unwrap().to_owned())
                .collect::<Vec<_>>(),
            &specs_of(&c["tools"]),
            c["repair"].as_bool().unwrap(),
            &c["expect"],
        );
    }
}

#[test]
fn corpus_matches_ts() {
    let t = table();
    let corpus = &t["corpus"];
    let allowed: Vec<String> = corpus["allowed"]
        .as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_str().unwrap().to_owned())
        .collect();
    let items = corpus["items"].as_array().unwrap();
    assert!(items.len() >= 150);

    let idx: Value = serde_json::from_str(
        &std::fs::read_to_string("../corpus/index.json").expect("读不到 corpus/index.json"),
    )
    .expect("index.json 不是合法 JSON");
    let mut texts: BTreeMap<String, String> = BTreeMap::new();
    for it in idx["items"].as_array().unwrap() {
        let id = it["id"].as_str().unwrap().to_owned();
        let text = match it.get("text").and_then(|v| v.as_str()) {
            Some(s) => s.to_owned(),
            None => {
                let f = it["file"].as_str().unwrap();
                std::fs::read_to_string(format!("../corpus/{f}"))
                    .unwrap_or_else(|e| panic!("读不到 corpus/{f}：{e}"))
            }
        };
        texts.insert(id, text);
    }

    let specs = ToolSpecs::new();
    let mut calls_no_repair = 0;
    for it in items {
        let id = it["id"].as_str().unwrap();
        let text = texts
            .get(id)
            .unwrap_or_else(|| panic!("corpus 里没有 {id}"));
        let mut diag = JsonDiag::new();
        let out = parse_agent_reply_safe(text, &allowed, &mut diag, Some(&specs), false);
        if matches!(out, ParseOutcome::Calls(_)) {
            calls_no_repair += 1;
        }
        // 两个臂分别验
        for (arm, want) in [
            ("no_repair", &it["no_repair"]),
            ("with_repair", &it["with_repair"]),
        ] {
            let repair = arm == "with_repair";
            check_case(&format!("{id}/{arm}"), text, &allowed, &specs, repair, want);
        }
    }
    println!(
        "corpus repair=false 判成 calls 的条目：{calls_no_repair}/{}",
        items.len()
    );
}

#[test]
fn production_fragments_match_ts() {
    let t = table();
    let items = t["prod"]["items"].as_array().unwrap();
    assert!(items.len() >= 20);

    let prod: Value = serde_json::from_str(
        &std::fs::read_to_string("../tools/fixtures/prod_proto_cases.json")
            .expect("读不到 prod fixture"),
    )
    .expect("prod fixture 不是合法 JSON");
    let mut sources: BTreeMap<String, (String, Vec<String>, Value)> = BTreeMap::new();
    for c in prod["cases"].as_array().unwrap() {
        let label = c["label"].as_str().unwrap().to_owned();
        let text = c["fragment"].as_str().unwrap_or("").to_owned();
        let allowed: Vec<String> = c["allowed"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|x| x.as_str().unwrap_or("").to_owned())
                    .collect()
            })
            .unwrap_or_default();
        let set = c["tool_set"].as_str().unwrap_or("");
        let tools = prod["tool_sets"].get(set).cloned().unwrap_or(Value::Null);
        sources.insert(label, (text, allowed, tools));
    }

    let mut calls = 0;
    for it in items {
        let id = it["id"].as_str().unwrap();
        let label = it["label"].as_str().unwrap();
        let (text, allowed, tools) = sources
            .get(label)
            .unwrap_or_else(|| panic!("缺 {label}"))
            .clone();
        let specs = specs_of(&tools);
        for (arm, want) in [
            ("no_repair", &it["no_repair"]),
            ("with_repair", &it["with_repair"]),
        ] {
            let repair = arm == "with_repair";
            check_case(
                &format!("{id}/{arm}"),
                &text,
                &allowed,
                &specs,
                repair,
                want,
            );
        }
        if it["no_repair"]["kind"].as_str() == Some("calls") {
            calls += 1;
        }
    }
    println!(
        "生产片段（repair=false）判成 calls 的：{calls}/{}",
        items.len()
    );
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    assert_eq!(
        t["meta"]["case_count"].as_u64().unwrap() as usize,
        t["cases"].as_array().unwrap().len()
    );
    assert_eq!(
        t["meta"]["corpus_count"].as_u64().unwrap() as usize,
        t["corpus"]["items"].as_array().unwrap().len()
    );
    assert_eq!(
        t["meta"]["prod_count"].as_u64().unwrap() as usize,
        t["prod"]["items"].as_array().unwrap().len()
    );
}
