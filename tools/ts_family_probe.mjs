// tools/ts_family_probe.mjs —— tools/test_family_prompt.py 的探针
// 打印家族映射 + 各家族的「输出格式」骨架 + 完整工具提示词；
// **期望值全部硬编码在 py 判据里**（纪律①）。
import { familyOf, familySkeleton } from "../src/prompt/family.ts";
import { toolInstructions } from "../src/prompt/instructions.ts";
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

process.stdout.write(JSON.stringify({
  mapping: mapping,
  skeletons: skeletons,
  instructions: instructions,
  skeletons_on: skeletonsOn,
  instructions_on: instructionsOn,
}));
