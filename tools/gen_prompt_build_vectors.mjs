#!/usr/bin/env node
// tools/gen_prompt_build_vectors.mjs
//
// prompt/build 层（149 行）的期望表（**由 TS 实现产出**）。
// build 依赖 history / instructions / kimixtml / switches —— 那条链已各自对拍过，
// 这里验的是「装配顺序与拼接字节」。
import { readFileSync, writeFileSync } from "node:fs";
import { pyLoads } from "../src/protocol/pyjson.ts";
import { toolSpecs } from "../src/protocol/tags.ts";
import { buildAgentQuestion, buildPlainQuestion } from "../src/prompt/build.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_build_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};

// 只在用例期间改 env，跑完还原（避免宿主机上的 POLYMAS_* 渗进来）。
function withEnv(env, fn) {
  const saved = new Map();
  for (const k of Object.keys(process.env)) {
    if (k.startsWith("POLYMAS_")) {
      saved.set(k, process.env[k]);
      delete process.env[k];
    }
  }
  for (const [k, v] of Object.entries(env || {})) process.env[k] = v;
  try {
    return fn();
  } finally {
    for (const k of Object.keys(process.env)) {
      if (k.startsWith("POLYMAS_")) delete process.env[k];
    }
    for (const [k, v] of saved) process.env[k] = v;
  }
}

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: {
      command: { type: "string" }, timeout: { type: "number" } },
      required: ["command"] } } },
  { type: "function", function: { name: "write", description: "写文件",
    parameters: { type: "object", properties: {
      path: { type: "string" }, content: { type: "string" } },
      required: ["path", "content"] } } },
];
const ALLOWED = ["shell", "write"];

const HISTORY = [
  { role: "system", content: "系统设定" },
  { role: "user", content: "第一句" },
  { role: "assistant", content: "答", tool_calls: [
    { id: "c1", type: "function", function: { name: "shell", arguments: '{"command":"ls"}' } }] },
  { role: "tool", tool_call_id: "c1", content: "total 0" },
  { role: "user", content: "继续" },
];

// ⚠️ 组合爆炸：期望表进仓库，**env 维度必须裁剪**（19 × 全矩阵 = 9.8 MB）。
//    这里保留「会改变装配顺序/字节」的 6 档，其余开关由各自模块的判据覆盖。
const ENVS = [
  {},
  { POLYMAS_MAX_CONTEXT_CHARS: "40" },
  { POLYMAS_MAX_CONTEXT_CHARS: "junk" },
  { POLYMAS_TOOL_RESULT_CHARS: "3" },
  { POLYMAS_TOOL_BLOCK_AT: "head" },
  { POLYMAS_PLAIN_FINAL: "1", POLYMAS_TOOL_SCAFFOLD: "0" },
];
const ENV_EXTRA_CASES = [
  { POLYMAS_CONTEXT_HEAD_RATIO: "0" },
  { POLYMAS_HIST_TOOL_CHARS: "4" },
  { POLYMAS_HIST_CALL_ARGS_CHARS: "5" },
  { POLYMAS_QUEST_REAL_USER: "1" },
  { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "900" },
  { POLYMAS_TOOL_ORDER: "head" },
  { POLYMAS_TOOL_SCHEMA_RAW: "1" },
  { POLYMAS_AGENT_EXTRA_PROMPT: "额外提示" },
];

// ── 1) buildPlainQuestion ──────────────────────────────────────────────
const PLAIN_MSGS = [
  { label: "空", messages: [] },
  { label: "单 user", messages: [{ role: "user", content: "问" }] },
  { label: "多轮", messages: HISTORY },
  { label: "非数组", messages: "x" },
  { label: "system + 问", messages: [
    { role: "system", content: "系统" }, { role: "user", content: "问" }] },
];
const plain = [];
for (const env of ENVS) {
  for (const c of PLAIN_MSGS) {
    for (const opt of [
      { forwardSystem: false, noHistory: false },
      { forwardSystem: true, noHistory: false },
      { forwardSystem: false, noHistory: true },
      { forwardSystem: true, noHistory: true },
    ]) {
      let v;
      try {
        const out = withEnv(env, () => buildPlainQuestion(
          load(c.messages), "任务Q", opt.forwardSystem, opt.noHistory));
        v = { ok: true, expect: out };
      } catch (e) {
        v = { ok: false, expect: null };
      }
      plain.push({ env, label: c.label, messages: text(c.messages), ...opt, ...v });
    }
  }
}

