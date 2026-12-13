#!/usr/bin/env node
// tools/gen_prompt_kimixtml_vectors.mjs
//
// prompt/kimixtml 层（第一刀：模板常量 + 基础装配）的期望表（**由 TS 实现产出**）。
//
// 这一层是 Kimi K3 官方 encoding_k3.py 的逐条复刻：标签/属性转义/json.dumps 口径
// 差一个字节上游就不认。直接 import 生产在跑的 src/prompt/kimixtml.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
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

// ── 6) parseArgumentsObject ────────────────────────────────────────────
const PARSE_INPUTS = [
  "{}",
  '{ "a" : 1 , "b" : "x" }',
  '{"a":1,"b":"x","c":true,"d":null,"e":[1,2],"f":{"x":1}}',
  '{"a":1e2,"b":-0,"c":1.50,"d":-Infinity,"e":NaN}',
  '{"a": [1, 2] ,"b": {"y": 2}}',
  '{"s":"line\\nquote\\"slash\\\\tab\\t"}',
  '{"u":"\\u4e2d\\u6587"}',
  '{"emoji":"\\ud83d\\ude00"}',
  '{"dup":1,"dup":2}',
  '{"a":1} trailing ignored',
  '{"a":1,"b":2}',
  "[]",
  '"x"',
  "",
  "{",
  '{"a" 1}',
  "{a:1}",
  '{"a":1,}',
  '{"a":}',
  '{"a":01}',
  '{"a":1.}',
  '{"a":.5}',
  '{"a":"unterminated}',
  '{"a":"bad \\q escape"}',
  '{"a":"\\u12"}',
];
const parse = PARSE_INPUTS.map((s) => {
  try {
    return { input: s, ok: true, args: k.parseArgumentsObject(s).map((t) => [t[0], t[1], t[2]]) };
  } catch (e) {
    return { input: s, ok: false, args: null };
  }
});

// ── 7) normalizeToolArguments ──────────────────────────────────────────
const NORM_INPUTS = [
  null,
  {},
  { a: 1, b: "x", c: true, d: null, e: [1, 2], f: { x: 1 } },
  "",
  "not json",
  "[1]",
  '{"a":1,"b":"x"}',
  '{"a":1} trailing',
  5,
  [1],
  true,
];
const norm = NORM_INPUTS.map((o) => {
  const v = load(o);
  try {
    const r = k.normalizeToolArguments(v);
    return { input: text(o), ok: true, args: r.args.map((t) => [t[0], t[1], t[2]]), jsonBlock: r.jsonBlock };
  } catch (e) {
    return { input: text(o), ok: false, args: null, jsonBlock: null };
  }
});

// ── 8) toolCallIdIndex / normalizeToolResultMessages ───────────────────
const IDX_INPUTS = [
  null,
  [],
  "x",
  [null, 5, "s"],
  [{ id: "a" }],
  [{ id: "a" }, { id: "b" }],
  [{ id: "a" }, { id: "a" }],
  [{ id: null }, { id: "a" }],
  [{}, { id: "a" }],
  [{ id: "a", function: { name: "read" } }],
  [{ id: "a", name: "flat" }],
  [{ id: "a", function: {} }],
];
const idIndex = IDX_INPUTS.map((o) => {
  const v = load(o);
  const m = k.toolCallIdIndex(v);
  const entries = Array.from(m.entries()).map(([k, v]) => [k, [v[0], v[1]]]);
  return { input: text(o), expect: entries };
});

const msgs = (...xs) => xs;
const REORDER = [
  { label: "空", input: [] },
  { label: "普通消息", input: [{ role: "user", content: "hi" }] },
  { label: "非 dict", input: ["x", 5, null] },
  {
    label: "顺序正确",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }, { id: "b", function: { name: "write" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "tool", tool_call_id: "b", content: "2" },
    ),
  },
  {
    label: "乱序重排",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }, { id: "b", function: { name: "write" } }] },
      { role: "tool", tool_call_id: "b", content: "2" },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "匹配不全整段不动",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "tool", tool_call_id: "zzz", content: "2" },
    ),
  },
  {
    label: "id 回退 + name 对齐",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", id: "a", content: "1", name: "old" },
      { role: "tool", id: "a", content: "2" },
    ),
  },
  {
    label: "tool_call_id 存在但为 null",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", tool_call_id: null, id: "a", content: "1" },
    ),
  },
  {
    label: "重复 id 取首次",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "first" } }, { id: "a", function: { name: "second" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "assistant 重设索引",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "one" } }] },
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "two" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "无 tool_calls 的 assistant",
    input: msgs({ role: "assistant", tool_calls: [] }, { role: "tool", tool_call_id: "a", content: "1" }),
  },
];
const reorder = REORDER.map((c) => {
  const v = load(c.input);
  const r = k.normalizeToolResultMessages(v);
  return { label: c.label, input: text(c.input), expect: { msgs: r.msgs.map((m) => pyDumps(m)), aligned: r.aligned } };
});

// ── 9) renderToolsBlock ────────────────────────────────────────────────
const RENDER_CALLS = [
  [],
  [{ name: "read", args: { path: "/tmp/x" } }],
  [{ name: "write", args: '{"path":"x","content":"y"}' }],
  [{ name: "a", args: null }, { name: "b", args: "" }],
  [{ name: "bad", args: "not json" }],
  [{ name: "n", args: { n: 1.5, b: true, z: null, l: [1, 2] } }],
];
const toolsBlock = RENDER_CALLS.map((calls) => {
  const pyval = (x) => (typeof x === "string" ? x : load(x));
  try {
    const expect = k.renderToolsBlock(calls.map((c) => ({ name: c.name, args: pyval(c.args) })));
    return { calls: text(calls), ok: true, expect };
  } catch (e) {
    return { calls: text(calls), ok: false, expect: null };
  }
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
  parse: parse,
  norm: norm,
  idIndex: idIndex,
  reorder: reorder,
  toolsBlock: toolsBlock,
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
