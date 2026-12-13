//! 判据：Rust 的 `protocol/pystr` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_pystr_vectors.mjs` 直接 import `src/prompt/pystr.ts`
//! 产出（只调 TS 实现，不读 `rs/` 任何代码）⇒ 期望与被测对象不同源。
//! 生表：`node tools/gen_prompt_pystr_vectors.mjs --write`；校验：`--check`。
//!
//! 表里故意不含孤立代理项：JSON 的 `\ud800` 不是合法 UTF-8，`serde_json` 会拒绝，
//! Rust 的 `&str` 也存不下这类输入。这条行为写进 §9.5.27，不靠判据覆盖。

use polymas::protocol::pyjson::{PyDict, PyNum, PyVal};
use polymas::protocol::pystr::{
    PY_DOLLAR, PY_WORD_CLASS, py_float_strict, py_int_strict, py_last_char, py_len, py_lstrip,
    py_repr, py_rfind, py_rstrip, py_rstrip_chars, py_slice, py_split_ws, py_str, py_strip,
    py_truthy,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_pystr_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_pystr_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

/// tagged 值模型 → `PyVal`（与生成器的 `build()` 一一对应）。
fn build(v: &Value) -> PyVal {
    match v["t"].as_str().unwrap() {
        "none" => PyVal::None,
        "bool" => PyVal::Bool(v["v"].as_bool().unwrap()),
        "num" => PyVal::Num(PyNum::new(v["raw"].as_str().unwrap())),
        "str" => PyVal::Str(v["s"].as_str().unwrap().to_owned()),
        "list" => {
            let n = v["n"].as_u64().unwrap();
            PyVal::List(
                (0..n)
                    .map(|i| PyVal::Num(PyNum::from_i64(i as i64)))
                    .collect(),
            )
        }
        "dict" => {
            let n = v["n"].as_u64().unwrap();
            let mut d = PyDict::new();
            for i in 0..n {
                d.set(format!("k{i}"), PyVal::Num(PyNum::from_i64(i as i64)));
            }
            PyVal::Dict(d)
        }
        other => panic!("未知 tag {other}"),
    }
}

fn same_f64(got: f64, want: f64) -> bool {
    (got.is_nan() && want.is_nan()) || got == want
}

/// 表里的 `ok` 是 JS `String(v)` 的结果（`NaN` / `±Infinity` 是字面量）。
fn parse_ok(raw: &str) -> f64 {
    match raw {
        "NaN" => f64::NAN,
        "Infinity" => f64::INFINITY,
        "-Infinity" => f64::NEG_INFINITY,
        other => other
            .parse::<f64>()
            .unwrap_or_else(|e| panic!("表里的 ok {other:?} 不是数字：{e}")),
    }
}

#[test]
fn strip_and_len_match_ts() {
    let t = table();
    let cases = arr(&t, "unary");
    assert!(cases.len() >= 16, "用例被删了（应 ≥16）");
    for c in cases {
        let s = c["s"].as_str().unwrap();
        assert_eq!(py_len(s), c["len"].as_u64().unwrap() as usize, "{s:?} len");
        assert_eq!(py_strip(s), c["strip"].as_str().unwrap(), "{s:?} strip");
        assert_eq!(py_lstrip(s), c["lstrip"].as_str().unwrap(), "{s:?} lstrip");
        assert_eq!(py_rstrip(s), c["rstrip"].as_str().unwrap(), "{s:?} rstrip");
    }
}

#[test]
fn slices_match_ts() {
    let t = table();
    let cases = arr(&t, "slices");
    assert!(cases.len() >= 144, "用例被删了（应 ≥144）");
    for c in cases {
        let s = c["s"].as_str().unwrap();
        let start = c["start"].as_i64().unwrap();
        let end = c["end"].as_i64();
        assert_eq!(
            py_slice(s, start, end),
            c["expect"].as_str().unwrap(),
            "{s:?}[{start}:{end:?}]"
        );
    }
}

#[test]
fn rfind_matches_ts() {
    let t = table();
    let cases = arr(&t, "rfind");
    assert!(cases.len() >= 96, "用例被删了（应 ≥96）");
    for c in cases {
        let s = c["s"].as_str().unwrap();
        let sub = c["sub"].as_str().unwrap();
        assert_eq!(
            py_rfind(s, sub),
            c["expect"].as_i64().unwrap(),
            "{s:?} rfind {sub:?}"
        );
    }
}

#[test]
fn last_char_matches_ts() {
    let t = table();
    for c in arr(&t, "lastChar") {
        let s = c["s"].as_str().unwrap();
        assert_eq!(
            py_last_char(s),
            c["expect"].as_str().unwrap(),
            "{s:?} lastChar"
        );
    }
}

#[test]
fn rstrip_chars_matches_ts() {
    let t = table();
    let cases = arr(&t, "rstripChars");
    assert!(cases.len() >= 80, "用例被删了（应 ≥80）");
    for c in cases {
        let s = c["s"].as_str().unwrap();
        let chars = c["chars"].as_str().unwrap();
        assert_eq!(
            py_rstrip_chars(s, chars),
            c["expect"].as_str().unwrap(),
            "{s:?} rstrip-chars {chars:?}"
        );
    }
}

#[test]
fn split_ws_matches_ts() {
    let t = table();
    for c in arr(&t, "splitWs") {
        let s = c["s"].as_str().unwrap();
        let want: Vec<String> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap().to_owned())
            .collect();
        assert_eq!(py_split_ws(s), want, "{s:?} splitWs");
    }
}

