// tools/ts_family_probe.mjs —— tools/test_family_prompt.py 的探针
// 打印家族映射 + 各家族的「输出格式」骨架 + 完整工具提示词；
// **期望值全部硬编码在 py 判据里**（纪律①）。
import { familyOf, familySkeleton } from "../src/prompt/family.ts";
import { toolInstructions } from "../src/prompt/instructions.ts";
import { buildAgentQuestion } from "../src/prompt/build.ts";
import { toolSpecs } from "../src/protocol/index.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "probe_tool", description: "探针",
    parameters: { type: "object", properties: { message: { type: "string" } },
      required: ["message"] } } },
];
const MODELS = [
  "deepseek-v4.1-flash", "kimi-k3.1-pro", "kimi-k2-0905",
  "glm-5.3", "glm-5.2", "glm-5.3-flash", "glm-4.5",
  "qwen3.8-max", "qwen3.8-flash", "qwen3.7-max", "qwen3.7-flash",
  "Doubao-Seed-2.1-pro", "doubao-seed-evolving", "",
];
const FAMILIES = ["deepseek", "kimi", "glm", "qwen", ""];

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }

const mapping = {};
for (const m of MODELS) mapping[m] = familyOf(m);

const skeletons = {};
const instructions = {};
for (const f of FAMILIES) {
  skeletons[f] = familySkeleton(f, "probe_tool", "上面");
  instructions[f] = toolInstructions(parsed.value, f);
}

// ⭐ 开关第二臂：POLYMAS_KIMI_XTML_TEACH=on ⇒ kimi 骨架必须是官方 XTML
process.env["POLYMAS_KIMI_XTML_TEACH"] = "on";
const skeletonsOn = {};
const instructionsOn = {};
for (const f of ["kimi"]) {
  skeletonsOn[f] = familySkeleton(f, "probe_tool", "上面");
  instructionsOn[f] = toolInstructions(parsed.value, f);
}
delete process.env["POLYMAS_KIMI_XTML_TEACH"];

// ⭐ 2026-12-08 用户要求：工具描述/参数 schema **不压缩**。两臂对比：
//   压缩臂（DESC_COMPRESS=1 + BUDGET=2000）⇒ 列表体/属性 description/enum 全丢；
//   不压缩臂（DESC_COMPRESS=0 + 大上限）⇒ 原始 description 与 JSON Schema 逐字进 prompt。
const RAW_TOOLS = [{ type: "function", function: {
  name: "rawtool",
  description: "第一段说明。" + String.fromCharCode(10) + String.fromCharCode(10)
    + "- 步骤一甲" + String.fromCharCode(10) + "- 步骤二乙" + String.fromCharCode(10)
    + "- 步骤三丙" + String.fromCharCode(10) + "- 步骤四丁" + String.fromCharCode(10)
    + "- 步骤五戊" + String.fromCharCode(10) + "- 步骤六己" + String.fromCharCode(10)
    + "- 步骤七庚" + String.fromCharCode(10) + "- 步骤八辛",
  parameters: { type: "object", properties: {
    message: { type: "string", description: "PARAM_DESC_" + "x".repeat(300) + "_TAIL",
      enum: ["a", "b"] },
  }, required: ["message"] },
} }];
const rawV = pyLoads(JSON.stringify(RAW_TOOLS)).value;
process.env["POLYMAS_DESC_COMPRESS"] = "1";
process.env["POLYMAS_DESC_BUDGET"] = "2000";
const rawCompressed = toolInstructions(rawV, "");
process.env["POLYMAS_DESC_COMPRESS"] = "0";
process.env["POLYMAS_MAX_DESC_CHARS"] = "100000";
process.env["POLYMAS_MAX_PARAMS_CHARS"] = "100000";
const rawFull = toolInstructions(rawV, "");
delete process.env["POLYMAS_DESC_COMPRESS"];
delete process.env["POLYMAS_DESC_BUDGET"];
delete process.env["POLYMAS_MAX_DESC_CHARS"];
delete process.env["POLYMAS_MAX_PARAMS_CHARS"];

