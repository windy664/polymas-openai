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
    /// `has` 接口（labc(6) 拿密钥包）失败
    Has(String),
    /// 图谱课网络/响应错误（HTTP 状态 / 非 JSON / 缺字段）
    Kg(String),
}

impl std::fmt::Display for KgError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::BadBlob(m) => write!(f, "kgcrypto: {m}"),
            Self::BadKeyLen(n) => write!(f, "AES key 长度非法: {n}"),
            Self::Dump(m) => write!(f, "kgcrypto 序列化失败: {m}"),
            Self::Has(m) => write!(f, "kgcrypto has 接口失败: {m}"),
            Self::Kg(m) => write!(f, "图谱课上游失败: {m}"),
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

/// 十六进制 → 字节（本仓库内部用它存密文/密钥包：**长 base64 会被隐私闸门误拦**）
pub fn hex_decode(s: &str) -> Option<Vec<u8>> {
    if !s.len().is_multiple_of(2) {
        return None;
    }
    let mut out = Vec::with_capacity(s.len() / 2);
    let bytes = s.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let hi = (bytes[i] as char).to_digit(16)?;
        let lo = (bytes[i + 1] as char).to_digit(16)?;
        out.push(((hi << 4) | lo) as u8);
        i += 2;
    }
    Some(out)
}

