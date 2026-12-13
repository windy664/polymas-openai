#!/usr/bin/env node
// tools/gen_rs_gb2312.mjs —— 把 TS 的 GB2312 区位表导出成 Rust 源（7445 条，按区位码升序）。
//
// ⭐ 为什么导出成 Rust 源而不是让 Rust 自己解 GBK：
//   Rust 侧没有 ICU；自解 GBK 仍要一张 7445 条的映射表。直接复用 TS 那张**已对拍过**的表，
//   两边就不可能漂移。`--check` 进 CI，TS 侧表变了而 Rust 没重生成 ⇒ 直接红。
import { readFileSync, writeFileSync } from "node:fs";
import { gbTableDump } from "../src/catalog/gb2312.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../rs/src/catalog/gb2312_table.rs", import.meta.url);

const table = gbTableDump();

function esc(ch) {
  const cp = ch.codePointAt(0);
  return "\\u{" + cp.toString(16) + "}";
}

let chars = "";
const buf = Buffer.alloc(table.length * 2);
table.forEach(([ch, code], i) => {
  chars += esc(ch);
  buf.writeUInt16LE(code, i * 2);
});
const codesB64 = buf.toString("base64");

const body =
  "//! GB2312 区位表（**自动生成，别手改**）：`node tools/gen_rs_gb2312.mjs --write`。\n" +
  "//!\n" +
  "//! 来源 = TS `src/catalog/gb2312.ts` 的 `gbTableDump()`（7445 条，按**区位码升序**）。\n" +
  "//! `CHARS[i]` 的区位码恒为 `CODES[i]`；Rust 侧建 HashMap 反查。\n" +
  "\n" +
  "/// 7445 个字符，按区位码升序。\n" +
  "pub const CHARS: &str = \"" + chars + "\";\n" +
  "\n" +
  "/// 与 [`CHARS`] 一一对应的区位码（u16 little-endian 的 base64）。\n" +
  "// ⚠️ 用 base64 而不是数字数组：rustfmt 会重排数组 ⇒ `--check` 会假红。\n" +
  "pub const CODES_B64: &str = \"" + codesB64 + "\";\n";

if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname + "（" + table.length + " 条）");
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("gb2312_table.rs 与 TS 表不一致（跑 node tools/gen_rs_gb2312.mjs --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  process.stdout.write(body);
}