// ── 2) buildAgentQuestion ──────────────────────────────────────────────
const AGENT_MSGS = [
  { label: "空", messages: [] },
  { label: "单 user", messages: [{ role: "user", content: "问" }] },
  { label: "多轮", messages: HISTORY },
  { label: "末尾 tool", messages: [
    { role: "user", content: "问" },
    { role: "assistant", content: "", tool_calls: [
      { id: "a", function: { name: "shell", arguments: "{}" } }] },
    { role: "tool", tool_call_id: "a", content: "输出" },
  ] },
  { label: "非数组", messages: "x" },
];
const AGENT_TOOLSETS = [
  { label: "无工具", tools: [] },
  { label: "两工具", tools: TOOLS },
  { label: "null 工具", tools: null },
];
const AGENT_OPTS = [
  { label: "默认", opts: { kimiNativeHistory: false } },
  { label: "原生历史", opts: { kimiNativeHistory: true } },
  { label: "原生历史+清历史", opts: { kimiNativeHistory: true, noHistory: true } },
];
// 家族由 opt 决定：原生历史 ⇒ kimi；默认 ⇒ 空家族；另补 deepseek（DSML 历史）。
const AGENT_OPTS2 = [
  { label: "默认", opts: { kimiNativeHistory: false }, family: "" },
  { label: "原生历史", opts: { kimiNativeHistory: true }, family: "kimi" },
  { label: "原生历史+清历史", opts: { kimiNativeHistory: true, noHistory: true }, family: "kimi" },
];

function runAgent(env, msgs, ts, op, opt2) {
  const diag = {};
  const toolsV = load(ts.tools);
  let v;
  try {
    const out = withEnv(env, () => buildAgentQuestion(
      load(msgs.messages), toolsV, "任务Q", opt2.forwardSystem,
      opt2.envExtra, op.family,
      { ...op.opts, allowed: ALLOWED, specs: toolSpecs(toolsV), diag }));
    v = { ok: true, expect: out, diag: JSON.stringify(diag) };
  } catch (e) {
    v = { ok: false, expect: null, diag: JSON.stringify(diag) };
  }
  return {
    env, label: msgs.label, messages: text(msgs.messages),
    tools: ts.label, toolsV: text(ts.tools),
    opt: op.label, kimiNativeHistory: !!op.opts.kimiNativeHistory,
    noHistory: !!op.opts.noHistory, family: op.family,
    forwardSystem: opt2.forwardSystem, envExtra: opt2.envExtra, ...v,
  };
}

const agent = [];
for (const env of [...ENVS, ...ENV_EXTRA_CASES]) {
  for (const msgs of AGENT_MSGS) {
    for (const ts of AGENT_TOOLSETS) {
      for (const op of AGENT_OPTS2) {
        for (const opt2 of [
          { forwardSystem: false, envExtra: "" },
          { forwardSystem: true, envExtra: "" },
        ]) {
          // ⚠️ envExtra 只在一个小切片里测（否则 fixture 再涨一倍）
          if (env === ENVS[0] && msgs === AGENT_MSGS[2] && ts === AGENT_TOOLSETS[1]
              && op === AGENT_OPTS2[0]) {
            agent.push(runAgent(env, msgs, ts, op, { forwardSystem: false, envExtra: "环境事实" }));
          }
          agent.push(runAgent(env, msgs, ts, op, opt2));
        }
      }
    }
  }
}
// 补「会触发回落 / 截断」的历史（矩阵里不放，避免 fixture 翻倍）
const EXTRA_MSGS = [
  { label: "未知角色", messages: [
    { role: "user", content: "问" }, { role: "nope", content: "x" }] },
  { label: "system 带 tools", messages: [
    { role: "system", content: "x", tools: [1] }, { role: "user", content: "问" }] },
  { label: "末尾 function", messages: [
    { role: "user", content: "问" },
    { role: "assistant", content: "", tool_calls: [
      { id: "a", function: { name: "shell", arguments: "{}" } }] },
    { role: "function", content: "旧式工具返回" },
  ] },
  { label: "超长 tool 返回", messages: [
    { role: "user", content: "问" },
    { role: "assistant", content: "", tool_calls: [
      { id: "a", function: { name: "shell", arguments: "{}" } }] },
    { role: "tool", tool_call_id: "a", content: "0123456789" },
  ] },
];
for (const env of [{}, { POLYMAS_TOOL_RESULT_CHARS: "3" }]) {
  for (const msgs of EXTRA_MSGS) {
    for (const op of [AGENT_OPTS2[0], AGENT_OPTS2[1]]) {
      agent.push(runAgent(env, msgs, AGENT_TOOLSETS[1], op,
        { forwardSystem: false, envExtra: "" }));
    }
  }
}

// 补 deepseek（历史调用应该走 DSML 调用块）
for (const msgs of AGENT_MSGS) {
  for (const ts of AGENT_TOOLSETS) {
    agent.push(runAgent({}, msgs, ts,
      { label: "deepseek", opts: { kimiNativeHistory: false }, family: "deepseek" },
      { forwardSystem: false, envExtra: "" }));
  }
}

const doc = { tools: text(TOOLS), allowed: ALLOWED, plain, agent };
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
    console.error("prompt_build 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: plain=" + plain.length + " agent=" + agent.length,
);
