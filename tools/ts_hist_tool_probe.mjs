// tools/ts_hist_tool_probe.mjs —— tools/test_hist_tool.py 的探针。
// 打印 renderHistoryParts 的渲染结果 + buildAgentQuestion 的 toolTail；
// 期望值全部硬编码在 py 判据里（纪律①）。
import { renderHistoryParts } from "../src/prompt/history.ts";
import { buildAgentQuestion } from "../src/prompt/build.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const LONG = "L".repeat(500);
// ⭐ toolTail 专用：必须**长于 2000**，否则「默认砍 2000」这个变异测不出来（纪律8 抓到过）
const TAIL_LONG = "T".repeat(3000);
const USER_LONG = "U".repeat(300);
const LONG_ARGS = JSON.stringify({ path: "/a.txt", content: "A".repeat(500) });
const MANY = [];
for (let i = 1; i <= 6; i++) {
  MANY.push({ id: "m" + i, type: "function",
    function: { name: "shell", arguments: JSON.stringify({ command: "echo " + i }) } });
}

const MSGS = [
  { role: "system", content: "SYS" },
  { role: "user", content: USER_LONG },
  { role: "assistant", content: "", tool_calls: [
      { id: "c1", type: "function", function: { name: "read", arguments: "{\"path\":\"a.txt\"}" } } ] },
  { role: "tool", tool_call_id: "c1", content: LONG },
  { role: "tool", tool_call_id: "c2", content: "SHORT" },
  // ⭐ 2026-12-06 新增：既有正文又有 tool_calls（原来 tool_calls 被静默丢掉）
  { role: "assistant", content: "BOTH_CONTENT", tool_calls: [
      { id: "c3", type: "function", function: { name: "read", arguments: LONG_ARGS } } ] },
  // ⭐ 2026-12-06 新增：一条消息里 6 个 tool_calls（原来只取前 4）
  { role: "assistant", content: "", tool_calls: MANY },
];

const TAIL_MSGS = [
  { role: "user", content: "Q" },
  { role: "assistant", content: "", tool_calls: [
      { id: "t1", type: "function", function: { name: "read", arguments: "{}" } } ] },
  { role: "tool", tool_call_id: "t1", content: TAIL_LONG },
];

const parsed = pyLoads(JSON.stringify(MSGS));
if (!parsed.ok) { process.stderr.write("messages JSON 解析失败\n"); process.exit(3); }
const parsedTail = pyLoads(JSON.stringify(TAIL_MSGS));
if (!parsedTail.ok) { process.stderr.write("tail messages JSON 解析失败\n"); process.exit(3); }
const emptyTools = pyLoads("[]");
if (!emptyTools.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }

const parts = renderHistoryParts(parsed.value, -1, true);
const agent = buildAgentQuestion(parsedTail.value, emptyTools.value, "Q");
process.stdout.write("===HISTORY===\n" + parts.join("\n") + "\n===AGENT===\n" + agent);