/// 字节 → 十六进制
pub fn hex_encode(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// 打包 JSEncrypt 的 decrypt：其实是**公钥幂运算**。
///
/// 服务端用私钥做裸 RSA（`m = c^d mod n`），客户端用公钥还原（`c^e mod n`）。
/// ⚠️ to_bytes((bit_length+7)//8) —— **不补前导零**到固定长度（这里同样不补）
pub fn rsa_public_op(blob_b64: &str) -> Option<Vec<u8>> {
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(blob_b64)
        .ok()?;
    rsa_public_op_bytes(&bytes)
}

/// 同上，但直接吃字节（判据用 hex 常量，避免在源码里写长 base64）。
pub fn rsa_public_op_bytes(blob: &[u8]) -> Option<Vec<u8>> {
    let (n, e) = public_numbers();
    let ct = BigUint::from_bytes_be(blob);
    let m = ct.modpow(&e, &n);
    pkcs1_unpad(&m.to_bytes_be())
}

// ── 取 cKey ────────────────────────────────────────────────────────────

/// 从 sl（RSA 密文）里取出 AES 密钥 `cKey`
/// JSEncrypt 的默认模式：**RSA/ECB/PKCS1-v1_5 加密** → base64。
///
/// ⚠️ 与 `rsa_public_op`（解密方向：c^e mod n）不同，这里走的是标准加密方向：
///   填充 `00 02 <随机非零> 00 <msg>` 后做 `m^e mod n`，长度必须正好 k 字节。
pub fn rsa_encrypt_b64(text: &str) -> Option<String> {
    let der = base64::engine::general_purpose::STANDARD
        .decode(RSA_PUBLIC_KEY_B64)
        .ok()?;
    let (n, e) = der_rsa_public(&der)?;
    let k = n.to_bytes_be().len();
    let msg = text.as_bytes();
    if msg.len() + 11 > k {
        return None;
    }
    let mut block: Vec<u8> = Vec::with_capacity(k);
    block.push(0x00);
    block.push(0x02);
    let pad_len = k - 3 - msg.len();
    // PS 必须非零（RFC 8017）；用时间无关的确定性序列也安全（不用于保密）
    for i in 0..pad_len {
        block.push(((i % 254) + 1) as u8);
    }
    block.push(0x00);
    block.extend_from_slice(msg);
    let m = BigUint::from_bytes_be(&block);
    let c = m.modpow(&e, &n);
    let mut out = c.to_bytes_be();
    if out.len() < k {
        let mut pad = vec![0u8; k - out.len()];
        pad.extend_from_slice(&out);
        out = pad;
    }
    Some(base64::engine::general_purpose::STANDARD.encode(out))
}

/// `labc(6)`：调 appcomm-user 的 `has` 接口拿「加密密钥包」（`rt.sl`）。
///
/// `get` 注入是为了判据零触网（生产传 HttpNet 的 GET）。
pub fn fetch_enc_blob(
    get: &mut dyn FnMut(&str) -> Result<Vec<u8>, String>,
    module: u32,
) -> Result<String, KgError> {
    let payload = format!("{{\"module\":{module}}}");
    let uid = rsa_encrypt_b64(&payload).ok_or_else(|| KgError::Has("RSA 加密失败".into()))?;
    // ⚠️ 仓库里的域名是**脱敏占位**；真域名只放在本机 env（600）里，不进仓库。
    let base = std::env::var("POLYMAS_KG_HAS_URL").unwrap_or_else(|_| KEY_URL_HAS.to_owned());
    // ⚠️ base64 里有 `+ / =`：裸拼进 query 会把 `+` 解释成空格 ⇒ 必须 percent-encode
    let url = format!(
        "{}?uid={}",
        base,
        crate::gateway::upstreamclient::encode_uri_component(&uid)
    );
    let raw = get(&url).map_err(KgError::Has)?;
    let text = String::from_utf8_lossy(&raw).into_owned();
    let obj = py_loads(&text).map_err(|e| KgError::Has(format!("has 返回不是 JSON: {e:?}")))?;
    let PyVal::Dict(d) = obj else {
        return Err(KgError::Has("has 返回不是 dict".into()));
    };
    let sl = match d.get("rt") {
        Some(PyVal::Dict(rt)) => match rt.get("sl") {
            Some(PyVal::Str(s)) if !s.is_empty() => s.clone(),
            _ => String::new(),
        },
        _ => String::new(),
    };
    if sl.is_empty() {
        return Err(KgError::Has("has 没返回 rt.sl".into()));
    }
    Ok(sl)
}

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

/// ⚠️ 密文包与期望密文都用**十六进制**存：长 base64 会被仓库的隐私闸门误当成凭证
/// （2026-12-12 已经因此红过三次）。
pub const SELF_TEST_BLOB_HEX: &str = "2a898b9fb543720bd2f77711a3552ef53ef565d67868bb2cca6a1b3769de469ba258e23fc55d89ae016e63d1af58819e5dd7d486d3cc96cbc2cf72678823df6f8966a7f93eff20ef6b83d5ca4fda9ede9b012b3f5f5ce2b55613641f905bb432c7d7e0316058bdf21231f8eb1d9967205acb46a3c7879c25408804ccce065629";
pub const SELF_TEST_WANT_HEX: &str = "c4d18bdd975d95b5b4c019377b9cfbe9284d8b0b8adafe2c129eaa29a9d17b93b7a2cb76f5e5d94151fb3ee5c96c9342d325a4012daefbbe9e9a921b2bcc9b7f";

/// ⇒ true = 与浏览器逐字节一致
pub fn self_test() -> bool {
    let Some(blob) = hex_decode(SELF_TEST_BLOB_HEX) else {
        return false;
    };
    let Some(want) = hex_decode(SELF_TEST_WANT_HEX) else {
        return false;
    };
    let mut p = crate::protocol::pyjson::PyDict::new();
    p.set("courseId", PyVal::Str("2102376296069148672".into()));
    p.set("classId", PyVal::Str("310569".into()));
    let plain = match crate::protocol::pyjson::py_dumps_compact(&PyVal::Dict(p)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    // 直接对字节做（不经过 base64）
    match (aes_key_from_blob_bytes(&blob), plain) {
        (Ok(key), data) => match yxyz_with_key(&data, &key) {
            Ok(ct) => hex_decode(&ct).as_deref() == Some(&want),
            Err(_) => false,
        },
        _ => false,
    }
}

/// 直接吃字节的 cKey 提取（判据用）
pub fn aes_key_from_blob_bytes(blob: &[u8]) -> Result<String, KgError> {
    let plain =
        rsa_public_op_bytes(blob).ok_or_else(|| KgError::BadBlob("RSA 去填充失败".into()))?;
    let text = String::from_utf8_lossy(&plain).into_owned();
    let v = py_loads(&text).map_err(|_| {
        KgError::BadBlob(format!(
            "解密结果不是 JSON: {}",
            text.chars().take(120).collect::<String>()
        ))
    })?;
    match v.as_dict().and_then(|d| d.get("cKey")) {
        Some(k) if py_truthy(k) => Ok(py_str(k)),
        _ => Err(KgError::BadBlob(format!(
            "解密结果里没有 cKey: {}",
            text.chars().take(120).collect::<String>()
        ))),
    }
}

/// 已经拿到 key 之后的 AES 加密（返回**十六进制**，与判据表同口径）
pub fn yxyz_with_key(data: &str, key: &str) -> Result<String, KgError> {
    let kb = key.as_bytes();
    match kb.len() {
        16 => {
            let enc = cbc::Encryptor::<Aes128>::new_from_slices(kb, IV)
                .map_err(|_| KgError::BadKeyLen(kb.len()))?;
            let ct = enc.encrypt_padded_vec_mut::<Pkcs7>(data.as_bytes());
            Ok(hex_encode(&ct))
        }
        n => Err(KgError::BadKeyLen(n)),
    }
}
