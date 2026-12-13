#!/usr/bin/env node
// tools/gen_prompt_switches_vectors.mjs
//
// prompt/switches 层的期望表（由 TS 实现产出）。
//
// 为什么必须从 TS 产：这一层的难点全在「口径不一致」——
//   descCompress 不 lower（"ON" 不算开）、toolNeedHint/toolScaffold 缺省开、
//   toolSchemaRaw 缺省跟随 descCompress 的反面。读代码容易读成「统一写法」，
//   只有让 TS 自己算，才钉得住。
//
// 纪律①：Rust 测试文件不引用 switches.rs 里的任何常量，
//   env 名字与开关取值全从这张表读。
import { writeFileSync, readFileSync } from "node:fs";
import * as sw from "../src/prompt/switches.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_switches_vectors.json", import.meta.url);

// 逐个用例：清空所有 POLYMAS_* 再设一个键，跑完原样恢复。
function snapshot() {
  const m = new Map();
  for (const k of Object.keys(process.env)) {
    if (k.startsWith("POLYMAS_")) m.set(k, process.env[k]);
  }
  return m;
}

function restore(saved) {
  for (const k of Object.keys(process.env)) {
    if (k.startsWith("POLYMAS_") && !saved.has(k)) delete process.env[k];
  }
  for (const [k, v] of saved) process.env[k] = v;
}

function apply(pairs) {
  for (const k of Object.keys(process.env)) {
    if (k.startsWith("POLYMAS_")) delete process.env[k];
  }
  for (const k of Object.keys(pairs)) {
    const v = pairs[k];
    if (v === null || v === undefined) continue;
    process.env[k] = v;
  }
}

function runCase(pairs, fn) {
  const saved = snapshot();
  apply(pairs);
  let value;
  let error = null;
  try {
    value = fn();
  } catch (e) {
    error = e && e.message ? String(e.message) : String(e);
  }
  restore(saved);
  return error === null ? { value: value } : { error: error };
}

// ── 常量 ──────────────────────────────────────────────────────────────
const consts = {
  MAX_TOOLS: sw.MAX_TOOLS,
  UNWRAP_DEPTH: sw.UNWRAP_DEPTH,
  MAX_ENUM_VALUES: sw.MAX_ENUM_VALUES,
  MAX_ENUM_VALUE_CHARS: sw.MAX_ENUM_VALUE_CHARS,
  DEFAULT_DESC_BUDGET: sw.DEFAULT_DESC_BUDGET,
  PROTOCOL_REQUIREMENT: sw.PROTOCOL_REQUIREMENT,
  PROTOCOL_REQUIREMENT_PLAN: sw.PROTOCOL_REQUIREMENT_PLAN,
};

// ── 数值组 ────────────────────────────────────────────────────────────
const INT_INPUTS = [null, "", "0", "-5", "15.9", "1e3", "1_5", " 42 ", "+7", "999999999", "abc", "4.2", "0x10"];
const FLOAT_INPUTS = [null, "", "0", "0.4", "0.75", "1e3", " 0.5 ", "-2.5", "1_5", "abc", "4.2.1", "inf", "NaN"];

const NUM_FNS = [
  { fn: "maxContextChars", env: "POLYMAS_MAX_CONTEXT_CHARS", inputs: INT_INPUTS },
  { fn: "contextHeadRatio", env: "POLYMAS_CONTEXT_HEAD_RATIO", inputs: FLOAT_INPUTS },
  { fn: "maxDescChars", env: "POLYMAS_MAX_DESC_CHARS", inputs: INT_INPUTS },
  { fn: "maxParamsChars", env: "POLYMAS_MAX_PARAMS_CHARS", inputs: INT_INPUTS },
  { fn: "descBudget", env: "POLYMAS_DESC_BUDGET", inputs: INT_INPUTS },
  { fn: "histToolChars", env: "POLYMAS_HIST_TOOL_CHARS", inputs: INT_INPUTS },
  { fn: "histCallArgsChars", env: "POLYMAS_HIST_CALL_ARGS_CHARS", inputs: INT_INPUTS },
  { fn: "toolResultChars", env: "POLYMAS_TOOL_RESULT_CHARS", inputs: INT_INPUTS },
];

const nums = [];
for (const spec of NUM_FNS) {
  for (const input of spec.inputs) {
    const pairs = {};
    pairs[spec.env] = input;
    const r = runCase(pairs, () => sw[spec.fn]());
    const row = { fn: spec.fn, env: spec.env, input: input };
    if ("error" in r) {
      row.error = true;
    } else {
      const v = r.value;
      row.expect = typeof v === "number" && Number.isNaN(v) ? "NaN"
        : typeof v === "number" && !Number.isFinite(v) ? (v > 0 ? "Infinity" : "-Infinity")
        : v;
    }
    nums.push(row);
  }
}

// ── 布尔组（缺省口径逐个不同）────────────────────────────────────────
const BOOL_INPUTS = [null, "", "0", "1", "ON", "on", "On", "true", "TRUE", "yes", "no", "off", "OFF", "false", " 1 ", " head ", "plain", "junk"];

