//! kgcrypto —— 图谱课平台的请求加密（`polymas_crypto.py` 的逐字移植）。
//!
//! ⭐ 契约全部来自前端 `2.js` 的实测（不是照文档猜的）。三步：
//! ① `labc(6)`：RSA-PKCS1v15 加密 `{"module":6}` → GET `has` 接口 → 拿 `rt.sl`（服务端固定、可缓存）
//! ② `yxyz(data, sl)`：**裸 RSA 公钥幂运算** `m = c^e mod n` 还原明文（JSEncrypt 的 decrypt 走公钥），
//!    PKCS#1 v1.5 去填充 → JSON → 取 `cKey`
//! ③ AES-128-CBC-PKCS7(data, cKey, iv="1g3qqdh4jvbskb9x") → base64
//!
//! ⚠️ 两条纪律：
//! - 幂运算必须**自己用 BigUint 做**（严格校验 padding 的实现会拒绝 2.js 的宽松去填充）；
//! - 明文序列化必须用 `py_dumps_compact`（`separators=(",", ":")`），不能用默认分隔符。

use aes::Aes128;
// cipher 0.4：状态式加密走 BlockEncryptMut（cbc::Encryptor 只实现了它）；
// encrypt_padded_vec_mut 在 cipher 的 alloc + block-padding feature 后面（Cargo.toml 里显式打开）
use base64::Engine as _;
use cipher::{BlockEncryptMut, KeyIvInit, block_padding::Pkcs7};
use num_bigint::BigUint;

use crate::protocol::pyjson::{PyVal, py_dumps_compact, py_loads, py_str, py_truthy};

/// 平台硬编码的 RSA 公钥（2.js: `rsaUtil.genKeyPair` 里的 `MIGfMA0…`，SubjectPublicKeyInfo）
pub const RSA_PUBLIC_KEY_B64: &str = "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCgfZmpLpPEpEFRKBe+ZjWJUjPe+7qg7pGqcfN3j2egJ8H2mrKwaEqZEnPnpi2O3hN8HRyaFozDOp8gwZiYfiIZjWy0Jr/FNAiiKYh5bq0GsEn+ieMmRyJg/+i1rqizhvCXvFdrdGhFTw5EBwTpsGdwe1utdlrvIJUAFWj9Yh4qbQIDAQAB";

/// CryptoJS 的 `aesUtil.iv`（16 字节）
pub const IV: &[u8] = b"1g3qqdh4jvbskb9x";

/// 2.js 的 `labc` 打这个地址
pub const KEY_URL_HAS: &str = "https://appcomm-user.upstream.example.com/app-commserv-user/c/has";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum KgError {
    /// 解密结果不是 JSON / 没有 cKey
    BadBlob(String),
    /// AES key 长度不是 16/24/32
    BadKeyLen(usize),
    /// 序列化失败（理论上不会发生）
    Dump(String),
}

impl std::fmt::Display for KgError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::BadBlob(m) => write!(f, "kgcrypto: {m}"),
            Self::BadKeyLen(n) => write!(f, "AES key 长度非法: {n}"),
            Self::Dump(m) => write!(f, "kgcrypto 序列化失败: {m}"),
        }
    }
}

impl std::error::Error for KgError {}

// ── DER：从 SubjectPublicKeyInfo 里取 (n, e) ─────────────────────────────

/// 极简 DER 走查：只认 `SEQUENCE { SEQUENCE { OID, NULL }, BITSTRING { 0x00,
/// SEQUENCE { INTEGER n, INTEGER e } } }` 这一种形状（公钥是固定的，形状不会变）。
fn der_rsa_public(der: &[u8]) -> Option<(BigUint, BigUint)> {
    fn read_tlv<'a>(buf: &'a [u8], pos: &mut usize) -> Option<(u8, &'a [u8])> {
        let tag = *buf.get(*pos)?;
        *pos += 1;
        let mut len = *buf.get(*pos)? as usize;
        *pos += 1;
        if len & 0x80 != 0 {
            let n = len & 0x7f;
            len = 0;
            for _ in 0..n {
                len = (len << 8) | *buf.get(*pos)? as usize;
                *pos += 1;
            }
        }
        let body = buf.get(*pos..*pos + len)?;
        *pos += len;
        Some((tag, body))
    }

    let mut pos = 0usize;
    let (tag, spki) = read_tlv(der, &mut pos)?;
    if tag != 0x30 {
        return None;
    }
    let mut p = 0usize;
    let (alg_tag, _alg) = read_tlv(spki, &mut p)?;
    if alg_tag != 0x30 {
        return None;
    }
    let (bits_tag, bits) = read_tlv(spki, &mut p)?;
    if bits_tag != 0x03 {
        return None;
    }
    // BITSTRING 头一个字节是「未用位数」，必须是 0
    let body = bits.get(1..)?;
    let mut q = 0usize;
    let (seq_tag, seq) = read_tlv(body, &mut q)?;
    if seq_tag != 0x30 {
        return None;
    }
    let mut s = 0usize;
    let (n_tag, n_bytes) = read_tlv(seq, &mut s)?;
    let (e_tag, e_bytes) = read_tlv(seq, &mut s)?;
    if n_tag != 0x02 || e_tag != 0x02 {
        return None;
    }
    Some((
        BigUint::from_bytes_be(n_bytes),
        BigUint::from_bytes_be(e_bytes),
    ))
}

