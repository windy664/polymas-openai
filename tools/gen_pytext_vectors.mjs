// tools/gen_pytext_vectors.mjs —— 用 **TS 实现**生成 pytext 的期望表
//
// ⚠️ 字节一律存成**数值数组**（仓库 content check 会拦长不透明串，2026-12-12 踩过两次）。
import { readFileSync, writeFileSync } from "node:fs";
import {
  pyDecodeUtf8Replace,
  pyDecodeUtf8Strict,
  pySplitlines,
  pyUnquote,
  pyB64UrlDecode,
} from "../src/upstream/pytext.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const bytesOf = (s) => Array.from(Buffer.from(s, "utf8"));

const DECODE = [
  ["ascii", bytesOf("hello")],
  ["chinese", bytesOf("中文测试")],
  ["emoji", bytesOf("😀")],
  ["lone-continuation", [0x80, 0x41]],
  ["overlong-c0", [0xc0, 0x80]],
  ["overlong-c1", [0xc1, 0xbf]],
  ["f5-out-of-range", [0xf5, 0x80, 0x80, 0x80]],
  ["surrogate-ed", [0xed, 0xa0, 0x80]],
  ["f4-too-big", [0xf4, 0x90, 0x80, 0x80]],
  ["truncated-2", [0xe4, 0xb8]],
  ["truncated-3", [0xf0, 0x9f]],
  ["bad-continuation-mid", [0xe4, 0x41, 0xb8]],
  ["mixed", [0x61, 0xff, 0x62, 0xe4, 0xb8, 0xad, 0x63]],
  ["empty", []],
].map(([id, bytes]) => {
  const arr = Uint8Array.from(bytes);
  return {
    id,
    bytes,
    replace: pyDecodeUtf8Replace(arr),
    strict: pyDecodeUtf8Strict(arr),
  };
});

const SPLIT = [
  ["lf", "a\nb\n"],
  ["crlf", "a\r\nb\r\n"],
  ["cr", "a\rb"],
  ["vt-ff", "a\u000bb\u000cc"],
  ["file-separators", "a\u001cb\u001dc\u001ed"],
  ["nel", "a\u0085b"],
  ["line-seps", "a\u2028b\u2029c"],
  ["trailing-no-empty", "a\n"],
  ["empty", ""],
  ["only-breaks", "\n\n"],
  ["mixed", "第一行\r\n第二行\n第三行"],
].map(([id, s]) => ({ id, input: s, out: pySplitlines(s) }));

const UNQUOTE = [
  ["utf8", "%E4%B8%AD"],
  ["bad-hex", "%zz"],
  ["lone-percent", "a%"],
  ["ascii-hex", "%41"],
  ["mixed", "%E4%B8%ADabc"],
  ["no-percent", "abc"],
  ["double-percent", "100%25"],
  ["plus-not-space", "a+b"],
  ["non-ascii-passthrough", "中文%41"],
  ["truncated-utf8", "%E4%B8"],
].map(([id, s]) => ({ id, input: s, out: pyUnquote(s) }));

const B64 = [
  ["plain", "aGVsbG8="],
  ["urlsafe", "aGVsbG8td29ybGQ"],
  ["dashes", "_-_-"],
  ["illegal-chars", "aG!Vs*bG8="],
  ["no-padding", "aGk"],
  ["leftover-one", "a"],
  ["empty", ""],
].map(([id, s]) => {
  const out = pyB64UrlDecode(s);
  return { id, input: s, out: out === null ? null : Array.from(out) };
});

const meta = {
  generated_by: "tools/gen_pytext_vectors.mjs",
  decode: DECODE.length,
  split: SPLIT.length,
  unquote: UNQUOTE.length,
  b64: B64.length,
  note: "期望来自 TS 实现；字节存数值数组（长不透明串会被 content check 拦）",
};
const out = { meta, decode: DECODE, split: SPLIT, unquote: UNQUOTE, b64: B64 };

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/pytext_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_pytext_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log("写出 tools/fixtures/pytext_vectors.json（decode " + DECODE.length + " / split " + SPLIT.length + " / unquote " + UNQUOTE.length + " / b64 " + B64.length + "）");
  for (const d of DECODE) console.log("  decode " + d.id + " → " + JSON.stringify(d.replace) + (d.strict === null ? " (strict=null)" : ""));
  for (const b of B64) console.log("  b64 " + b.id + " → " + JSON.stringify(b.out));
} else {
  console.log(JSON.stringify(out.decode.slice(0, 3), null, 1));
}
