// tools/ts_proto_fence_probe.mjs —— tools/test_tool_proto_fence.py 的探针。
// 打印当前 env 下的提示词 + 四条固定输入的解析结果；期望值全部硬编码在 py 判据里（纪律①）。
import { toolInstructions } from "../src/prompt/instructions.ts";
import { parseAgentReplySafe } from "../src/protocol/index.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } }, required: ["command"] } } },
  { type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] } } }
];
const ALLOWED = ["shell", "read"];
const TICK = String.fromCharCode(96).repeat(3);

const CALL = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}}';
const FENCED = TICK + "tool_json\n" + CALL + "\n" + TICK;
// ⚠️ SSE 把结尾的 } 冲掉（openclaw-zero-token 踩过）
const FENCED_TRUNC = TICK + "tool_json\n"
  + '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}' + "\n" + TICK;
const PROSE = "## 结论\n已经弄好了。";

function parse(text) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, ALLOWED, d);
  return { kind: kind, val: val, diag: d };
}

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) {
  process.stderr.write("tools JSON 解析失败\n");
  process.exit(3);
}

process.stdout.write(JSON.stringify({
  prompt: toolInstructions(parsed.value),
  fenced: parse(FENCED),
  fenced_trunc: parse(FENCED_TRUNC),
  bare: parse(CALL),
  prose: parse(PROSE)
}));