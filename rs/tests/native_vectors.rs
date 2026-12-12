//! 判据：Rust 的 native 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_native_vectors.mjs` 产出：26 条合成 + 199 条 corpus + 23 条生产片段。
//! spans 已换算成**码点**下标（Rust 口径）。

use polymas::protocol::native::{extract_native_calls, strip_native_envelopes};
use polymas::protocol::pyjson::py_loads;
use polymas::protocol::tags::{Diag, tool_specs};
use serde_json::Value;
use std::collections::BTreeMap;

const TABLE: &str = "../tools/fixtures/native_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_native_vectors.mjs --write）")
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

fn specs_of(tools: &Value) -> polymas::protocol::tags::ToolSpecs {
    let json = serde_json::to_string(tools).expect("tools 序列化");
    let val = py_loads(&json).expect("tools 应是合法 JSON");
    tool_specs(&val)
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

type Summary = (Vec<(String, String)>, Vec<(String, String)>, bool);

fn expect_of(expect: &Value) -> Summary {
    let calls = expect["calls"]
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
    let blocked = expect["blocked"]
        .as_array()
        .unwrap()
        .iter()
        .map(|b| {
            (
                b["name"].as_str().unwrap().to_owned(),
                b["reason"].as_str().unwrap().to_owned(),
            )
        })
        .collect();
    (calls, blocked, expect["truncated"].as_bool().unwrap())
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

/// §compare_diag§：corpus 那张表只存了 parse 结果（没存 diag）⇒ 那里不比对
fn check_one(
    id: &str,
    text: &str,
    allowed: &[String],
    specs: &polymas::protocol::tags::ToolSpecs,
    c: &Value,
    compare_diag: bool,
) {
    let mut diag = Diag::new();
    let got = extract_native_calls(text, allowed, specs, &mut diag);
    let calls: Vec<(String, String)> = got
        .calls
        .iter()
        .map(|x| (x.name.clone(), x.args.clone()))
        .collect();
    let blocked: Vec<(String, String)> = got
        .blocked
        .iter()
        .map(|b| (b.name.clone(), b.reason.clone()))
        .collect();
    let want = expect_of(&c["expect"]);
    assert_eq!(
        (calls, blocked, got.truncated),
        want,
        "{id}：calls/blocked/truncated 不一致"
    );
    assert_eq!(got.spans, spans_of(&c["spans"]), "{id}：spans 不一致");
    assert_eq!(
        got.families,
        strings(&c["families"]),
        "{id}：families 不一致"
    );
    if compare_diag {
        assert_eq!(diag_json(&diag), c["diag"], "{id}：diag 不一致");
    }
}

#[test]
fn synthetic_cases_match_ts() {
    let t = table();
    let cases = t["cases"].as_array().unwrap();
    assert!(cases.len() >= 20, "合成用例被删了（{}）", cases.len());
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let text = c["text"].as_str().unwrap();
        let allowed = strings(&c["allowed"]);
        let specs = specs_of(&c["specs"]);
        check_one(id, text, &allowed, &specs, c, true);

        let (out, n) = strip_native_envelopes(text);
        assert_eq!(
            out,
            c["strip"]["out"].as_str().unwrap(),
            "{id}：strip 输出不一致"
        );
        assert_eq!(
            n as u64,
            c["strip"]["n"].as_u64().unwrap(),
            "{id}：strip 计数不一致"
        );
    }
}

#[test]
fn strips_match_ts() {
    let t = table();
    for c in t["strips"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let text = c["text"].as_str().unwrap();
        let (out, n) = strip_native_envelopes(text);
        assert_eq!(out, c["out"].as_str().unwrap(), "{id}：strip 输出不一致");
        assert_eq!(n as u64, c["n"].as_u64().unwrap(), "{id}：strip 计数不一致");
    }
}

/// corpus 199 条真实正文：不许误派 + 清理后逐字节一致（长度 + FNV）
#[test]
fn corpus_matches_ts() {
    let t = table();
    let corpus = &t["corpus"];
    let allowed = strings(&corpus["allowed"]);
    let items = corpus["items"].as_array().unwrap();
    assert!(items.len() >= 150, "语料条数太少（{}）", items.len());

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
        let specs = polymas::protocol::tags::ToolSpecs::new();
        check_one(id, text, &allowed, &specs, it, false);

        let (out, n) = strip_native_envelopes(text);
        assert_eq!(
            n as u64,
            it["strip_n"].as_u64().unwrap(),
            "corpus {id}：strip 计数"
        );
        assert_eq!(
            out.chars().count(),
            it["strip_len"].as_u64().unwrap() as usize,
            "corpus {id}：strip 长度"
        );
        assert_eq!(
            fnv1a(&out),
            it["strip_hash"].as_str().unwrap(),
            "corpus {id}：strip hash"
        );
    }
}

/// 23 条**真实生产片段**：形状是上游原文，最接近「切流后会不会出事」的证据。
/// 原文与 tools 从 §tools/fixtures/prod_proto_cases.json§ 读（表里只存期望）。
#[test]
fn production_fragments_match_ts() {
    let t = table();
    let items = t["prod"]["items"].as_array().unwrap();
    assert!(items.len() >= 20, "生产片段太少（{}）", items.len());

    let prod: Value = serde_json::from_str(
        &std::fs::read_to_string("../tools/fixtures/prod_proto_cases.json")
            .expect("读不到 prod_proto_cases.json"),
    )
    .expect("prod_proto_cases.json 不是合法 JSON");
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
    let mut with_blocked = 0;
    let mut with_truncated = 0;
    for it in items {
        let id = it["id"].as_str().unwrap();
        let label = it["label"].as_str().unwrap();
        let (text, allowed, tools) = sources
            .get(label)
            .unwrap_or_else(|| panic!("prod_proto_cases.json 里没有 {label}"))
            .clone();
        let text = text.as_str();
        let mut diag = Diag::new();
        let got = extract_native_calls(text, &allowed, &specs_of(&tools), &mut diag);
        let calls: Vec<(String, String)> = got
            .calls
            .iter()
            .map(|x| (x.name.clone(), x.args.clone()))
            .collect();
        let blocked: Vec<(String, String)> = got
            .blocked
            .iter()
            .map(|b| (b.name.clone(), b.reason.clone()))
            .collect();
        assert_eq!(
            (calls, blocked, got.truncated),
            expect_of(&it["expect"]),
            "{id}：calls/blocked/truncated 不一致"
        );
        assert_eq!(got.spans, spans_of(&it["spans"]), "{id}：spans 不一致");
        assert_eq!(
            got.families,
            strings(&it["families"]),
            "{id}：families 不一致"
        );
        assert_eq!(diag_json(&diag), it["diag"], "{id}：diag 不一致");
        if !got.blocked.is_empty() {
            with_blocked += 1;
        }
        if got.truncated {
            with_truncated += 1;
        }

        let (out, n) = strip_native_envelopes(text);
        assert_eq!(
            n as u64,
            it["strip_n"].as_u64().unwrap(),
            "{id}：strip 计数"
        );
        assert_eq!(
            out.chars().count(),
            it["strip_len"].as_u64().unwrap() as usize,
            "{id}：strip 长度"
        );
        assert_eq!(
            fnv1a(&out),
            it["strip_hash"].as_str().unwrap(),
            "{id}：strip hash"
        );
    }
    println!(
        "生产片段：被拒派 {with_blocked} / 截断 {with_truncated} / 共 {}",
        items.len()
    );
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    assert_eq!(
        t["meta"]["count"].as_u64().unwrap() as usize,
        t["cases"].as_array().unwrap().len() + t["strips"].as_array().unwrap().len()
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
