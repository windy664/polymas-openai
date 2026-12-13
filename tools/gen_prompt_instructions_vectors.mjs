#!/usr/bin/env node
// tools/gen_prompt_instructions_vectors.mjs
//
// prompt/instructions 层的期望表（**由 TS 实现产出**）。
//
// 这一层是「一堆开关拼一段提示词」：每个开关都改变整段文本的措辞与顺序，
// 读代码拼期望必然漏（head/tail、scaffold、soft、plain、example、planAsk、
// raw schema、compress、家族骨架、extra prompt…）。
// ⇒ 直接 import 生产在跑的 src/prompt/instructions.ts，每个 env 组合真跑一遍。
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as ins from "../src/prompt/instructions.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_instructions_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("生成器输入不是合法 JSON：" + text(o));
  return r.value;
};

// 本层会读的所有 env 键（每个 case 前先清空，避免串味）
const ENV_KEYS = [
  "POLYMAS_TOOL_ORDER",
  "POLYMAS_TOOL_BLOCK",
  "POLYMAS_TOOL_SCAFFOLD",
  "POLYMAS_TOOL_NEED_HINT",
  "POLYMAS_TOOL_EXAMPLE_FAKE",
  "POLYMAS_TOOL_WORDING",
  "POLYMAS_TOOL_SCHEMA_RAW",
  "POLYMAS_SOFT_PROTOCOL",
  "POLYMAS_PLAN_ASK_HINT",
  "POLYMAS_DESC_COMPRESS",
  "POLYMAS_DESC_BUDGET",
  "POLYMAS_DESC_KEEP_TRIGGER",
  "POLYMAS_MAX_DESC_CHARS",
  "POLYMAS_MAX_PARAMS_CHARS",
  "POLYMAS_AGENT_EXTRA_PROMPT",
  "POLYMAS_KIMI_XTML_TEACH",
];
function withEnv(env, fn) {
  for (const k of ENV_KEYS) delete process.env[k];
  for (const [k, v] of Object.entries(env)) process.env[k] = String(v);
  try {
    return fn();
  } finally {
    for (const k of ENV_KEYS) delete process.env[k];
  }
}

const paramsRepr = (p) => (p instanceof PyDict ? pyDumps(p) : "<none>");

// ── 工具样本 ───────────────────────────────────────────────────────────
const T1 = [
  {
    type: "function",
    function: {
      name: "write",
      description: "Writes a file. The path must be absolute.",
      parameters: {
        type: "object",
        properties: {
          path: { type: "string", description: "The file path" },
          content: { type: "string", description: "The raw content" },
        },
        required: ["path", "content"],
      },
    },
  },
];
const T2 = [
  {
    type: "function",
    function: {
      name: "todowrite",
      description: "Writes the task list. Use it when there are 3+ steps.",
      parameters: {
        type: "object",
        properties: { todos: { type: "array", items: { type: "object", properties: { id: { type: "string" }, text: { type: "string" } }, required: ["text"] } } },
        required: ["todos"],
      },
    },
  },
  {
    type: "function",
    function: {
      name: "question",
      description: "Ask the user. Use when ambiguous.",
      parameters: {
        type: "object",
        properties: { questions: { type: "array", items: { type: "object", properties: { question: { type: "string" }, options: { type: "array", items: { type: "string" } } }, required: ["question"] } } },
        required: ["questions"],
      },
    },
  },
  { type: "function", function: { name: "read", description: "Read a file.", parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] } } },
  { type: "function", function: { name: "nodesc", parameters: { type: "object" } } },
  { type: "function", function: { name: "weird", description: "Weird params.", parameters: "not-a-dict" } },
];
const T_RAW = [
  {
    type: "function",
    function: {
      name: "search",
      description: "Search. Mode must be one of the enum values.",
      parameters: {
        type: "object",
        properties: {
          mode: { type: "string", enum: ["fast", "slow"], description: "Search mode" },
          opts: { type: "array", items: { type: "object", properties: { x: { type: "string", description: "x desc" } }, required: ["x"] } },
        },
        required: ["mode"],
      },
    },
  },
];
const T_MANY = [];
for (let i = 0; i < 30; i++) {
  T_MANY.push({ type: "function", function: { name: "t" + i, description: "tool " + i, parameters: { type: "object" } } });
}
const T_NONAME = [
  { type: "function", function: { description: "no name" } },
  { type: "function", function: { name: "" } },
  { type: "function", function: { name: 5 } },
  { name: "flat", description: "flat shape", parameters: { type: "object" } },
];
const T_NONARRAY = [null, "x", 5, { name: "not-a-list" }];
const T_KEEP = [
  {
    type: "function",
    function: {
      name: "writes",
      description:
        "Writes a file to disk. The path must be absolute; never relative. The content must be raw and is written verbatim. Use it when you need to persist data across runs. Returns the number of bytes written to the file. It does not create missing directories.",
      parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] },
    },
  },
];

