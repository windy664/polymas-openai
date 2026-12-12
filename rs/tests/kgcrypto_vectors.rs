//! 判据：Rust 的 kgcrypto 必须与 **TS 实现**逐条一致（其根是浏览器实测向量）。

use polymas::protocol::pyjson::{py_dumps_compact, py_loads};
use polymas::upstream::kgcrypto::{
    KgError, aes_key_from_blob, rsa_public_op, secret_str, self_test,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/kgcrypto_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_kgcrypto_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn fnv1a(s: &str) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in s.as_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{h:016x}")
}

/// ⭐⭐ 最强的一条：期望值来自**浏览器里真跑出来的 2.js 结果**（经 TS 复现）
#[test]
fn self_test_matches_browser_vector() {
    let t = table();
    assert!(
        t["self_test"].as_bool().unwrap(),
        "期望表说 TS 自己过不了自检"
    );
    assert!(self_test(), "Rust 的 secretStr 与浏览器逐字节不一致");
}

/// 解出的 cKey 只比长度与 FNV（表里不落密钥原文）
#[test]
fn aes_key_matches_ts() {
    let t = table();
    let blob = t["blob"].as_str().unwrap();
    let key = aes_key_from_blob(blob).expect("应当能解出 cKey");
    assert_eq!(key.len() as u64, t["key_len"].as_u64().unwrap(), "key 长度");
    assert_eq!(fnv1a(&key), t["key_fnv"].as_str().unwrap(), "key 内容");
}

/// 明文序列化（compact）与加密结果逐条对拍
#[test]
fn secret_str_matches_ts() {
    let t = table();
    let blob = t["blob"].as_str().unwrap();
    let cases = t["cases"].as_array().unwrap();
    assert!(cases.len() >= 5);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let compact = c["compact"].as_str().unwrap();
        let parsed =
            py_loads(compact).unwrap_or_else(|e| panic!("{id}：compact 不是合法 JSON（{e}）"));
        // ① 序列化往返：解析再紧凑序列化，必须逐字相同
        assert_eq!(
            py_dumps_compact(&parsed).unwrap(),
            compact,
            "{id}：紧凑序列化不一致"
        );
        // ② 加密结果
        assert_eq!(
            secret_str(&parsed, blob).unwrap(),
            c["secret"].as_str().unwrap(),
            "{id}：secretStr 不一致"
        );
    }
}

/// 公钥幂运算的结果应当是 JSON（含 cKey）；坏输入必须报错而不是 panic
#[test]
fn rsa_public_op_and_errors() {
    let t = table();
    let blob = t["blob"].as_str().unwrap();
    let plain = rsa_public_op(blob).expect("自检 blob 应能解开");
    let text = String::from_utf8_lossy(&plain);
    assert!(text.starts_with('{'), "明文应以 {{ 开头，实得 {text:?}");
    assert!(text.contains("cKey"), "明文里应有 cKey");

    assert!(rsa_public_op("!!!").is_none(), "非法 base64 必须 None");
    assert!(matches!(aes_key_from_blob("!!!"), Err(KgError::BadBlob(_))));
}

/// 期望表里不该出现密钥原文（隐私闸门也靠这条自查）
#[test]
fn table_has_no_raw_key() {
    let t = table();
    let blob = t["blob"].as_str().unwrap();
    let key = aes_key_from_blob(blob).unwrap();
    let raw = std::fs::read_to_string(TABLE).unwrap();
    assert!(!raw.contains(&key), "表里出现了 AES 密钥原文");
}
