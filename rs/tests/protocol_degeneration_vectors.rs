//! 判据：Rust 的 `protocol/degeneration` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_protocol_degeneration_vectors.mjs` 直接 import
//! `src/protocol/degeneration.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_protocol_degeneration_vectors.mjs --write`；校验：`--check`。

use polymas::protocol::degeneration::{
    LOOP_TRIP_CLOSERS, NativeLoopGuard, STRAY_CLOSER_MIN_RUN, collapse_stray_closers,
    count_stray_closers,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/protocol_degeneration_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_protocol_degeneration_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

#[test]
fn consts_match_ts() {
    let t = table();
    assert_eq!(
        STRAY_CLOSER_MIN_RUN as i64,
        t["consts"]["STRAY_CLOSER_MIN_RUN"].as_i64().unwrap()
    );
    assert_eq!(
        LOOP_TRIP_CLOSERS as i64,
        t["consts"]["LOOP_TRIP_CLOSERS"].as_i64().unwrap()
    );
}

#[test]
fn count_matches_ts() {
    let t = table();
    let cases = arr(&t, "counts");
    assert!(cases.len() >= 15, "用例被删了（应 ≥15）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(
            count_stray_closers(s) as i64,
            c["expect"].as_i64().unwrap(),
            "{s:?}"
        );
    }
}

#[test]
fn collapse_matches_ts() {
    let t = table();
    let cases = arr(&t, "collapse");
    assert!(cases.len() >= 21, "用例被删了（应 ≥21）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let (out, n) = collapse_stray_closers(s);
        assert_eq!(
            out,
            c["expect"]["out"].as_str().unwrap(),
            "{}（out）",
            c["label"]
        );
        assert_eq!(
            n as i64,
            c["expect"]["n"].as_i64().unwrap(),
            "{}（n）",
            c["label"]
        );
    }
}

#[test]
fn loop_guard_matches_ts() {
    let t = table();
    let cases = arr(&t, "guards");
    assert!(cases.len() >= 6, "用例被删了（应 ≥6）");
    for c in cases {
        let limit = c["limit"].as_u64().unwrap() as usize;
        let mut guard = NativeLoopGuard::new(limit);
        for (chunk, step) in c["chunks"]
            .as_array()
            .unwrap()
            .iter()
            .zip(c["steps"].as_array().unwrap())
        {
            let tripped = guard.scan(chunk.as_str().unwrap());
            assert_eq!(
                tripped,
                step["tripped"].as_bool().unwrap(),
                "tripped（limit={limit}）"
            );
            assert_eq!(
                guard.seen as i64,
                step["seen"].as_i64().unwrap(),
                "seen（limit={limit}）"
            );
        }
    }
}
