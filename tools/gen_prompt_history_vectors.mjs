#!/usr/bin/env node
// tools/gen_prompt_history_vectors.mjs
//
// prompt/history 层（286 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyLoads } from "../src/protocol/pyjson.ts";
import * as h from "../src/prompt/history.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_history_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};

const ALL_ENV = [
  "POLYMAS_MAX_CONTEXT_CHARS", "POLYMAS_CONTEXT_HEAD_RATIO",
  "POLYMAS_HIST_TOOL_CHARS", "POLYMAS_HIST_CALL_ARGS_CHARS",
  "POLYMAS_TOOL_RESULT_CHARS", "POLYMAS_QUEST_REAL_USER",
];
function withEnv(env, fn) {
  for (const k of ALL_ENV) delete process.env[k];
  for (const [k, v] of Object.entries(env || {})) process.env[k] = v;
  try {
    return fn();
  } finally {
    for (const k of ALL_ENV) delete process.env[k];
  }
}

// ── 1) textOf ──────────────────────────────────────────────────────────
const TEXT_INPUTS = [
  { role: "user", content: "  hi  " },
  { role: "user", content: "" },
  { role: "user", content: null },
  { role: "user", content: 5 },
  { role: "user" },
  { role: "user", content: [{ type: "text", text: "甲" }, { type: "text", text: "乙" }] },
  { role: "user", content: [{ type: "text", text: "甲" }, { type: "image_url" }, { text: "乙" }] },
  { role: "user", content: ["notdict"] },
  { role: "user", content: [{ noText: 1 }] },
  "not a dict",
];
const textOf = TEXT_INPUTS.map((o) => {
  try {
    return { input: text(o), ok: true, expect: h.textOf(load(o)) };
  } catch (e) {
    return { input: text(o), ok: false, expect: null };
  }
});

// ── 2) toolCallSummary ─────────────────────────────────────────────────
const CALL_INPUTS = [
  "not a dict",
  { role: "assistant" },
  { role: "assistant", tool_calls: [] },
  { role: "assistant", tool_calls: "x" },
  { role: "assistant", tool_calls: [5] },
  { role: "assistant", tool_calls: [{ function: 5 }] },
  { role: "assistant", tool_calls: [{ function: { name: "", arguments: "" } }] },
  { role: "assistant", tool_calls: [{ function: { name: "read", arguments: '{"a": 1}' } }] },
  { role: "assistant", tool_calls: [
    { function: { name: "a", arguments: "11111" } },
    { function: { name: "b", arguments: "22" } },
    { function: { name: "c", arguments: 5 } },
  ] },
];
const CALLCAPS = [null, "0", "3"];
const toolCallSummary = [];
for (const cap of CALLCAPS) {
  for (const o of CALL_INPUTS) {
    const env = cap === null ? {} : { POLYMAS_HIST_CALL_ARGS_CHARS: cap };
    const v = withEnv(env, () => {
      try {
        return { ok: true, expect: h.toolCallSummary(load(o)) };
      } catch (e) {
        return { ok: false, expect: null };
      }
    });
    toolCallSummary.push({ env: env, input: text(o), ...v });
  }
}

