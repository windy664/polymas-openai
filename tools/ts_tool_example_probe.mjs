// tools/ts_tool_example_probe.mjs —— tools/test_tool_example.py 的探针。
// 打印**当前 env** 下 tool_instructions(tools) 的原文；期望值全部硬编码在 py 判据里（纪律①）。
import { toolInstructions } from "../src/prompt/instructions.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } }, required: ["command"] } } },
  { type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] } } }
];

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) {
  process.stderr.write("tools JSON 解析失败\n");
  process.exit(3);
}
process.stdout.write(toolInstructions(parsed.value));