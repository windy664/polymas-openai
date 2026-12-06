// tools/ts_hist_tool_probe.mjs —— tools/test_hist_tool.py 的探针。
// 打印 renderHistoryParts 的渲染结果；期望值全部硬编码在 py 判据里（纪律①）。
import { renderHistoryParts } from "../src/prompt/history.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const LONG = "L".repeat(500);
const USER_LONG = "U".repeat(300);
const MSGS = [
  { role: "system", content: "SYS" },
  { role: "user", content: USER_LONG },
  { role: "assistant", content: "", tool_calls: [
      { id: "c1", type: "function", function: { name: "read", arguments: "{\"path\":\"a.txt\"}" } } ] },
  { role: "tool", tool_call_id: "c1", content: LONG },
  { role: "tool", tool_call_id: "c2", content: "SHORT" },
];

const parsed = pyLoads(JSON.stringify(MSGS));
if (!parsed.ok) {
  process.stderr.write("messages JSON 解析失败\n");
  process.exit(3);
}
const parts = renderHistoryParts(parsed.value, -1, true);
process.stdout.write(parts.join("\n"));