// ── 1) renderDescs ─────────────────────────────────────────────────────
const RENDER_CASES = [
  { input: T1, env: {}, label: "缺省：只截 80 字" },
  { input: T1, env: { POLYMAS_MAX_DESC_CHARS: "5" }, label: "自定义截断" },
  { input: T1, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200" }, label: "压缩" },
  { input: T1, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200", POLYMAS_DESC_KEEP_TRIGGER: "1" }, label: "压缩 + 保底" },
  { input: T_KEEP, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200" }, label: "紧预算不保底" },
  { input: T_KEEP, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200", POLYMAS_DESC_KEEP_TRIGGER: "1" }, label: "紧预算保底" },
  { input: T2, env: {}, label: "多工具" },
  { input: T_MANY, env: {}, label: "30 个工具只留 24" },
  { input: T_NONAME, env: {}, label: "缺名/空名/非字符串名/扁平" },
  { input: T_NONARRAY, env: {}, label: "非数组" },
];
const render = RENDER_CASES.map((c) => {
  const v = load(c.input);
  const expect = withEnv(c.env, () =>
    ins.renderDescs(v).map((it) => [it[0], it[1], paramsRepr(it[2])]),
  );
  return { label: c.label, input: text(c.input), env: c.env, expect };
});

// ── 2) toolInstructions ────────────────────────────────────────────────
const CASES = [
  { input: T1, env: {}, family: "", label: "缺省 tail" },
  { input: T1, env: { POLYMAS_TOOL_ORDER: "head" }, family: "", label: "head" },
  { input: T1, env: { POLYMAS_TOOL_SCAFFOLD: "0" }, family: "", label: "scaffold 关" },
  { input: T1, env: { POLYMAS_TOOL_WORDING: "plain" }, family: "", label: "plain 措辞" },
  { input: T1, env: { POLYMAS_SOFT_PROTOCOL: "1" }, family: "", label: "soft 协议" },
  { input: T1, env: { POLYMAS_TOOL_NEED_HINT: "0" }, family: "", label: "关掉触发条件提示" },
  { input: T1, env: { POLYMAS_TOOL_EXAMPLE_FAKE: "1" }, family: "", label: "假示例 plus_one" },
  { input: T2, env: { POLYMAS_PLAN_ASK_HINT: "1" }, family: "", label: "planAsk（todo+question）" },
  { input: T2, env: { POLYMAS_PLAN_ASK_HINT: "1", POLYMAS_TOOL_ORDER: "head" }, family: "", label: "planAsk + head" },
  { input: T1, env: { POLYMAS_AGENT_EXTRA_PROMPT: "EXTRA: 先看 README" }, family: "", label: "extra prompt" },
  { input: T_RAW, env: { POLYMAS_TOOL_SCHEMA_RAW: "1" }, family: "", label: "原始 schema" },
  { input: T_RAW, env: {}, family: "", label: "压缩 schema" },
  { input: T1, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200" }, family: "", label: "压缩描述" },
  { input: T1, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200", POLYMAS_DESC_KEEP_TRIGGER: "1" }, family: "", label: "压缩 + 保底" },
  { input: T_KEEP, env: { POLYMAS_DESC_COMPRESS: "1", POLYMAS_DESC_BUDGET: "200" }, family: "", label: "紧预算不保底" },
  { input: T1, env: {}, family: "deepseek", label: "deepseek 原生信封" },
  { input: T1, env: {}, family: "glm", label: "glm 信封" },
  { input: T1, env: {}, family: "qwen", label: "qwen 信封" },
  { input: T1, env: {}, family: "kimi", label: "kimi 教学 off" },
  { input: T1, env: { POLYMAS_KIMI_XTML_TEACH: "on" }, family: "kimi", label: "kimi 教学 on" },
  { input: [], env: {}, family: "", label: "空工具" },
  { input: T_NONAME, env: {}, family: "", label: "没有合法工具名" },
];
const instructions = CASES.map((c) => {
  const v = load(c.input);
  const expect = withEnv(c.env, () => ins.toolInstructions(v, c.family));
  return { label: c.label, input: text(c.input), env: c.env, family: c.family, expect };
});

const doc = { render: render, instructions: instructions };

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
    console.error("prompt_instructions 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error("groups: render=" + render.length + " instructions=" + instructions.length);
