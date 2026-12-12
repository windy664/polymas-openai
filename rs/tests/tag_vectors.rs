//! 判据：Rust 的 tags 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_tag_vectors.mjs` 产出（44 条合成 + corpus 199 条），
//! 表里的 spans 已换算成**码点**下标（Rust 侧口径）。

use polymas::protocol::pyjson::py_loads;
use polymas::protocol::tags::{
    Diag, TagParse, extract_tag_calls, strip_all_tag_blocks, strip_dangling_tags, strip_spans,
    tool_specs,
};
use serde_json::Value;
use std::collections::BTreeMap;

const TABLE: &str = "../tools/fixtures/tag_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_tag_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn specs_of(tools: &Value) -> polymas::protocol::tags::ToolSpecs {
    let json = serde_json::to_string(tools).expect("tools 序列化");
    let val = py_loads(&json).expect("tools 应是合法 JSON");
    tool_specs(&val)
}

fn strings(v: &Value) -> Vec<String> {
    v.as_array()
        .map(|a| {
            a.iter()
                .map(|x| x.as_str().unwrap_or("").to_owned())
                .collect()
        })
        .unwrap_or_default()
}

fn spans_of(v: &Value) -> Vec<(usize, usize)> {
    v.as_array()
        .unwrap()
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

/// (calls, blocked, truncated) —— 三处复用，给个名字免得 clippy 说「类型太复杂」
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

fn got_of(p: &TagParse) -> Summary {
    (
        p.calls
            .iter()
            .map(|c| (c.name.clone(), c.args.clone()))
            .collect(),
        p.blocked
            .iter()
            .map(|b| (b.name.clone(), b.reason.clone()))
            .collect(),
        p.truncated,
    )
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

/// FNV-1a 64（与生成器逐字节一致）：正文太长时不进表，只比 hash + 长度
fn fnv1a(s: &str) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in s.as_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{h:016x}")
}

#[test]
fn synthetic_cases_match_ts() {
    let t = table();
    let cases = t["cases"].as_array().unwrap();
    assert!(
        cases.len() >= 40,
        "合成用例被删了（应 ≥40，实得 {}）",
        cases.len()
    );

    for c in cases {
        let id = c["id"].as_str().unwrap();
        let text = c["text"].as_str().unwrap();
        let allowed = strings(&c["allowed"]);
        let specs = specs_of(&c["tools"]);
        let mut diag = Diag::new();
        let got = extract_tag_calls(text, &allowed, &specs, &mut diag);

        let want = expect_of(&c["expect"]);
        assert_eq!(
            got_of(&got),
            want,
            "case {id}：calls/blocked/truncated 不一致"
        );
        assert_eq!(got.spans, spans_of(&c["spans"]), "case {id}：spans 不一致");
        assert_eq!(diag_json(&diag), c["diag"], "case {id}：diag 不一致");

        assert_eq!(
            strip_all_tag_blocks(text),
            c["strip_all"].as_str().unwrap(),
            "case {id}：strip_all 不一致"
        );
        assert_eq!(
            strip_dangling_tags(text, false),
            c["strip_dangling"].as_str().unwrap(),
            "case {id}：strip_dangling 不一致"
        );
        assert_eq!(
            strip_dangling_tags(text, true),
            c["strip_dangling_aggressive"].as_str().unwrap(),
            "case {id}：strip_dangling(aggressive) 不一致"
        );

        // spans → 正文：剥完的正文必须与 TS 的 strip_spans 一致（表里没存，这里只验不出 panic）
        let _ = strip_spans(text, &got.spans);
    }
}

#[test]
fn strips_match_ts() {
    let t = table();
    let cases = t["strips"].as_array().unwrap();
    assert!(cases.len() >= 4, "strip 用例被删了");
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let text = c["text"].as_str().unwrap();
        assert_eq!(
            strip_all_tag_blocks(text),
            c["strip_all"].as_str().unwrap(),
            "{id} strip_all"
        );
        assert_eq!(
            strip_dangling_tags(text, false),
            c["strip_dangling"].as_str().unwrap(),
            "{id} strip_dangling"
        );
        assert_eq!(
            strip_dangling_tags(text, true),
            c["strip_dangling_aggressive"].as_str().unwrap(),
            "{id} strip_dangling(aggressive)"
        );
    }
}

/// corpus 199 条真实生产正文：**不许误派**（calls 必须与 TS 一致，当前全为空），
/// 且清理后的正文逐字节一致（长度 + FNV hash）。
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

    let mut nonempty_calls = 0;
    for it in items {
        let id = it["id"].as_str().unwrap();
        let text = texts
            .get(id)
            .unwrap_or_else(|| panic!("corpus 里没有 {id}"));
        let mut diag = Diag::new();
        let got = extract_tag_calls(text, &allowed, &Default::default(), &mut diag);
        assert_eq!(
            got_of(&got),
            expect_of(&it["expect"]),
            "corpus {id}：calls/blocked/truncated 不一致"
        );
        assert_eq!(
            got.spans,
            spans_of(&it["spans"]),
            "corpus {id}：spans 不一致"
        );
        if !got.calls.is_empty() {
            nonempty_calls += 1;
        }

        let sa = strip_all_tag_blocks(text);
        assert_eq!(
            sa.chars().count(),
            it["strip_all_len"].as_u64().unwrap() as usize,
            "corpus {id}：strip_all 长度"
        );
        assert_eq!(
            fnv1a(&sa),
            it["strip_all_hash"].as_str().unwrap(),
            "corpus {id}：strip_all hash"
        );
        let sd = strip_dangling_tags(text, false);
        assert_eq!(
            sd.chars().count(),
            it["strip_dangling_len"].as_u64().unwrap() as usize,
            "corpus {id}：strip_dangling 长度"
        );
        assert_eq!(
            fnv1a(&sd),
            it["strip_dangling_hash"].as_str().unwrap(),
            "corpus {id}：strip_dangling hash"
        );
    }
    println!("corpus 里有调用的条目：{nonempty_calls}/{}", items.len());
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    assert_eq!(
        t["meta"]["count"].as_u64().unwrap() as usize,
        t["cases"].as_array().unwrap().len() + t["strips"].as_array().unwrap().len(),
        "meta.count 与用例数不一致（表被手改过？）"
    );
    assert_eq!(
        t["meta"]["corpus_count"].as_u64().unwrap() as usize,
        t["corpus"]["items"].as_array().unwrap().len()
    );
}
