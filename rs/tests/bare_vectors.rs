//! 判据：Rust 的 bareargs / usable 必须与 **TS 实现**逐条一致。

use polymas::protocol::bareargs::recover_bare_calls;
use polymas::protocol::pyjson::py_loads;
use polymas::protocol::tags::{Call, Diag, ToolSpecs, tool_specs};
use polymas::protocol::usable::unusable_calls;
use serde_json::Value;
use std::collections::BTreeMap;

const TABLE: &str = "../tools/fixtures/bare_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_bare_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .unwrap_or(&Vec::new())
        .iter()
        .map(|x| x.as_str().unwrap_or("").to_owned())
        .collect()
}

fn specs_of(tools: &Value) -> ToolSpecs {
    let json = serde_json::to_string(tools).expect("tools 序列化");
    match py_loads(&json) {
        Ok(v) => tool_specs(&v),
        Err(_) => ToolSpecs::new(),
    }
}

fn spans_of(v: &Value) -> Vec<(usize, usize)> {
    v.as_array()
        .unwrap_or(&Vec::new())
        .iter()
        .map(|p| {
            let a = p.as_array().unwrap();
            (
                a[0].as_u64().unwrap() as usize,
                a[1].as_u64().unwrap() as usize,
            )
        })
        .collect()
}

fn calls_of(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap_or(&Vec::new())
        .iter()
        .map(|c| {
            let a = c.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

fn diag_json(d: &Diag) -> Value {
    let mut m = serde_json::Map::new();
    for (k, v) in d.0.iter() {
        m.insert(
            k.clone(),
            Value::Array(v.iter().map(|s| Value::from(s.clone())).collect()),
        );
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

fn check_bare(
    id: &str,
    text: &str,
    allowed: &[String],
    specs: &ToolSpecs,
    want: &Value,
    compare_diag: bool,
) {
    let mut diag = Diag::new();
    let got = recover_bare_calls(text, allowed, specs, &mut diag);
    let got_calls: Vec<(String, String)> = got
        .calls
        .iter()
        .map(|c| (c.name.clone(), c.args.clone()))
        .collect();
    assert_eq!(got_calls, calls_of(&want["calls"]), "{id}：calls 不一致");
    assert_eq!(got.keys, strings(&want["keys"]), "{id}：keys 不一致");
    assert_eq!(
        got.reason,
        want["reason"].as_str().unwrap(),
        "{id}：reason 不一致"
    );
    assert_eq!(
        got.matched,
        want["matched"].as_bool().unwrap(),
        "{id}：matched 不一致"
    );
    assert_eq!(got.spans, spans_of(&want["span_ref"]), "{id}：spans 不一致");
    if compare_diag {
        assert_eq!(diag_json(&diag), want["diag"], "{id}：diag 不一致");
    }
}

#[test]
fn bare_synthetic_matches_ts() {
    let t = table();
    let cases = t["bare"].as_array().unwrap();
    assert!(cases.len() >= 10, "用例被删了（{}）", cases.len());
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let text = c["text"].as_str().unwrap();
        let allowed = strings(&c["allowed"]);
        let specs = specs_of(&c["tools"]);
        // 表里 spans 与 expect 分开存 ⇒ 拼成 check_bare 要的形状
        let want = serde_json::json!({
            "calls": c["expect"]["calls"],
            "keys": c["expect"]["keys"],
            "reason": c["expect"]["reason"],
            "matched": c["expect"]["matched"],
            "span_ref": c["spans"],
            "diag": c["diag"],
        });
        check_bare(id, text, &allowed, &specs, &want, true);
    }
}

#[test]
fn usable_matches_ts() {
    let t = table();
    let cases = t["usable"].as_array().unwrap();
    assert!(cases.len() >= 8, "usable 用例被删了（{}）", cases.len());
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let calls: Vec<Call> = calls_of(&c["calls"])
            .into_iter()
            .map(|(n, a)| Call { name: n, args: a })
            .collect();
        let got = unusable_calls(&calls, &specs_of(&c["tools"]));
        let want = c["expect"].as_array().unwrap();
        assert_eq!(got.len(), want.len(), "{id}：条数不一致");
        for (g, w) in got.iter().zip(want.iter()) {
            assert_eq!(g.idx as u64, w["idx"].as_u64().unwrap(), "{id}：idx");
            assert_eq!(g.name, w["name"].as_str().unwrap(), "{id}：name");
            assert_eq!(g.missing, strings(&w["missing"]), "{id}：missing");
            assert_eq!(g.empty, strings(&w["empty"]), "{id}：empty");
        }
    }
}

#[test]
fn corpus_matches_ts() {
    let t = table();
    let corpus = &t["corpus"];
    let allowed = strings(&corpus["allowed"]);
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

    for it in items {
        let id = it["id"].as_str().unwrap();
        let text = texts
            .get(id)
            .unwrap_or_else(|| panic!("corpus 里没有 {id}"));
        let mut diag = Diag::new();
        let got = recover_bare_calls(text, &allowed, &ToolSpecs::new(), &mut diag);
        assert_eq!(
            got.calls
                .iter()
                .map(|c| (c.name.clone(), c.args.clone()))
                .collect::<Vec<_>>(),
            calls_of(&it["expect"]["calls"]),
            "corpus {id}：calls"
        );
        assert_eq!(
            got.reason,
            it["expect"]["reason"].as_str().unwrap(),
            "corpus {id}：reason"
        );
        assert_eq!(
            got.matched,
            it["expect"]["matched"].as_bool().unwrap(),
            "corpus {id}：matched"
        );
        assert_eq!(got.spans, spans_of(&it["spans"]), "corpus {id}：spans");
        assert_eq!(
            fnv1a(&diag_json(&diag).to_string()),
            it["diag_hash"].as_str().unwrap(),
            "corpus {id}：diag hash"
        );
    }
}

/// 23 条生产片段：原文与 tools 从 prod_proto_cases.json 读（表里只存期望）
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

    let mut with_calls = 0;
    for it in items {
        let id = it["id"].as_str().unwrap();
        let label = it["label"].as_str().unwrap();
        let (text, allowed, tools) = sources
            .get(label)
            .unwrap_or_else(|| panic!("缺 {label}"))
            .clone();
        let text = text.as_str();
        let want = serde_json::json!({
            "calls": it["expect"]["calls"],
            "keys": it["expect"]["keys"],
            "reason": it["expect"]["reason"],
            "matched": it["expect"]["matched"],
            "span_ref": it["spans"],
            "diag": it["diag"],
        });
        check_bare(id, text, &allowed, &specs_of(&tools), &want, true);
        if !it["expect"]["calls"].as_array().unwrap().is_empty() {
            with_calls += 1;
        }
    }
    println!("生产片段里有调用：{with_calls}/{}", items.len());
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    assert_eq!(
        t["meta"]["bare_count"].as_u64().unwrap() as usize,
        t["bare"].as_array().unwrap().len()
    );
    assert_eq!(
        t["meta"]["usable_count"].as_u64().unwrap() as usize,
        t["usable"].as_array().unwrap().len()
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
