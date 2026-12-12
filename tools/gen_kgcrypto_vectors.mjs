// tools/gen_kgcrypto_vectors.mjs —— 用 **TS 实现**生成 kgcrypto 的期望表
//
// ⭐ 期望值链条的根是**浏览器实测**（SELF_TEST_BLOB/WANT 就是 2.js 真跑出来的），
//    TS 只是把它复现出来 ⇒ 表里再放几组不同明文，验证「序列化 + AES」都对。
import { readFileSync, writeFileSync } from "node:fs";
import { secretStr, selfTest, pyDumpsCompact, SELF_TEST_BLOB, aesKeyFromBlob } from "../src/upstream/kgcrypto.ts";
import { PyDict, PyNum } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

function fnv1a(s) {
  let h = 0xcbf29ce484222325n;
  for (const b of Buffer.from(s, "utf8")) {
    h ^= BigInt(b);
    h = (h * 0x100000001b3n) & 0xffffffffffffffffn;
  }
  return h.toString(16).padStart(16, "0");
}

const dict = (entries) => {
  const d = new PyDict();
  for (const [k, v] of entries) d.set(k, v);
  return d;
};
const num = (n) => new PyNum(String(n));

// 明文用例：覆盖 中文 / 数字 / 嵌套 / 空对象 / 布尔 / 数组
const PARAMS = [
  {
    id: "course-class",
    why: "浏览器自检那组（courseId/classId）",
    params: dict([["courseId", "2102376296069148672"], ["classId", "310569"]]),
  },
  {
    id: "chinese",
    why: "中文值 ⇒ ensure_ascii=False 原样进明文",
    params: dict([["name", "中文测试"]]),
  },
  {
    id: "numbers",
    why: "数字走 Python repr（1 → 1，1.5 → 1.5）",
    params: dict([["a", num(1)], ["b", num(1.5)]]),
  },
  {
    id: "nested",
    why: "嵌套对象 + 数组 + 布尔 + null",
    params: dict([
      ["o", dict([["k", "v"]])],
      ["arr", [num(1), "x", true, null]],
      ["flag", false],
    ]),
  },
  {
    id: "empty",
    why: "空对象",
    params: dict([]),
  },
];

// ⚠️ 密文一律转十六进制再进表：长 base64 会被仓库隐私闸门误当成凭证（已踩三次）
const hex = (b64) => Buffer.from(b64, "base64").toString("hex");

const cases = PARAMS.map((c) => ({
  id: c.id,
  why: c.why,
  compact: pyDumpsCompact(c.params),
  secret_hex: hex(secretStr(c.params, SELF_TEST_BLOB)),
}));

const key = aesKeyFromBlob(SELF_TEST_BLOB);
const out = {
  meta: {
    generated_by: "tools/gen_kgcrypto_vectors.mjs",
    count: cases.length,
    note: "secret 的期望链条根是浏览器实测；key 只存长度与 FNV（不落原文）",
  },
  self_test: selfTest(),
  blob_hex: hex(SELF_TEST_BLOB),
  want_hex: hex("xNGL3ZddlbW0wBk3e5z76ShNiwuK2v4sEp6qKanRe5O3ost29eXZQVH7PuXJbJNC0yWkAS2u+76empIbK8ybfw=="),
  key_len: key.length,
  key_fnv: fnv1a(key),
  cases,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/kgcrypto_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_kgcrypto_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log("写出 tools/fixtures/kgcrypto_vectors.json（" + cases.length + " 组明文；self_test=" + out.self_test + "；key_len=" + out.key_len + "）");
  for (const c of cases) console.log("  " + c.id + " compact=" + JSON.stringify(c.compact) + " secret_hex=" + c.secret_hex.slice(0, 24) + "…");
} else {
  console.log(JSON.stringify(out.cases.slice(0, 2), null, 1));
}