// ⭐ 开关对比臂：每个提示词层开关 on/off 必须产生不同输出（证明它真的生效）
// [开关, off 值, on 值] —— 值型开关必须用它的真实取值（head/plain），不是 0/1
const SWITCHES = [
  ["POLYMAS_TOOL_SCAFFOLD", "0", "1"],
  ["POLYMAS_TOOL_BLOCK_AT", "0", "head"],
  ["POLYMAS_AGENT_SOFT_PROTOCOL", "0", "1"],
  ["POLYMAS_PLAN_ASK_HINT", "0", "1"],
  ["POLYMAS_AGENT_EXTRA_PROMPT", "0", "额外要求：先备份再改"],
  ["POLYMAS_TOOL_SCHEMA_RAW", "0", "1"],
  ["POLYMAS_TOOL_WORDING", "0", "plain"],
  ["POLYMAS_TOOL_EXAMPLE_FAKE", "0", "1"],
  ["POLYMAS_DESC_COMPRESS", "0", "1"],
  ["POLYMAS_TOOL_ORDER", "0", "head"],
];
const switchArms = {};
const SW_TOOLS = pyLoads(JSON.stringify([
  { type: "function", function: { name: "todowrite", description: "列计划",
    parameters: { type: "object", properties: { items: { type: "string" } }, required: ["items"] } } },
  { type: "function", function: { name: "question", description: "问用户",
    parameters: { type: "object", properties: { q: { type: "string" } }, required: ["q"] } } },
])).value;
for (const [k, vOff, vOn] of SWITCHES) {
  const runWith = (v) => {
    if (v === null) delete process.env[k]; else process.env[k] = v;
    return toolInstructions(SW_TOOLS, "");
  };
  const off = runWith(vOff);
  const on = runWith(vOn);
  delete process.env[k];
  let on2 = null;
  if (k === "POLYMAS_TOOL_SCHEMA_RAW") {
    process.env["POLYMAS_DESC_COMPRESS"] = "1";
    process.env[k] = "0";
    const off2 = toolInstructions(SW_TOOLS, "");
    process.env[k] = "1";
    on2 = toolInstructions(SW_TOOLS, "");
    delete process.env[k];
    delete process.env["POLYMAS_DESC_COMPRESS"];
    switchArms.__raw_off2 = off2;
  }
  switchArms[k] = {
    off_len: off.length,
    on_len: on.length,
    differs: off !== on || (on2 !== null && on2 !== switchArms.__raw_off2),
  };
}

// TOOL_BLOCK_AT 的生效点在 build 层（块放提问最前还是最后），不在 toolInstructions
{
  const msgs = pyLoads(JSON.stringify([{ role: "user", content: "做点事" }])).value;
  const spec = toolSpecs(SW_TOOLS);
  const build = (v) => {
    if (v === null) delete process.env["POLYMAS_TOOL_BLOCK_AT"]; else process.env["POLYMAS_TOOL_BLOCK_AT"] = v;
    const r = buildAgentQuestion(msgs, SW_TOOLS, "做点事", false, "", "", { allowed: ["todowrite", "question"], specs: spec, diag: {} });
    delete process.env["POLYMAS_TOOL_BLOCK_AT"];
    return r;
  };
  const off = build("0");
  const on = build("head");
  switchArms["POLYMAS_TOOL_BLOCK_AT"] = { off_len: off.length, on_len: on.length, differs: off !== on };
}

process.stdout.write(JSON.stringify({
  mapping: mapping,
  skeletons: skeletons,
  instructions: instructions,
  skeletons_on: skeletonsOn,
  raw_compressed: rawCompressed,
  raw_full: rawFull,
  switch_arms: switchArms,
  instructions_on: instructionsOn,
}));