// ── 3) clipHistory ─────────────────────────────────────────────────────
const CLIP_PARTS = [
  [],
  ["a"],
  ["aaa", "bbb", "ccc"],
  ["甲".repeat(10), "乙".repeat(10), "丙".repeat(10)],
  ["x".repeat(50), "y".repeat(50)],
];
const CLIP_LIMITS = [0, -1, 1, 5, 7, 100, 1000];
const CLIP_RATIOS = [null, 0, 0.5, 1];
const clip = [];
for (const parts of CLIP_PARTS) {
  for (const limit of CLIP_LIMITS) {
    for (const ratio of CLIP_RATIOS) {
      const env = ratio === null ? {} : { POLYMAS_CONTEXT_HEAD_RATIO: String(ratio) };
      const r = withEnv(env, () => h.clipHistory(parts, limit, ratio === null ? undefined : ratio));
      clip.push({
        env,
        parts: parts,
        limit,
        ratio,
        expect: { head: r[0], tail: r[1], omitted: r[2] },
      });
    }
  }
}
// 缺省 ratio 走 env
for (const raw of ["0.2", "0.8", "junk"]) {
  const so = ["aaa", "bbb", "ccc", "ddd"];
  let v;
  try {
    const r = withEnv({ POLYMAS_CONTEXT_HEAD_RATIO: raw }, () => h.clipHistory(so, 6));
    v = { ok: true, expect: { head: r[0], tail: r[1], omitted: r[2] } };
  } catch (e) {
    v = { ok: false, expect: null };
  }
  clip.push({ env: { POLYMAS_CONTEXT_HEAD_RATIO: raw }, parts: so, limit: 6, ratio: null, ...v });
}

// ── 4) isToolishUserText ───────────────────────────────────────────────
const TOOLISH = [
  "",
  "hello",
  "  <background-result>x",
  "  <conversation-checkpoint>",
  "<background-result",
  "x".repeat(70) + "<background-result>",
  "pre<background-result>x",
  "  pre<conversation-checkpoint>x",
  "<background-result>".padStart(60, " "),
  "<BACKGROUND-RESULT>",
];
const toolish = TOOLISH.map((s) => ({ input: s, expect: h.isToolishUserText(s) }));

// ── 5) pickQuest ───────────────────────────────────────────────────────
const PICK_CASES = [
  { label: "空", messages: [] },
  { label: "非数组", messages: "x" },
  { label: "无 user", messages: [{ role: "assistant", content: "a" }] },
  { label: "单 user", messages: [{ role: "user", content: "问" }] },
  { label: "空 user 跳过", messages: [{ role: "user", content: "  " }, { role: "user", content: "问" }] },
  { label: "取最后一个", messages: [
    { role: "user", content: "1" }, { role: "assistant", content: "a" }, { role: "user", content: "2" }] },
  { label: "工具型 user", messages: [
    { role: "user", content: "问" }, { role: "user", content: "<background-result>x" }] },
  { label: "工具型 user 全是", messages: [
    { role: "user", content: "<background-result>x" }] },
  { label: "最后一条 user 为空", messages: [
    { role: "user", content: "问" }, { role: "user", content: "  " }] },
  { label: "非 dict 消息", messages: ["x", { role: "user", content: "问" }] },
];
const pickEnvs = [null, "1"];
const pickQuest = [];
for (const flag of pickEnvs) {
  for (const c of PICK_CASES) {
    const env = flag === null ? {} : { POLYMAS_QUEST_REAL_USER: flag };
    const r = withEnv(env, () => h.pickQuest(load(c.messages), "FB"));
    pickQuest.push({ env, label: c.label, messages: text(c.messages), fallback: "FB", expect: r });
  }
}