const BOOL_FNS = [
  { fn: "toolFenceOn", env: "POLYMAS_TOOL_FENCE" },
  { fn: "plainFinalOn", env: "POLYMAS_PLAIN_FINAL" },
  { fn: "planAskHintOn", env: "POLYMAS_PLAN_ASK_HINT" },
  { fn: "questRealUserOn", env: "POLYMAS_QUEST_REAL_USER" },
  { fn: "softProtocolOn", env: "POLYMAS_AGENT_SOFT_PROTOCOL" },
  { fn: "toolNeedHintOn", env: "POLYMAS_AGENT_TOOL_HINT" },
  { fn: "toolScaffoldOn", env: "POLYMAS_TOOL_SCAFFOLD" },
  { fn: "descCompressOn", env: "POLYMAS_DESC_COMPRESS" },
  { fn: "toolExampleFakeOn", env: "POLYMAS_TOOL_EXAMPLE_FAKE" },
  { fn: "descKeepTriggerOn", env: "POLYMAS_DESC_KEEP_TRIGGER" },
  { fn: "protoFenceOn", env: "POLYMAS_TOOL_PROTO_FENCE" },
  { fn: "toolOrderHead", env: "POLYMAS_TOOL_ORDER" },
  { fn: "toolBlockAtHead", env: "POLYMAS_TOOL_BLOCK_AT" },
  { fn: "toolWordingPlain", env: "POLYMAS_TOOL_WORDING" },
];

const bools = [];
for (const spec of BOOL_FNS) {
  for (const input of BOOL_INPUTS) {
    const pairs = {};
    pairs[spec.env] = input;
    const r = runCase(pairs, () => sw[spec.fn]());
    bools.push({ fn: spec.fn, env: spec.env, input: input, expect: r.value });
  }
}

// toolSchemaRawOn：缺省跟随 DESC_COMPRESS 的反面 ⇒ 必须两键交叉。
const schemaRaw = [];
for (const raw of [null, "", "0", "1", "ON", "off"]) {
  for (const compress of [null, "", "1", "on", "ON", "0"]) {
    const pairs = {
      POLYMAS_TOOL_SCHEMA_RAW: raw,
      POLYMAS_DESC_COMPRESS: compress,
    };
    const r = runCase(pairs, () => sw.toolSchemaRawOn());
    schemaRaw.push({ raw: raw, compress: compress, expect: r.value });
  }
}

// ── 字符串组 ─────────────────────────────────────────────────────────
const STR_INPUTS = [null, "", "  hi  ", "\u3000全角空格\u3000", "\u00a0nbsp\u00a0", "\ufeffbom", "\u0085nel", "x"];
const strings = [];
for (const input of STR_INPUTS) {
  const r = runCase({ POLYMAS_AGENT_EXTRA_PROMPT: input }, () => sw.extraPrompt());
  strings.push({ fn: "extraPrompt", env: "POLYMAS_AGENT_EXTRA_PROMPT", input: input, expect: r.value });
}

// ── 三态组 ───────────────────────────────────────────────────────────
const TRI_INPUTS = [null, "", "on", "ON", "1", "true", "yes", "ab", "AB", "  Ab  ", "off", "0", "junk"];

const TRI_FNS = [
  { fn: "kimiNativeHistoryModeOf", env: "POLYMAS_KIMI_NATIVE_HISTORY" },
  { fn: "brokenRetryModeOf", env: "POLYMAS_BROKEN_RETRY" },
  { fn: "protoRepairModeOf", env: "POLYMAS_PROTO_REPAIR" },
];

const tris = [];
for (const spec of TRI_FNS) {
  for (const input of TRI_INPUTS) {
    const pairs = {};
    pairs[spec.env] = input;
    const r = runCase(pairs, () => sw[spec.fn](process.env));
    tris.push({ fn: spec.fn, env: spec.env, input: input, mode: r.value });
  }
}

// kimiXtmlTeachOn：缺省 off，只认 on/1/true/yes（不认 ab）。
const xtml = [];
for (const input of TRI_INPUTS) {
  const r = runCase({ POLYMAS_KIMI_XTML_TEACH: input }, () => sw.kimiXtmlTeachOn());
  xtml.push({ input: input, expect: r.value });
}

// ── 臂交替（计数器在 TS 侧是模块级 let，新进程从 0 起）──────────────
const ARM_N = 6;
const armWalks = {};
for (const spec of [
  { name: "kimi", fn: "kimiNativeHistoryArm", env: "POLYMAS_KIMI_NATIVE_HISTORY" },
  { name: "retry", fn: "brokenRetryArm", env: "POLYMAS_BROKEN_RETRY" },
  { name: "repair", fn: "protoRepairArm", env: "POLYMAS_PROTO_REPAIR" },
]) {
  const pairs = {};
  pairs[spec.env] = "ab";
  const saved = snapshot();
  apply(pairs);
  const seq = [];
  for (let i = 0; i < ARM_N; i++) seq.push(sw[spec.fn](process.env));
  restore(saved);
  armWalks[spec.name] = seq;
}

// ── retryMaxFirstMs（JS 的 trim 与 Python 的 strip 交互）─────────────
const RETRY_INPUTS = [
  null, "", "   ", "5000", " 5000 ", "1_000", "0", "-1", "abc",
  "\ufeff5000", "\u00855000", "\ufeff", "\u0085", "5000\u0085", "5000\ufeff",
];
const retry = [];
for (const input of RETRY_INPUTS) {
  const r = runCase({ POLYMAS_RETRY_MAX_FIRST_MS: input }, () =>
    sw.retryMaxFirstMs(process.env),
  );
  retry.push({ input: input, expect: r.value });
}

const doc = {
  note: "prompt/switches 的期望表：由 node 直接 import src/prompt/switches.ts 产出",
  consts: consts,
  nums: nums,
  bools: bools,
  schemaRaw: schemaRaw,
  strings: strings,
  tris: tris,
  xtml: xtml,
  armWalks: armWalks,
  retry: retry,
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
    console.error("prompt_switches 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: nums=" + nums.length + " bools=" + bools.length + " schemaRaw=" + schemaRaw.length +
  " strings=" + strings.length + " tris=" + tris.length + " xtml=" + xtml.length +
  " retry=" + retry.length,
);