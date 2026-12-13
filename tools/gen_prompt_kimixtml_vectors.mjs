#!/usr/bin/env node
// tools/gen_prompt_kimixtml_vectors.mjs
//
// prompt/kimixtml 层（第一刀：模板常量 + 基础装配）的期望表（**由 TS 实现产出**）。
//
// 这一层是 Kimi K3 官方 encoding_k3.py 的逐条复刻：标签/属性转义/json.dumps 口径
// 差一个字节上游就不认。直接 import 生产在跑的 src/prompt/kimixtml.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import { pyLoads } from "../src/protocol/pyjson.ts";
import * as k from "../src/prompt/kimixtml.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_kimixtml_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};

// ── 1) deepSortValue / jsonCompact ─────────────────────────────────────
const VALUES = [
  null,
  true,
  false,
  0,
  1,
  -3,
  1.5,
  "",
  "hi",
  "必 须",
  "a&b\"c",
  [],
  [3, 1, 2],
  { b: 1, a: 2 },
  { z: { y: 2, x: 1 }, a: [{ d: 4, c: 3 }] },
  { "10": 1, "2": 2, "1": 3 },
  ["🙂", { "😀": 1, "a": 2 }],
];
const jsonCompact = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.jsonCompact(v) };
});
const deepSort = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.jsonCompact(k.deepSortValue(v)) };
});

// ── 2) renderToolDeclare ───────────────────────────────────────────────
const TOOLS = [
  [],
  null,
  "x",
  [{ type: "function", function: { name: "read", parameters: { b: { type: "string" }, a: { type: "integer" } } } }],
  [
    { type: "function", function: { name: "z", parameters: {} } },
    { type: "function", function: { name: "a", parameters: { required: [], properties: {} } } },
  ],
  [{ "必 须": "🙂", a: [3, 1] }],
];
const toolDeclare = TOOLS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.renderToolDeclare(v) };
});

// ── 3) escapeAttrValue / openTag / closeTag ────────────────────────────
const ESC = ["", "abc", "a&b", 'a"b', "a&b\"c", "<>&\"'", "必须"];
const escape = ESC.map((s) => ({ input: s, expect: k.escapeAttrValue(s) }));

const OPEN_TAGS = [
  { tag: "message", attrs: [] },
  { tag: "message", attrs: [["role", "user"]] },
  { tag: "message", attrs: [["role", "assistant"], ["x", 'a&"b']] },
  { tag: "", attrs: [["k", "v"]] },
];
const openTags = OPEN_TAGS.map((c) => ({
  tag: c.tag,
  attrs: c.attrs,
  expect: k.openTag(c.tag, c.attrs),
}));
const closeTags = ["message", "think", "", "tools"].map((t) => ({ tag: t, expect: k.closeTag(t) }));

// ── 4) messageBlock / kimiSystemNote ───────────────────────────────────
const BLOCKS = [
  { attrs: [], body: "" },
  { attrs: [["role", "user"]], body: "hello" },
  { attrs: [["role", "system"], ["type", "tool-declare"]], body: "x" },
  { attrs: [["role", "tool"], ["tool", 'a&"b'], ["index", "2"]], body: "内容" },
];
const blocks = BLOCKS.map((c) => ({
  attrs: c.attrs,
  body: c.body,
  expect: k.messageBlock(c.attrs, c.body),
}));
const notes = ["", "省略", "[…中间省略 12 字…]"].map((s) => ({ input: s, expect: k.kimiSystemNote(s) }));

// ── 5) xtmlType / xtmlValue ────────────────────────────────────────────
const xtmlType = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.xtmlType(v) };
});
const xtmlValue = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.xtmlValue(v) };
});

const doc = {
  consts: {
    XTML_OPEN: k.XTML_OPEN,
    XTML_CLOSE: k.XTML_CLOSE,
    XTML_SEP: k.XTML_SEP,
    XTML_EOM: k.XTML_EOM,
  },
  jsonCompact: jsonCompact,
  deepSort: deepSort,
  toolDeclare: toolDeclare,
  escape: escape,
  openTags: openTags,
  closeTags: closeTags,
  blocks: blocks,
  notes: notes,
  xtmlType: xtmlType,
  xtmlValue: xtmlValue,
};

const body = JSON.stringify(doc, null, 2) + "\n";

if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("prompt_kimixtml 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: jsonCompact=" + jsonCompact.length + " deepSort=" + deepSort.length +
  " toolDeclare=" + toolDeclare.length + " escape=" + escape.length +
  " openTags=" + openTags.length + " closeTags=" + closeTags.length +
  " blocks=" + blocks.length + " notes=" + notes.length +
  " xtmlType=" + xtmlType.length + " xtmlValue=" + xtmlValue.length,
);