fn public_numbers() -> (BigUint, BigUint) {
    let der = base64::engine::general_purpose::STANDARD
        .decode(RSA_PUBLIC_KEY_B64)
        .expect("内置公钥必须是合法 base64");
    der_rsa_public(&der).expect("内置公钥必须是标准 SubjectPublicKeyInfo")
}

// ── RSA 公钥幂运算 ──────────────────────────────────────────────────────

/// 复刻 2.js 的解填充：跳前导 0 → 跳 type byte → 找 0x00 分隔符 → 取明文
fn pkcs1_unpad(raw: &[u8]) -> Option<Vec<u8>> {
    let mut i = 0usize;
    while i < raw.len() && raw[i] == 0 {
        i += 1;
    }
    i += 1; // type byte（0x02）
    while i < raw.len() && raw[i] != 0 {
        i += 1;
    }
    i += 1; // 分隔符 0x00
    if i > raw.len() {
        return None;
    }
    Some(raw[i..].to_vec())
}

/// 打包 JSEncrypt 的 decrypt：其实是**公钥幂运算**。
///
/// 服务端用私钥做裸 RSA（`m = c^d mod n`），客户端用公钥还原（`c^e mod n`）。
/// ⚠️ to_bytes((bit_length+7)//8) —— **不补前导零**到固定长度（这里同样不补）
pub fn rsa_public_op(blob_b64: &str) -> Option<Vec<u8>> {
    let (n, e) = public_numbers();
    let ct_bytes = base64::engine::general_purpose::STANDARD
        .decode(blob_b64)
        .ok()?;
    let ct = BigUint::from_bytes_be(&ct_bytes);
    let m = ct.modpow(&e, &n);
    pkcs1_unpad(&m.to_bytes_be())
}

// ── 取 cKey ────────────────────────────────────────────────────────────

/// 从 sl（RSA 密文）里取出 AES 密钥 `cKey`
pub fn aes_key_from_blob(blob_b64: &str) -> Result<String, KgError> {
    let plain = String::from_utf8_lossy(
        &rsa_public_op(blob_b64).ok_or_else(|| KgError::BadBlob("RSA 去填充失败".into()))?,
    )
    .into_owned();
    let v = py_loads(&plain).map_err(|_| {
        KgError::BadBlob(format!(
            "解密结果不是 JSON: {}",
            plain.chars().take(120).collect::<String>()
        ))
    })?;
    let key = v.as_dict().and_then(|d| d.get("cKey"));
    match key {
        Some(k) if py_truthy(k) => Ok(py_str(k)),
        _ => Err(KgError::BadBlob(format!(
            "解密结果里没有 cKey: {}",
            plain.chars().take(120).collect::<String>()
        ))),
    }
}

// ── AES ────────────────────────────────────────────────────────────────

/// 2.js 的 `yxyz(data, key)`：解出 cKey → AES-CBC-PKCS7 加密 → base64
pub fn yxyz(data: &str, blob_b64: &str) -> Result<String, KgError> {
    let key = aes_key_from_blob(blob_b64)?;
    let kb = key.as_bytes();
    let cipher: String = match kb.len() {
        16 => {
            let enc = cbc::Encryptor::<Aes128>::new_from_slices(kb, IV)
                .map_err(|_| KgError::BadKeyLen(kb.len()))?;
            let ct = enc.encrypt_padded_vec_mut::<Pkcs7>(data.as_bytes());
            base64::engine::general_purpose::STANDARD.encode(ct)
        }
        n => return Err(KgError::BadKeyLen(n)),
    };
    Ok(cipher)
}

/// 把请求参数加密成 `secretStr`（明文 = `py_dumps_compact(params)`）
pub fn secret_str(params: &PyVal, blob_b64: &str) -> Result<String, KgError> {
    let plain = py_dumps_compact(params).map_err(|e| KgError::Dump(e.to_string()))?;
    yxyz(&plain, blob_b64)
}

// ── 自检向量（与「真 2.js 在浏览器里跑出来的结果」逐字节比对）────────────

pub const SELF_TEST_BLOB: &str = "KomLn7VDcgvS93cRo1Uu9T71ZdZ4aLssymobN2neRpuiWOI/xV2JrgFuY9GvWIGeXdfUhtPMlsvCz3JniCPfb4lmp/k+/yDva4PVyk/ant6bASs/X1zitVYTZB+QW7Qyx9fgMWBYvfISMfjrHZlnIFrLRqPHh5wlQIgEzM4GVik=";
pub const SELF_TEST_WANT: &str =
    "xNGL3ZddlbW0wBk3e5z76ShNiwuK2v4sEp6qKanRe5O3ost29eXZQVH7PuXJbJNC0yWkAS2u+76empIbK8ybfw==";

/// ⇒ true = 与浏览器逐字节一致
pub fn self_test() -> bool {
    let mut p = crate::protocol::pyjson::PyDict::new();
    p.set("courseId", PyVal::Str("2102376296069148672".into()));
    p.set("classId", PyVal::Str("310569".into()));
    match secret_str(&PyVal::Dict(p), SELF_TEST_BLOB) {
        Ok(got) => got == SELF_TEST_WANT,
        Err(_) => false,
    }
}
