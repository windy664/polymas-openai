//! 判据：Rust 的 `prompt/desc` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_desc_vectors.mjs` 直接 import `src/prompt/desc.ts`
//! 产出（只调 TS 实现，不读 `rs/` 任何代码）⇒ 期望与被测对象不同源。
//! 生表：`node tools/gen_prompt_desc_vectors.mjs --write`；校验：`--check`。
//!
//! 这一层最容易「看起来一样但差一个词边界/空白」⇒ 全部用全串 `assert_eq!`。

use polymas::prompt::desc::{
    DESC_MIN_CHARS, DescSeg, DescUnit, LEAD_CAP, classify, clean_example, compress_all, item_label,
    keep_trigger, segment, sentences, split_clauses, truncate_words,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_desc_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_desc_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn seg_of(v: &Value) -> DescSeg {
    let units = v["units"]
        .as_array()
        .unwrap()
        .iter()
        .map(|u| DescUnit {
            kind: u["kind"].as_str().unwrap().to_owned(),
            text: u["text"].as_str().unwrap().to_owned(),
            prio: u["prio"].as_i64().unwrap(),
        })
        .collect();
    DescSeg {
        lead: v["lead"].as_str().unwrap().to_owned(),
        units,
    }
}

#[test]
fn consts_match_ts() {
    let t = table();
    assert_eq!(LEAD_CAP, t["consts"]["LEAD_CAP"].as_i64().unwrap());
    assert_eq!(
        DESC_MIN_CHARS,
        t["consts"]["DESC_MIN_CHARS"].as_i64().unwrap()
    );
}

#[test]
fn clean_example_matches_ts() {
    let t = table();
    let cases = arr(&t, "clean");
    assert!(cases.len() >= 11, "用例被删了（应 ≥11）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(clean_example(s), c["expect"].as_str().unwrap(), "{s:?}");
    }
}

#[test]
fn truncate_words_matches_ts() {
    let t = table();
    let cases = arr(&t, "trunc");
    assert!(cases.len() >= 36, "用例被删了（应 ≥36）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let lim = c["limit"].as_i64().unwrap();
        assert_eq!(
            truncate_words(s, lim),
            c["expect"].as_str().unwrap(),
            "{s:?} {lim}"
        );
    }
}

#[test]
fn split_clauses_matches_ts() {
    let t = table();
    let cases = arr(&t, "clauses");
    assert!(cases.len() >= 5, "用例被删了（应 ≥5）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(split_clauses(s), want, "{s:?}");
    }
}

#[test]
fn classify_matches_ts() {
    let t = table();
    let cases = arr(&t, "classify");
    assert!(cases.len() >= 13, "用例被删了（应 ≥13）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(classify(s), c["expect"].as_i64().unwrap(), "{s:?}");
    }
}

#[test]
fn item_label_matches_ts() {
    let t = table();
    let cases = arr(&t, "labels");
    assert!(cases.len() >= 10, "用例被删了（应 ≥10）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let want = c["expect"].as_array().unwrap();
        let got = item_label(s);
        assert_eq!(got.0, want[0].as_str().unwrap(), "{s:?} label");
        assert_eq!(got.1, want[1].as_bool().unwrap(), "{s:?} is_name");
    }
}

#[test]
fn sentences_matches_ts() {
    let t = table();
    let cases = arr(&t, "sentences");
    assert!(cases.len() >= 4, "用例被删了（应 ≥4）");
    for c in cases {
        let parts: Vec<String> = c["input"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap().to_owned())
            .collect();
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(sentences(&parts), want, "{parts:?}");
    }
}

#[test]
fn segment_matches_ts() {
    let t = table();
    let cases = arr(&t, "segment");
    assert!(cases.len() >= 13, "用例被删了（应 ≥13）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(segment(s), seg_of(&c["expect"]), "{s:?}");
    }
}

#[test]
fn compress_all_matches_ts() {
    let t = table();
    let cases = arr(&t, "compress");
    assert!(cases.len() >= 9, "用例被删了（应 ≥9）");
    for c in cases {
        let input: Vec<String> = c["input"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap().to_owned())
            .collect();
        let budget = c["budget"].as_i64().unwrap();
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(compress_all(&input, budget), want, "budget={budget}");
    }
}

#[test]
fn keep_trigger_matches_ts() {
    let t = table();
    let cases = arr(&t, "keep");
    assert!(cases.len() >= 6, "用例被删了（应 ≥6）");
    for c in cases {
        let orig = c["orig"].as_str().unwrap();
        let compressed = c["compressed"].as_str().unwrap();
        let min = c["min"].as_i64().unwrap();
        assert_eq!(
            keep_trigger(orig, compressed, min),
            c["expect"].as_str().unwrap(),
            "min={min}"
        );
    }
}
