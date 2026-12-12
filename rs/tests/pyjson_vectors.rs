//! 判据：Rust 的 pyjson 必须与 **CPython 本身**逐条一致。
//!
//! 期望表由 `tools/gen_pyjson_vectors.py` 生成（不读 rs/ 任何代码，
//! 只调 CPython 的 json / str）⇒ 期望与被测对象不同源（纪律①）。

use polymas::protocol::pyjson::{
    py_dumps, py_len, py_loads, py_lower, py_lstrip, py_rstrip, py_sorted, py_strip,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/pyjson_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 python3 tools/gen_pyjson_vectors.py）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

/// loads 的**拒绝面**与**接受面**都要验：只验接受面等于没验「救非法 JSON」。
#[test]
fn loads_and_dumps_match_cpython() {
    let t = table();
    let cases = arr(&t, "loads");
    assert!(
        cases.len() >= 50,
        "用例被删了（应 ≥50，实得 {}）",
        cases.len()
    );

    let (mut ok_n, mut bad_n) = (0, 0);
    for c in cases {
        let input = c["input"].as_str().unwrap();
        if c["ok"].as_bool().unwrap() {
            ok_n += 1;
            let v = py_loads(input).unwrap_or_else(|e| panic!("{input:?} 应能解析，却报 {e}"));
            let got = py_dumps(&v).expect("dumps 不该失败");
            assert_eq!(
                got,
                c["dumps"].as_str().unwrap(),
                "{input:?} 的 dumps 不一致"
            );
        } else {
            bad_n += 1;
            let py_err = c["py_error"].as_str().unwrap_or("?");
            assert!(
                py_loads(input).is_err(),
                "{input:?} 应被拒绝（CPython 抛 {py_err}）"
            );
        }
    }
    assert!(
        ok_n >= 25 && bad_n >= 15,
        "两侧都要有：ok={ok_n} bad={bad_n}"
    );
}

/// dumps 是幂等的：dumps(loads(dumps(v))) == dumps(v)（数字/转义不会被二次改写）。
#[test]
fn dumps_is_idempotent() {
    let t = table();
    for c in arr(&t, "loads") {
        if !c["ok"].as_bool().unwrap() {
            continue;
        }
        let once = py_dumps(&py_loads(c["input"].as_str().unwrap()).unwrap()).unwrap();
        let twice = py_dumps(&py_loads(&once).unwrap()).unwrap();
        assert_eq!(once, twice, "{:?} 第二轮被改写了", c["input"]);
    }
}

#[test]
fn strips_and_len_match_cpython() {
    let t = table();
    let cases = arr(&t, "strips");
    assert!(cases.len() >= 5, "strip 用例太少");
    for c in cases {
        let input = c["input"].as_str().unwrap();
        assert_eq!(
            py_strip(input),
            c["strip"].as_str().unwrap(),
            "{input:?} strip"
        );
        assert_eq!(
            py_lstrip(input),
            c["lstrip"].as_str().unwrap(),
            "{input:?} lstrip"
        );
        assert_eq!(
            py_rstrip(input),
            c["rstrip"].as_str().unwrap(),
            "{input:?} rstrip"
        );
        assert_eq!(
            py_len(input),
            c["len"].as_u64().unwrap() as usize,
            "{input:?} len"
        );
    }
}

#[test]
fn lower_matches_cpython() {
    let t = table();
    for c in arr(&t, "lowers") {
        let input = c["input"].as_str().unwrap();
        assert_eq!(
            py_lower(input),
            c["lower"].as_str().unwrap(),
            "{input:?} lower"
        );
    }
}

#[test]
fn sorted_matches_cpython() {
    let t = table();
    let s = &t["sorted"];
    let inputs: Vec<String> = s["inputs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_owned())
        .collect();
    let want: Vec<String> = s["sorted"]
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_owned())
        .collect();
    assert_eq!(py_sorted(&inputs), want);
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    let total = arr(&t, "loads").len() + arr(&t, "strips").len() + arr(&t, "lowers").len() + 1;
    assert_eq!(
        t["meta"]["count"].as_u64().unwrap() as usize,
        total,
        "meta.count 与用例数不一致（表被手改过？）"
    );
}

/// ⚠️ **文档化的唯一差异**：Python 允许孤立代理，Rust 的 String 装不下 ⇒ U+FFFD。
#[test]
fn lone_surrogate_becomes_replacement_char() {
    let v = py_loads("\"\\ud800\"").expect("孤立代理不许当语法错误");
    assert_eq!(v.as_str().unwrap(), "\u{fffd}");

    let pair = py_loads("\"\\ud83d\\ude00\"").expect("合法代理对");
    assert_eq!(pair.as_str().unwrap(), "😀");
}

/// 嵌套上限与 Python 一致：1000 层能过，1001 层报 TooDeep（Python 是 RecursionError）。
#[test]
fn depth_limit() {
    let deep = format!("{}{}", "[".repeat(1000), "]".repeat(1000));
    assert!(py_loads(&deep).is_ok(), "1000 层应能解析");
    let deeper = format!("{}{}", "[".repeat(1001), "]".repeat(1001));
    assert!(
        py_loads(&deeper).is_err(),
        "1001 层必须失败（与 Python 一致）"
    );
}
