#!/usr/bin/env node
// tools/gen_prompt_schema_vectors.mjs
//
// prompt/schema 层的期望表（**由 TS 实现产出**）。
//
// ⚠️ 输入一律是 **JSON 文本**（不是 JSON 对象）：键序是这一层的语义之一，
//    JSON.stringify 会重排整数样式键、serde_json 默认用 BTreeMap ⇒ 都保不住
//    「Python dict 插入序」。表里存文本，Rust 侧用 py_loads 还原（IndexMap 保序）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyLoads, pyDumps } from "../src/protocol/pyjson.ts";
import * as sc from "../src/prompt/schema.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_schema_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
// pyLoads 返回 {ok, value}；表里存文本是为了保住键序（见文件头）。
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("生成器输入不是合法 JSON：" + text(o));
  return r.value;
};

// ── 1) toolFn ──────────────────────────────────────────────────────────
const TOOL_FN = [
  { type: "function", function: { name: "write", parameters: { type: "object" } } },
  { name: "read", parameters: { type: "object", properties: { path: { type: "string" } } } },
  { type: "function", function: null },
  { function: "not-a-dict", name: "flat" },
  [],
  null,
  "str",
  3,
];
const toolFn = TOOL_FN.map((o) => {
  const v = load(o);
  return { input: text(o), expect: pyDumps(sc.toolFn(v)) };
});

// ── 2) declaredToolNames：OpenAI/扁平混排、空名、重名、>64 截断 ─────────
const many = [];
for (let i = 0; i < 70; i++) many.push({ type: "function", function: { name: "t" + i } });
const TOOL_LISTS = [
  TOOL_FN.slice(0, 3),
  [
    { type: "function", function: { name: "write" } },
    { name: "read" },
    { type: "function", function: { name: "write" } },
    { type: "function", function: { name: "" } },
    { type: "function", function: { name: 5 } },
    { type: "function", function: {} },
  ],
  many,
  [],
  null,
  "x",
  { name: "not-a-list" },
];
const declared = TOOL_LISTS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.declaredToolNames(v) };
});

// ── 3) enumSuffix ──────────────────────────────────────────────────────
const ENUMS = [
  { type: "string", enum: ["a", "b", "c"] },
  { enum: [true, false, null, 1, 2.5] },
  { enum: ["a|b"] },
  { enum: ["a<b"] },
  { enum: ["a,b"] },
  { enum: ['a"b'] },
  { enum: ["a'b"] },
  { enum: ["a\nb"] },
  { enum: [""] },
  { enum: ["x".repeat(41)] },
  { enum: ["x".repeat(40)] },
  { enum: ["1", "2", "3", "4", "5", "6", "7", "8"] },
  { enum: ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"] },
  { enum: "not-array" },
  { enum: [] },
  { type: "string" },
  null,
  "str",
  [1, 2],
];
const enumSuffix = ENUMS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.enumSuffix(v) };
});

// ── 4) propType / propTypeDeep ─────────────────────────────────────────
const PROPS = [
  { type: "string" },
  { type: "integer", enum: [1, 2] },
  { type: "array", items: { type: "string" } },
  { type: "array", items: { type: "object" } },
  { type: "array", items: null },
  { type: "array" },
  { type: "array", items: { type: "array", items: { type: "string" } } },
  { properties: { a: { type: "string" } } },
  { items: {} },
  { enum: ["x"] },
  { type: "string", enum: ["a"] },
  { type: "" },
  { type: "" , properties: {} },
  { type: "array", items: { type: "array" } },
  null,
  "str",
  { type: "array", items: { properties: { q: { type: "string" }, opts: { type: "array", items: { type: "string" } } }, required: ["q", 5] } },
  { type: "array", items: { properties: { a: { type: "object" }, b: { type: "array", items: { properties: { c: { type: "string" } }, required: ["c"] } } }, required: ["b", "a"] } },
  { type: "array", items: { properties: {}, required: ["x"] } },
  { type: "array", items: { required: ["x"] } },
];
const propType = PROPS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.propType(v) };
});
const propTypeDeep = PROPS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.propTypeDeep(v) };
});

// ── 5) paramDesc（默认 limit 40）──────────────────────────────────────
const DESCS = [
  { description: "hello world" },
  { description: "a\n b\tc" },
  { description: "x".repeat(41) },
  { description: "x".repeat(40) },
  { description: "   " },
  { description: 5 },
  { description: null },
  { type: "string" },
  null,
  "str",
];
const paramDesc = DESCS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.paramDesc(v) };
});

// ── 6) compactParams（withSemantics 两臂）──────────────────────────────
const PARAMS = [
  { type: "object", properties: { path: { type: "string", description: "The file path" }, n: { type: "integer" } }, required: ["path", "n"] },
  { type: "object", properties: { path: { type: "string", description: "The file path" } }, required: ["path"] },
  { type: "object", properties: { a: { type: "string" }, b: { type: "string" } }, required: ["a", "missing"] },
  { type: "object", properties: { required: { type: "string" } }, required: ["required"] },
  { type: "object", properties: { opts: { type: "array", items: { properties: { x: { type: "string", description: "x desc" } }, required: ["x"] } } }, required: ["opts"] },
  { type: "object", properties: {}, required: [] },
  { type: "object" },
  { properties: { a: { type: "string" } } },
  null,
  "str",
  { type: "object", properties: { a: { type: "string" } }, required: "not-array" },
  { type: "object", properties: { a: { type: "string" }, b: { type: "string" } }, required: [5, "b", null] },
];
const compact = [];
for (const o of PARAMS) {
  const v = load(o);
  for (const sem of [false, true]) {
    compact.push({ input: text(o), withSemantics: sem, expect: sc.compactParams(v, sem) });
  }
}

// ── 7) dumpParamsFallback ──────────────────────────────────────────────
const FALLBACK = [
  null,
  false,
  true,
  0,
  1,
  "",
  "x",
  [],
  [1, 2],
  {},
  { a: 1, b: [true, null] },
];
const fallback = FALLBACK.map((o) => {
  const v = load(o);
  return { input: text(o), expect: sc.dumpParamsFallback(v) };
});

const doc = {
  toolFn: toolFn,
  declared: declared,
  enumSuffix: enumSuffix,
  propType: propType,
  propTypeDeep: propTypeDeep,
  paramDesc: paramDesc,
  compact: compact,
  fallback: fallback,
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
    console.error("prompt_schema 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: toolFn=" + toolFn.length + " declared=" + declared.length +
  " enumSuffix=" + enumSuffix.length + " propType=" + propType.length +
  " propTypeDeep=" + propTypeDeep.length + " paramDesc=" + paramDesc.length +
  " compact=" + compact.length + " fallback=" + fallback.length,
);
