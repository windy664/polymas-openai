//! 判据：Rust 的 pytext 必须与 **TS 实现**逐条一致（UTF-8 替换解码 / splitlines / unquote / b64url）。

use polymas::upstream::pytext::{
    py_b64_url_decode, py_decode_utf8_replace, py_decode_utf8_strict, py_splitlines, py_unquote,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/pytext_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_pytext_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn bytes_of(v: &Value) -> Vec<u8> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|b| b.as_u64().unwrap() as u8)
        .collect()
}

#[test]
fn decode_replace_matches_ts() {
    let t = table();
    let cases = t["decode"].as_array().unwrap();
    assert!(cases.len() >= 12, "用例被删了");
    let mut replaced = 0;
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let bytes = bytes_of(&c["bytes"]);
        let got = py_decode_utf8_replace(&bytes);
        assert_eq!(
            got,
            c["replace"].as_str().unwrap(),
            "{id}：replace 解码不一致"
        );
        if got.contains('\u{fffd}') {
            replaced += 1;
        }
        // 严格解码：坏输入必须是 None（不许静默成替换字符）
        let strict = py_decode_utf8_strict(&bytes);
        match c["strict"].as_str() {
            Some(s) => assert_eq!(strict.as_deref(), Some(s), "{id}：严格解码不一致"),
            None => assert_eq!(strict, None, "{id}：坏输入严格解码必须 None"),
        }
    }
    assert!(
        replaced >= 8,
        "替换字符用例太少（{replaced}）——那才是这条判据的重点"
    );
}

#[test]
fn splitlines_matches_ts() {
    let t = table();
    for c in t["split"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let want: Vec<String> = c["out"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_owned())
            .collect();
        assert_eq!(py_splitlines(c["input"].as_str().unwrap()), want, "{id}");
    }
}

#[test]
fn unquote_matches_ts() {
    let t = table();
    for c in t["unquote"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        assert_eq!(
            py_unquote(c["input"].as_str().unwrap()),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

#[test]
fn b64url_matches_ts() {
    let t = table();
    for c in t["b64"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let got = py_b64_url_decode(c["input"].as_str().unwrap());
        match c["out"].as_array() {
            Some(arr) => {
                let want: Vec<u8> = arr.iter().map(|b| b.as_u64().unwrap() as u8).collect();
                assert_eq!(got, Some(want), "{id}");
            }
            None => assert_eq!(got, None, "{id}：残留 1 个字符必须报错（None）"),
        }
    }
}

/// ⚠️ 这条判据要说明「为什么 SSE 必须**按行**解码、不能按 TCP 块解码」：
/// 整段解码永远正确；但**多字节字符被块边界切开**时，逐块解码必然吐出 U+FFFD。
#[test]
fn chunked_decoding_hazard_is_documented() {
    let s = "中文😀abc";
    let bytes = s.as_bytes();
    // ① 整段解码：正确
    assert_eq!(py_decode_utf8_replace(bytes), s);

    // ② 逐字节切：必然产生替换字符（切在多字节字符中间）
    let mut byte_wise = String::new();
    for b in bytes {
        byte_wise.push_str(&py_decode_utf8_replace(&[*b]));
    }
    assert_ne!(byte_wise, s, "逐字节解码不该还原出原文——这正是危险所在");
    assert!(byte_wise.contains('�'));

    // ③ 按**字符边界**切（模拟 SSE 的按行解码）：必须完全一致
    let mut aligned = String::new();
    for c in s.chars() {
        let mut buf = [0u8; 4];
        aligned.push_str(&py_decode_utf8_replace(c.encode_utf8(&mut buf).as_bytes()));
    }
    assert_eq!(aligned, s, "按字符边界切必须与整段一致");
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    let m = &t["meta"];
    assert_eq!(
        m["decode"].as_u64().unwrap() as usize,
        t["decode"].as_array().unwrap().len()
    );
    assert_eq!(
        m["split"].as_u64().unwrap() as usize,
        t["split"].as_array().unwrap().len()
    );
    assert_eq!(
        m["unquote"].as_u64().unwrap() as usize,
        t["unquote"].as_array().unwrap().len()
    );
    assert_eq!(
        m["b64"].as_u64().unwrap() as usize,
        t["b64"].as_array().unwrap().len()
    );
}
