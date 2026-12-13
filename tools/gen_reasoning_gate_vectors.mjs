#!/usr/bin/env node
// tools/gen_reasoning_gate_vectors.mjs
//
// reasoning/gate 层（186 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as g from "../src/reasoning/gate.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/reasoning_gate_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const dumps = (v) => pyDumps(load(v));

// ── maxReasoningChars（读 process.env）──────────────────────────────
const maxCases = [null, "", "0", "5", " 7 ", "x", "-3", "1_0", "\uFEFF7"];
const maxReasoning = maxCases.map((raw) => {
  if (raw === null) delete process.env.POLYMAS_MAX_REASONING_CHARS;
  else process.env.POLYMAS_MAX_REASONING_CHARS = raw;
  const expect = g.maxReasoningChars();
  delete process.env.POLYMAS_MAX_REASONING_CHARS;
  return { input: raw, expect };
});

// ── stripReasoningDrafts ────────────────────────────────────────────
const DRAFTS = [
  "",
  "hello",
  '<tool name="read">x</tool>',
  'a<tool name="read">x</tool>b',
  'a<tool name="read">x</tool>b<tool name="w">y</tool>c',
  '<TOOL name="r">x</TOOL>',
  '<tool name="read">unclosed',
  'a<tool name="r">unclosed',
  '<tool name="r">x</tool >y',
  'a<tools>x</tools>b',
  '<toy>x</toy>',
  "中文<tool>x</tool>尾巴",
];
const strip = DRAFTS.map((s) => {
  const r = g.stripReasoningDrafts(s);
  return { input: s, out: r.out, n: r.n };
});

// ── sanitizeReasoning ───────────────────────────────────────────────
const SAN = [
  ["", null], ["  hi  ", null], ["  hi  ", 0], ["abcdef", 3], ["abc", 3], ["abcdef", 100],
  ['a<tool>x</tool>b', null], ["  中文  ", 1], ["x".repeat(10), 5],
];
const sanitize = SAN.map(([s, cap]) => {
  const info = {};
  const out = g.sanitizeReasoning(s, cap === null ? undefined : cap, info);
  return { input: s, cap, out, info: pyDumps(load(info)) };
});

// ── ReasoningGate 序列 ─────────────────────────────────────────────
const GATE_CASES = [
  { cap: null, ops: [] },
  { cap: null, ops: [["feed", "hi"]] },
  { cap: null, ops: [["flush"]] },
  { cap: null, ops: [["feed", "x".repeat(40)], ["flush"]] },
  { cap: null, ops: [["feed", "x".repeat(32)], ["flush"]] },
  { cap: null, ops: [["feed", 'a<tool name="r">'], ["feed", "x</tool>b"], ["flush"]] },
  { cap: null, ops: [["feed", 'a<tool name="r">x'], ["flush"]] },
  { cap: null, ops: [["feed", "é".repeat(40)], ["flush"]] },
  { cap: 5, ops: [["feed", "abcdefghij"], ["flush"]] },
  { cap: 0, ops: [["feed", "abcdefghij"], ["flush"]] },
  { cap: 100, ops: [["feed", "x".repeat(40)], ["flush"]] },
  { cap: null, ops: [["feed", 'a<tool name="r">x</tool>b'], ["feed", "y".repeat(40)], ["flush"]] },
  { cap: null, ops: [["feed", ""], ["flush"]] },
];
const gate = GATE_CASES.map((c) => {
  const obj = new g.ReasoningGate(c.cap === null ? undefined : c.cap);
  const ops = c.ops.map(([kind, arg]) => {
    if (kind === "feed") return { op: "feed", arg, out: obj.feed(arg) };
    return { op: "flush", out: obj.flush() };
  });
  const total = c.ops.length ? 99 : null;
  return {
    cap: c.cap, ops,
    state: { buf: obj.buf, sent: obj.sent, cut: obj.cut, drafts: obj.drafts,
      pending: obj.pending },
    cutInfo: obj.cutInfo(total),
  };
});

// ── toolCallsOf ─────────────────────────────────────────────────────
const CALLS = [[], [["read", '{"p":"x"}']], [["a", "1"], ["b", "2"]],
  [["name with space", "{}"]]];
const toolCalls = CALLS.map((calls) => {
  const stamp = calls.length > 1 ? "S" : "";
  const out = g.toolCallsOf(calls, stamp).map((d) => pyDumps(d));
  return { calls, stamp, expect: out };
});

const doc = { maxReasoning, strip, sanitize, gate, toolCalls };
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
    console.error("reasoning_gate 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("max=" + maxReasoning.length + " strip=" + strip.length +
  " sanitize=" + sanitize.length + " gate=" + gate.length + " calls=" + toolCalls.length);
