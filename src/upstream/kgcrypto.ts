// kgcrypto.ts —— 上游平台图谱课平台的请求加密（polymas_crypto.py 的逐字移植）
//
// ⭐ 契约全部来自 base2.upstream.example.com/js/2.js 的实测（2026-11-30），不是照文档猜的。
//
// 三步：
//   ① labc(6)：RSA-PKCS1v15 加密 {"module":6} → GET has 接口 → 拿 rt.sl（**服务端固定，可缓存**）
//   ② yxyz(data, sl)：**裸 RSA 公钥幂运算** m = c^e mod n 还原明文（JSEncrypt 的 decrypt 走公钥），
//      PKCS#1 v1.5 去填充 → JSON → 取 cKey
//   ③ AES-128-CBC-PKCS7(data, cKey, iv="1g3qqdh4jvbskb9x") → base64
//
// ⚠️ 两条纪律：
//   · 幂运算必须**自己用 BigInt 做**（Node 的 publicDecrypt 会严格校验 padding，
//     而 2.js 的去填充是宽松版；且要的是「不补前导零」的 to_bytes 语义）
//   · 明文序列化必须用 pyDumpsCompact（json.dumps 的 separators=(",", ":")），
//     不能用 JSON.stringify（键序与数字格式都会分叉）
import { createCipheriv, createPublicKey, publicEncrypt, constants } from "node:crypto";
import { PyDict, PyNum, pyLoads, pyQuote, pyNumRepr, type PyVal } from "../protocol/pyjson.ts";
import { pyStr, pyTruthy } from "../prompt/pystr.ts";

/** 平台硬编码的 RSA 公钥（2.js: rsaUtil.genKeyPair 里的 MIGfMA0…） */
export const RSA_PUBLIC_KEY_B64 =
  "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCgfZmpLpPEpEFRKBe+ZjWJUjPe+7qg7pGqcfN3j2eg"
  + "J8H2mrKwaEqZEnPnpi2O3hN8HRyaFozDOp8gwZiYfiIZjWy0Jr/FNAiiKYh5bq0GsEn+ieMmRyJg/+i1rq"
  + "izhvCXvFdrdGhFTw5EBwTpsGdwe1utdlrvIJUAFWj9Yh4qbQIDAQAB";
export const RSA_PEM =
  "-----BEGIN PUBLIC KEY-----\n" + RSA_PUBLIC_KEY_B64 + "\n-----END PUBLIC KEY-----\n";

/** CryptoJS 的 aesUtil.iv（hex 串解出来正好 16 字节） */
export const IV = "1g3qqdh4jvbskb9x";

/** 2.js 的 labc 打这个地址 */
export const KEY_URL_HAS = "https://appcomm-user.upstream.example.com/app-commserv-user/c/has";

// ── 序列化 ──────────────────────────────────────────────────────────────

/** Python json.dumps(v, ensure_ascii=False, separators=(",", ":")) */
export function pyDumpsCompact(v: PyVal): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return pyQuote(v);
  if (v instanceof PyNum) return pyNumRepr(v);
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyQuote(k) + ":" + pyDumpsCompact(v.map.get(k) as PyVal));
    return "{" + parts.join(",") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => pyDumpsCompact(x)).join(",") + "]";
  throw new Error("pyDumpsCompact: 未知类型");
}

// ── RSA ─────────────────────────────────────────────────────────────────

/** RSA/ECB/PKCS1-v1_5 加密（JSEncrypt 的默认模式）→ base64 */
export function rsaEncryptB64(text: string): string {
  return publicEncrypt(
    { key: RSA_PEM, padding: constants.RSA_PKCS1_PADDING },
    Buffer.from(text, "utf8"),
  ).toString("base64");
}

function b64uToBigInt(s: string): bigint {
  const buf = Buffer.from(s.replace(/-/g, "+").replace(/_/g, "/"), "base64");
  return BigInt("0x" + buf.toString("hex"));
}

function modPow(base: bigint, exp: bigint, mod: bigint): bigint {
  let result = 1n;
  let b = base % mod;
  let e = exp;
  while (e > 0n) {
    if (e & 1n) result = (result * b) % mod;
    b = (b * b) % mod;
    e >>= 1n;
  }
  return result;
}

/** 复刻 2.js 的解填充：跳前导 0 → 跳 type byte → 找 0x00 分隔符 → 取明文 */
function pkcs1Unpad(raw: Uint8Array): Uint8Array {
  let i = 0;
  while (i < raw.length && raw[i] === 0) i++;
  i += 1;
  while (i < raw.length && raw[i] !== 0) i++;
  i += 1;
  if (i > raw.length) throw new Error("PKCS#1 去填充失败：明文被截断");
  return raw.subarray(i);
}

