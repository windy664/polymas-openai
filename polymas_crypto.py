#!/usr/bin/env python3
"""
上游平台「AI 课程中心 / 图谱课（mapCourse）」平台的请求加密 —— 纯 Python 复现。

契约全部来自 **base2.upstream.example.com/js/2.js 的实测**（2026-11-30），不是照文档猜的。

────────────────────────────────────────────────────────────────────────
1. 拿「加密密钥包」（2.js 的 labc(n)）

   labc(6):
     obj    = {"module": 6}
     uid    = RSA_PKCS1v15_加密(JSON.stringify(obj), 平台公钥)   → base64
     GET    https://appcomm-user.upstream.example.com/app-commserv-user/c/has?uid=<uid>
     resp   = {"rt": {"sl": "<172 字符 base64>"}}

   ⚠️ 服务端返回的 sl 是 **固定的**（实测连调 3 次逐字节相同）⇒ 后续 secretStr 确定性。
   ⚠️ 这个接口 **不需要 cookie**（实测裸调即通）。

────────────────────────────────────────────────────────────────────────
2. 算 secretStr（2.js 的 yxyz(data, key)）

   yxyz(data, sl):
     kp    = rsaUtil.genKeyPair()          # 固定公钥
     ret   = rsaUtil.decrypt(sl, kp.publicKey)
             ⚠️ 名字叫 decrypt，但打包的 JSEncrypt 里 decrypt 走的是 **公钥幂运算**
                （服务端用私钥做了裸 RSA ⇒ 这里 pow(ct, e, n) 即可还原明文），
                并按 PKCS#1 v1.5 去填充。
     ret   = JSON.parse(ret)                # {"cKey":"<16字符>","ckv":1,"key":"…",
                                            #  "module":6,"nkv":2,"osVersion":3}
     key   = ret["cKey"]                    # ← 真正的 AES 密钥（16 字符）
     out   = AES-128-CBC-PKCS7(data, key, iv="1g3qqdh4jvbskb9x") → base64

   ⚠️ 我第一版把「RSA 结果的 base64 前 16 字节」当 AES key ⇒ 字节级不匹配。
      真值是 **解密后 JSON 里的 cKey**。

────────────────────────────────────────────────────────────────────────
3. secretStr 放在哪（实测）

   前端 axios 拦截器：请求体被 **整体替换** 成 {secretStr, date}，
   再 qs.stringify ⇒ body = "secretStr=…&date=…"（application/x-www-form-urlencoded）。
   原始业务参数（被加密的明文）不参与校验。

   ⚠️ 实测：secretStr 放 **URL query** 也能通（后端两种都收），
      放 header（XQJZXHIZ）不通；GET 该接口回「不支持的HTTP 'GET' 请求」。

────────────────────────────────────────────────────────────────────────
4. 幂等 & 确定性

   sl 固定 ⇒ cKey 固定 ⇒ 同样明文 ⇒ 同样 secretStr ⇒ 不用每次重算，
   但 date 每次要刷新。
"""
from __future__ import annotations

import base64
import json
import time
import urllib.parse
from typing import Any, Dict, Optional

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives import padding as sym_padding

# ── 平台硬编码的 RSA 公钥（2.js: rsaUtil.genKeyPair 里的 'MIGfMA0…'）────────
RSA_PUBLIC_KEY_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCgfZmpLpPEpEFRKBe+ZjWJUjPe+7qg7pGqcfN3j2eg"
    "J8H2mrKwaEqZEnPnpi2O3hN8HRyaFozDOp8gwZiYfiIZjWy0Jr/FNAiiKYh5bq0GsEn+ieMmRyJg/+i1rq"
    "izhvCXvFdrdGhFTw5EBwTpsGdwe1utdlrvIJUAFWj9Yh4qbQIDAQAB"
)
RSA_PEM = ("-----BEGIN PUBLIC KEY-----\n" + RSA_PUBLIC_KEY_B64 +
           "\n-----END PUBLIC KEY-----\n")

# ── CryptoJS 的 IV：aesUtil.iv = "31673371716468346a7662736b623978"（hex 串）────
# hex 解出来正好是 16 字节 "1g3qqdh4jvbskb9x"
IV = "1g3qqdh4jvbskb9x"

# ── 2.js 的 labc 打这个地址 ───────────────────────────────────────────────
KEY_URL_HAS = "https://appcomm-user.upstream.example.com/app-commserv-user/c/has"


def _public_key():
    return serialization.load_pem_public_key(RSA_PEM.encode())


def rsa_encrypt_b64(text: str) -> str:
    """RSA/ECB/PKCS1-v1_5 加密（JSEncrypt 的默认模式）→ base64。"""
    return base64.b64encode(
        _public_key().encrypt(text.encode("utf-8"), padding.PKCS1v15())
    ).decode()


