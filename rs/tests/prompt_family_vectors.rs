//! 判据：Rust 的 `prompt/family` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_family_vectors.mjs` 直接 import `src/prompt/family.ts`
//! 产出（只调 TS 实现，不读 `rs/` 任何代码）⇒ 期望与被测对象不同源。
//! 生表：`node tools/gen_prompt_family_vectors.mjs --write`；校验：`--check`。
//!
//! 骨架字符串会**逐字发给上游** ⇒ 判据是 `assert_eq!` 全串比对，不是「包含关键字」。

use polymas::prompt::family::{
    ProtoFamily, family_of, family_skeleton, has_native_history, hist_call_format,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_family_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_family_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

/// 期望表里的家族字面量 → 枚举（表里出现未知值就是表/实现漂移）。
fn family(name: &str) -> ProtoFamily {
    match name {
        "" => ProtoFamily::Empty,
        "deepseek" => ProtoFamily::Deepseek,
        "kimi" => ProtoFamily::Kimi,
        "glm" => ProtoFamily::Glm,
        "qwen" => ProtoFamily::Qwen,
        other => panic!("期望表里出现未知家族 {other:?}"),
    }
}

#[test]
fn family_of_matches_ts() {
    let t = table();
    let cases = arr(&t, "familyOf");
    assert!(cases.len() >= 16, "用例被删了（应 ≥16）");
    for c in cases {
        let model = c["model"].as_str().unwrap();
        assert_eq!(
            family_of(model).as_str(),
            c["expect"].as_str().unwrap(),
            "{model:?}"
        );
    }
}

#[test]
fn hist_call_format_matches_ts() {
    let t = table();
    let cases = arr(&t, "hist");
    assert!(cases.len() >= 5, "用例被删了（应 ≥5）");
    for c in cases {
        let f = family(c["family"].as_str().unwrap());
        assert_eq!(
            hist_call_format(f).as_str(),
            c["expect"].as_str().unwrap(),
            "{}",
            f.as_str()
        );
    }
}

#[test]
fn has_native_history_matches_ts() {
    let t = table();
    let cases = arr(&t, "native");
    assert!(cases.len() >= 5, "用例被删了（应 ≥5）");
    for c in cases {
        let f = family(c["family"].as_str().unwrap());
        assert_eq!(
            has_native_history(f),
            c["expect"].as_bool().unwrap(),
            "{}",
            f.as_str()
        );
    }
}

#[test]
fn family_skeleton_matches_ts() {
    let t = table();
    let cases = arr(&t, "skeletons");
    assert!(cases.len() >= 20, "用例被删了（应 ≥20）");
    for c in cases {
        let f = family(c["family"].as_str().unwrap());
        let teach = c["xtmlTeach"].as_bool().unwrap();
        let ex = c["exName"].as_str().unwrap();
        let where_word = c["where"].as_str().unwrap();
        assert_eq!(
            family_skeleton(f, ex, where_word, teach),
            c["expect"].as_str().map(str::to_owned),
            "family={} teach={teach} ex={ex} where={where_word}",
            f.as_str()
        );
    }
}