#[test]
fn truthy_matches_ts() {
    let t = table();
    let cases = arr(&t, "truthy");
    assert!(cases.len() >= 27, "用例被删了（应 ≥27）");
    for c in cases {
        assert_eq!(
            py_truthy(&build(&c["val"])),
            c["expect"].as_bool().unwrap(),
            "{:?} truthy",
            c["val"]
        );
    }
}

#[test]
fn repr_matches_ts() {
    let t = table();
    let cases = arr(&t, "repr");
    assert!(cases.len() >= 27, "用例被删了（应 ≥27）");
    for c in cases {
        assert_eq!(
            py_repr(&build(&c["val"])),
            c["expect"].as_str().unwrap(),
            "{:?} repr",
            c["val"]
        );
    }
}

#[test]
fn str_matches_ts() {
    let t = table();
    let cases = arr(&t, "str");
    assert!(cases.len() >= 27, "用例被删了（应 ≥27）");
    for c in cases {
        assert_eq!(
            py_str(&build(&c["val"])),
            c["expect"].as_str().unwrap(),
            "{:?} str",
            c["val"]
        );
    }
}

#[test]
fn int_strict_matches_ts() {
    let t = table();
    let cases = arr(&t, "intStrict");
    assert!(cases.len() >= 16, "用例被删了（应 ≥16）");
    for c in cases {
        let input = c["input"].as_str().unwrap();
        match c["ok"].as_str() {
            Some(ok_raw) => {
                let want = parse_ok(ok_raw);
                let got =
                    py_int_strict(input).unwrap_or_else(|e| panic!("{input:?} 应能解析，却报 {e}"));
                assert!(same_f64(got, want), "{input:?}: got {got}, want {want}");
            }
            None => {
                let want = c["err"].as_str().unwrap();
                let got = py_int_strict(input)
                    .err()
                    .unwrap_or_else(|| panic!("{input:?} 应被拒绝，却成功"));
                assert_eq!(got.to_string(), want, "{input:?} 的错误消息");
            }
        }
    }
}

#[test]
fn float_strict_matches_ts() {
    let t = table();
    let cases = arr(&t, "floatStrict");
    assert!(cases.len() >= 24, "用例被删了（应 ≥24）");
    for c in cases {
        let input = c["input"].as_str().unwrap();
        match c["ok"].as_str() {
            Some(ok_raw) => {
                let want = parse_ok(ok_raw);
                let got = py_float_strict(input)
                    .unwrap_or_else(|e| panic!("{input:?} 应能解析，却报 {e}"));
                assert!(same_f64(got, want), "{input:?}: got {got}, want {want}");
            }
            None => {
                let want = c["err"].as_str().unwrap();
                let got = py_float_strict(input)
                    .err()
                    .unwrap_or_else(|| panic!("{input:?} 应被拒绝，却成功"));
                assert_eq!(got.to_string(), want, "{input:?} 的错误消息");
            }
        }
    }
}

/// `\b` / `$` 的正则片段必须逐字一致：JS 的 `\b` 漏掉中文词边界。
#[test]
fn regex_consts_match_ts() {
    let t = table();
    assert_eq!(PY_WORD_CLASS, t["wordClass"].as_str().unwrap());
    assert_eq!(PY_DOLLAR, t["dollar"].as_str().unwrap());
}