def rsa_public_op_b64(blob_b64: str) -> bytes:
    """打包 JSEncrypt 的 decrypt：其实做的是 **公钥幂运算**。

    服务端用私钥做了裸 RSA（m = c^d mod n），客户端用公钥还原（c^e mod n），
    还原后是 PKCS#1 v1.5 填充块。
    """
    pub = _public_key()
    n = pub.public_numbers().n
    e = pub.public_numbers().e
    ct = int.from_bytes(base64.b64decode(blob_b64), "big")
    m = pow(ct, e, n)
    raw = m.to_bytes((m.bit_length() + 7) // 8, "big")
    return _pkcs1_unpad(raw)


def _pkcs1_unpad(raw: bytes) -> bytes:
    """复刻 2.js 的解填充：跳前导 0 → 跳 type byte → 找 0x00 分隔符 → 取明文。"""
    i = 0
    while i < len(raw) and raw[i] == 0:
        i += 1
    i += 1                      # 跳 type byte（PKCS#1 的 0x02）
    while i < len(raw) and raw[i] != 0:
        i += 1
    i += 1                      # 跳 0x00 分隔符
    if i > len(raw):
        raise ValueError("PKCS#1 去填充失败：明文被截断")
    return raw[i:]


def aes_key_from_blob(blob_b64: str) -> str:
    """从 sl（RSA 密文）里取出 AES 密钥 cKey。"""
    plain = rsa_public_op_b64(blob_b64).decode("utf-8")
    obj = json.loads(plain)
    key = obj.get("cKey")
    if not key:
        raise ValueError(f"解密结果里没有 cKey: {plain[:120]}")
    return key


def _aes_cbc_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-128-CBC + PKCS7。key 长度必须 16/24/32。"""
    if len(key) not in (16, 24, 32):
        raise ValueError(f"AES key 长度非法: {len(key)}")
    padder = sym_padding.PKCS7(algorithms.AES.block_size).padder()
    padded = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return enc.update(padded) + enc.finalize()


def yxyz(data: str, blob_b64: str) -> str:
    """2.js 的 yxyz(data, key)：解出 cKey → AES-CBC 加密 → base64。"""
    aes_key = aes_key_from_blob(blob_b64)
    out = _aes_cbc_encrypt(data.encode("utf-8"), aes_key.encode("utf-8"),
                            IV.encode("utf-8"))
    return base64.b64encode(out).decode()


def secret_str(params: Any, blob_b64: str) -> str:
    """把请求参数加密成 secretStr（明文 = JSON.stringify(params)）。"""
    return yxyz(json.dumps(params, ensure_ascii=False, separators=(",", ":")),
                blob_b64)


def fetch_enc_blob(http_get, module_no: int = 6) -> str:
    """调 appcomm-user 的 has 接口拿「加密密钥包」（等价于 2.js 的 labc(n)）。

    http_get: 一个 (url) -> str 的可调用对象（注入是为了不绑死 HTTP 栈）。
    """
    uid = rsa_encrypt_b64(json.dumps({"module": module_no}, separators=(",", ":")))
    url = KEY_URL_HAS + "?" + urllib.parse.urlencode({"uid": uid})
    raw = http_get(url)
    try:
        obj = json.loads(raw)
    except Exception as exc:  # pragma: no cover - 防御
        raise RuntimeError(f"has 接口返回的不是 JSON: {raw[:160]}") from exc
    sl = (obj.get("rt") or {}).get("sl")
    if not sl:
        raise RuntimeError(f"has 接口没返回 rt.sl: {raw[:160]}")
    return sl


def signed_body(params: Any, blob_b64: str,
                date_ms: Optional[int] = None) -> str:
    """前端拦截器最终发出的请求体：secretStr=…&date=…（form-urlencoded）。"""
    sec = secret_str(params, blob_b64)
    date = int(time.time() * 1000) if date_ms is None else int(date_ms)
    return urllib.parse.urlencode({"secretStr": sec, "date": date})


def signed_query(params: Any, blob_b64: str,
                 date_ms: Optional[int] = None) -> str:
    """secretStr + date 放在 URL query 的形式（后端同样收，见 §3）。"""
    sec = secret_str(params, blob_b64)
    date = int(time.time() * 1000) if date_ms is None else int(date_ms)
    return urllib.parse.urlencode({"secretStr": sec, "date": date})


# ── 自检：与「真 2.js 在浏览器里跑出来的结果」逐字节比对 ────────────────────
_SELF_TEST_BLOB = (
    "KomLn7VDcgvS93cRo1Uu9T71ZdZ4aLssymobN2neRpuiWOI/xV2JrgFuY9GvWIGeXdfUhtPMlsvCz3Jni"
    "CPfb4lmp/k+/yDva4PVyk/ant6bASs/X1zitVYTZB+QW7Qyx9fgMWBYvfISMfjrHZlnIFrLRqPHh5wlQI"
    "gEzM4GVik="
)
_SELF_TEST_WANT = (
    "xNGL3ZddlbW0wBk3e5z76ShNiwuK2v4sEp6qKanRe5O3ost29eXZQVH7PuXJbJNC0yWkAS2u+76empIbK8ybfw=="
)


def self_test() -> bool:
    got = secret_str({"courseId": "2102376296069148672", "classId": "310569"},
                     _SELF_TEST_BLOB)
    ok = got == _SELF_TEST_WANT
    print("python :", got)
    print("browser:", _SELF_TEST_WANT)
    print("MATCH  :", ok)
    return ok


if __name__ == "__main__":
    import sys
    sys.exit(0 if self_test() else 1)
