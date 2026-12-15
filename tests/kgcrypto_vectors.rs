//! 判据：Rust 的 kgcrypto 必须与 **TS 实现**逐条一致（其根是浏览器实测向量）。
//!
//! ⚠️ 密文/密钥包一律用**十六进制**存放在表里：长 base64 会被仓库隐私闸门误当凭证
//! （2026-12-12 已经因此红过三次）。

use base64::Engine as _;
use polymas::protocol::pyjson::{py_dumps_compact, py_loads};
use polymas::upstream::kgcrypto::{
    KgError, SELF_TEST_BLOB_HEX, SELF_TEST_WANT_HEX, aes_key_from_blob_bytes, fetch_enc_blob,
    hex_decode, hex_encode, rsa_encrypt_b64, rsa_public_op_bytes, self_test, yxyz_with_key,
};
use serde_json::Value;

const TABLE: &str = "tools/fixtures/kgcrypto_vectors.json";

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

fn blob_of(t: &Value) -> Vec<u8> {
    hex_decode(t["blob_hex"].as_str().unwrap()).expect("表里的 blob_hex 必须合法")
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

/// 源码里的自检常量与表里的值必须是同一份（两处不一致就说明有人只改了一边）
#[test]
fn self_test_constants_match_table() {
    let t = table();
    assert_eq!(
        SELF_TEST_BLOB_HEX,
        t["blob_hex"].as_str().unwrap(),
        "blob 常量与表不一致"
    );
    assert_eq!(
        SELF_TEST_WANT_HEX,
        t["want_hex"].as_str().unwrap(),
        "want 常量与表不一致"
    );
}

/// 解出的 cKey 只比长度与 FNV（表里不落密钥原文）
#[test]
fn aes_key_matches_ts() {
    let t = table();
    let key = aes_key_from_blob_bytes(&blob_of(&t)).expect("应当能解出 cKey");
    assert_eq!(key.len() as u64, t["key_len"].as_u64().unwrap(), "key 长度");
    assert_eq!(fnv1a(&key), t["key_fnv"].as_str().unwrap(), "key 内容");
}

/// 明文序列化（compact）与加密结果逐条对拍
#[test]
fn secret_str_matches_ts() {
    let t = table();
    let key = aes_key_from_blob_bytes(&blob_of(&t)).unwrap();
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
        // ② 加密结果（十六进制对拍）
        assert_eq!(
            yxyz_with_key(compact, &key).unwrap(),
            c["secret_hex"].as_str().unwrap(),
            "{id}：密文不一致"
        );
    }
}

/// 公钥幂运算的结果应当是 JSON（含 cKey）；坏输入必须报错而不是 panic
#[test]
fn rsa_public_op_and_errors() {
    let t = table();
    let plain = rsa_public_op_bytes(&blob_of(&t)).expect("自检 blob 应能解开");
    let text = String::from_utf8_lossy(&plain);
    assert!(text.starts_with('{'), "明文应以 {{ 开头，实得 {text:?}");
    assert!(text.contains("cKey"), "明文里应有 cKey");

    assert!(
        rsa_public_op_bytes(&[0xff, 0xff]).is_none(),
        "垃圾字节必须 None"
    );
    assert!(matches!(
        aes_key_from_blob_bytes(&[0xff, 0xff]),
        Err(KgError::BadBlob(_))
    ));
    // 坏 key 长度
    assert!(matches!(
        yxyz_with_key("x", "short"),
        Err(KgError::BadKeyLen(5))
    ));
}

/// 期望表里不该出现密钥原文（隐私闸门也靠这条自查）
#[test]
fn table_has_no_raw_key() {
    let t = table();
    let key = aes_key_from_blob_bytes(&blob_of(&t)).unwrap();
    let raw = std::fs::read_to_string(TABLE).unwrap();
    assert!(!raw.contains(&key), "表里出现了 AES 密钥原文");
    assert!(
        !raw.contains(&hex_encode(key.as_bytes())),
        "表里出现了密钥的十六进制"
    );
}

#[test]
fn rsa_encrypt_b64_shape_and_determinism() {
    // 密文是模幂结果（看不出 PKCS 头）⇒ 只能验：模长 128 字节、同一明文确定、不同明文不同。
    let a = rsa_encrypt_b64("{\"module\":6}").expect("应能加密");
    let b = rsa_encrypt_b64("{\"module\":6}").expect("应能加密");
    let c = rsa_encrypt_b64("{\"module\":7}").expect("应能加密");
    assert_eq!(a, b, "PS 是确定性填充 ⇒ 同明文同密文");
    assert_ne!(a, c);
    for x in [&a, &c] {
        let raw = base64::engine::general_purpose::STANDARD
            .decode(x)
            .expect("base64");
        assert_eq!(raw.len(), 128, "1024-bit 模长 ⇒ 128 字节（含前导 0）");
        assert!(raw.iter().any(|b| *b != 0));
    }
    // 超过 (128-11) 字节必须拒绝，而不是悄悄截断
    assert!(rsa_encrypt_b64(&"x".repeat(118)).is_none());
}

#[test]
fn fetch_enc_blob_parses_rt_sl_and_errors_clearly() {
    let mut get =
        |url: &str| {
            assert!(url.starts_with(
                "https://appcomm-user.upstream.example.com/app-commserv-user/c/has?uid="
            ));
            Ok(b"{\"rt\":{\"sl\":\"BLOB123\"}}".to_vec())
        };
    assert_eq!(fetch_enc_blob(&mut get, 6).unwrap(), "BLOB123");

    let mut missing = |_u: &str| Ok(b"{\"rt\":{}}".to_vec());
    assert!(matches!(
        fetch_enc_blob(&mut missing, 6),
        Err(KgError::Has(_))
    ));
    let mut bad = |_u: &str| Ok(b"not json".to_vec());
    assert!(matches!(fetch_enc_blob(&mut bad, 6), Err(KgError::Has(_))));
}