// ── 6) renderHistoryParts ──────────────────────────────────────────────
const RENDER_CASES = [
  { label: "空", messages: [] },
  { label: "跳过 lastUser", messages: [{ role: "user", content: "问" }], lastUser: 0 },
  { label: "普通四种角色", messages: [
    { role: "user", content: "问" },
    { role: "assistant", content: "答" },
    { role: "tool", content: "结果" },
    { role: "function", content: "旧结果" },
  ], lastUser: -1 },
  { label: "system 不转发", messages: [
    { role: "system", content: "系统" }, { role: "developer", content: "开发" }, { role: "user", content: "问" }],
    lastUser: -1, forwardSystem: false },
  { label: "system 转发", messages: [
    { role: "system", content: "系统" }, { role: "developer", content: "开发" }],
    lastUser: -1, forwardSystem: true },
  { label: "未知角色", messages: [{ role: "weird", content: "x" }], lastUser: -1 },
  { label: "非 dict 抛错", messages: ["x"], lastUser: -1 },
  { label: "assistant 只有 tool_calls", messages: [
    { role: "assistant", content: "", tool_calls: [
      { function: { name: "read", arguments: '{"p":"x"}' } }] }], lastUser: -1 },
  { label: "assistant 正文 + tool_calls", messages: [
    { role: "assistant", content: "我来", tool_calls: [
      { function: { name: "read", arguments: '{"p":"x"}' } }] }], lastUser: -1 },
  { label: "工具型 user 标成工具结果", messages: [
    { role: "user", content: "<background-result>x" }], lastUser: -1 },
  { label: "工具结果超长截断", messages: [
    { role: "tool", content: "1".repeat(20) }], lastUser: -1 },
  { label: "DSML 缺工具名退回散文", messages: [
    { role: "assistant", content: "", tool_calls: [
      { function: { name: "", arguments: '{"a":1}' } }] }], lastUser: -1 },
  { label: "DSML 非字符串参数", messages: [
    { role: "assistant", content: "", tool_calls: [
      { function: { name: "shell", arguments: '{"n":5,"s":"x"}' } }] }], lastUser: -1 },
  { label: "DSML 非法参数退回散文", messages: [
    { role: "assistant", content: "", tool_calls: [
      { function: { name: "shell", arguments: "not json" } }] }], lastUser: -1 },
  { label: "DSML 空参数对象", messages: [
    { role: "assistant", content: "", tool_calls: [
      { function: { name: "shell", arguments: "{}" } }] }], lastUser: -1 },
];
const renderHistoryParts = [];
for (const flag of [null, "1"]) {
  for (const cap of [null, "0", "5"]) {
    for (const fmt of ["prose", "dsml"]) {
      for (const c of RENDER_CASES) {
        const env = {};
        if (flag !== null) env.POLYMAS_QUEST_REAL_USER = flag;
        if (cap !== null) env.POLYMAS_HIST_TOOL_CHARS = cap;
        let v;
        try {
          const r = withEnv(env, () => h.renderHistoryParts(
            load(c.messages), c.lastUser, c.forwardSystem ?? false, fmt));
          v = { ok: true, expect: r };
        } catch (e) {
          v = { ok: false, expect: null };
        }
        renderHistoryParts.push({
          env, label: c.label, messages: text(c.messages),
          lastUser: c.lastUser ?? -1, forwardSystem: c.forwardSystem ?? false, fmt, ...v,
        });
      }
    }
  }
}

// ── 7) formatEnvFacts ──────────────────────────────────────────────────
const FACT_CASES = [
  { facts: [], extra: "" },
  { facts: [], extra: "顺手一行" },
  { facts: [["Working directory", "/w"]], extra: "" },
  { facts: [["Primary working directory", "/p"]], extra: "" },
  { facts: [["Platform", "linux"]], extra: "" },
  { facts: [["Is directory a git repo", "yes"]], extra: "" },
  {
    facts: [
      ["Working directory", "/w"], ["Platform", "linux"],
      ["Is directory a git repo", ""], ["Prefer /tmp", "1"],
      ["Prefer other", "2"], ["Model", "x"],
    ],
    extra: "额外",
  },
  { facts: [["Model", "x"]], extra: "" },
];
const formatEnvFacts = FACT_CASES.map((c) => ({
  facts: text(c.facts),
  extra: c.extra,
  expect: h.formatEnvFacts(new Map(c.facts), c.extra),
}));

const doc = {
  textOf,
  toolCallSummary,
  clip,
  toolish,
  pickQuest,
  renderHistoryParts,
  formatEnvFacts,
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
    console.error("prompt_history 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: textOf=" + textOf.length + " toolCallSummary=" + toolCallSummary.length +
  " clip=" + clip.length + " toolish=" + toolish.length +
  " pickQuest=" + pickQuest.length + " renderHistoryParts=" + renderHistoryParts.length +
  " formatEnvFacts=" + formatEnvFacts.length,
);