/**
 * 打包 JSEncrypt 的 decrypt：其实做的是 **公钥幂运算**。
 * 服务端用私钥做了裸 RSA（m = c^d mod n），客户端用公钥还原（c^e mod n）。
 * ⚠️ to_bytes((bit_length+7)//8) —— **不补前导零**到固定长度（hex 补到偶数位即等价）。
 */
export function rsaPublicOp(blobB64: string): Uint8Array {
  const jwk = createPublicKey(RSA_PEM).export({ format: "jwk" }) as { n: string; e: string };
  const n = b64uToBigInt(jwk.n);
  const e = b64uToBigInt(jwk.e);
  const ct = BigInt("0x" + Buffer.from(blobB64, "base64").toString("hex"));
  const m = modPow(ct, e, n);
  let hex = m.toString(16);
  if (hex.length % 2 === 1) hex = "0" + hex;
  return pkcs1Unpad(Buffer.from(hex, "hex"));
}

/** 从 sl（RSA 密文）里取出 AES 密钥 cKey */
export function aesKeyFromBlob(blobB64: string): string {
  const plain = Buffer.from(rsaPublicOp(blobB64)).toString("utf8");
  const lr = pyLoads(plain);
  if (!lr.ok) throw new Error("解密结果不是 JSON: " + plain.slice(0, 120));
  const obj = lr.value;
  const key = obj instanceof PyDict ? obj.get("cKey") : null;
  if (!pyTruthy(key)) throw new Error("解密结果里没有 cKey: " + plain.slice(0, 120));
  return pyStr(key);
}

// ── AES ─────────────────────────────────────────────────────────────────

/** 2.js 的 yxyz(data, key)：解出 cKey → AES-128-CBC-PKCS7 加密 → base64 */
export function yxyz(data: string, blobB64: string): string {
  const key = aesKeyFromBlob(blobB64);
  const kb = Buffer.from(key, "utf8");
  if (kb.length !== 16 && kb.length !== 24 && kb.length !== 32) {
    throw new Error("AES key 长度非法: " + kb.length);
  }
  const algo = "aes-" + String(kb.length * 8) + "-cbc";
  const cipher = createCipheriv(algo, kb, Buffer.from(IV, "utf8"));
  const out = Buffer.concat([cipher.update(Buffer.from(data, "utf8")), cipher.final()]);
  return out.toString("base64");
}

/** 把请求参数加密成 secretStr（明文 = json.dumps(params, ensure_ascii=False, separators=(",",":"))） */
export function secretStr(params: PyVal, blobB64: string): string {
  return yxyz(pyDumpsCompact(params), blobB64);
}

// ── 拿密钥包 ────────────────────────────────────────────────────────────

/**
 * 调 appcomm-user 的 has 接口拿「加密密钥包」（等价于 2.js 的 labc(n)）。
 * ⚠️ 这个接口**不需要 cookie**（实测裸调即通）。
 */
export async function fetchEncBlob(
  httpGet: (url: string) => Promise<string>, moduleNo = 6,
): Promise<string> {
  const obj = new PyDict();
  obj.set("module", new PyNum(String(moduleNo)));
  const uid = rsaEncryptB64(pyDumpsCompact(obj));
  const url = KEY_URL_HAS + "?uid=" + encodeURIComponent(uid);
  const raw = await httpGet(url);
  const lr = pyLoads(raw);
  if (!lr.ok) throw new Error("has 接口返回的不是 JSON: " + raw.slice(0, 160));
  const top = lr.value;
  const rt = top instanceof PyDict ? top.get("rt") : null;
  const sl = rt instanceof PyDict ? rt.get("sl") : null;
  if (!pyTruthy(sl)) throw new Error("has 接口没返回 rt.sl: " + raw.slice(0, 160));
  return pyStr(sl);
}

// ── 自检（与「真 2.js 在浏览器里跑出来的结果」逐字节比对）────────────────

export const SELF_TEST_BLOB =
  "KomLn7VDcgvS93cRo1Uu9T71ZdZ4aLssymobN2neRpuiWOI/xV2JrgFuY9GvWIGeXdfUhtPMlsvCz3Jni"
  + "CPfb4lmp/k+/yDva4PVyk/ant6bASs/X1zitVYTZB+QW7Qyx9fgMWBYvfISMfjrHZlnIFrLRqPHh5wlQI"
  + "gEzM4GVik=";
export const SELF_TEST_WANT =
  "xNGL3ZddlbW0wBk3e5z76ShNiwuK2v4sEp6qKanRe5O3ost29eXZQVH7PuXJbJNC0yWkAS2u+76empIbK8ybfw==";

/** ⇒ true = 与浏览器逐字节一致 */
export function selfTest(): boolean {
  const p = new PyDict();
  p.set("courseId", "2102376296069148672");
  p.set("classId", "310569");
  return secretStr(p, SELF_TEST_BLOB) === SELF_TEST_WANT;
}
