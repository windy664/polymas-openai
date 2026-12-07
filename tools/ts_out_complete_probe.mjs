// tools/ts_out_complete_probe.mjs —— 上游「只发 out_complete」时流式侧会不会丢内容
//
// ⭐ 2026-12-07 生产实证（kimi-k3.1-pro）：上游某轮只发 out_complete 事件，
//    里面装着完整的工具调用；旧流式路径没兜底 ⇒ 空正文 ⇒ 502。
//
// ⚠️ 这里只**喂事件序列**、吐 JSON；期望值全在 tools/test_out_complete.py 里硬编码（纪律①）。
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const TOOLS = [
  { type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: { path: { type: "string" }, offset: { type: "string" }, limit: { type: "string" } },
      required: ["path"] } } },
];
const ALLOWED = ["read"];

//: 上游 out_complete 里带的全量工具调用（XTML 形状）
const OUT_COMPLETE_TEXT = '<tool name="read">\n'
  + '<arg name="path">/tmp/x.py</arg>\n'
  + '<arg name="offset">226</arg>\n'
  + '<arg name="limit">40</arg>\n'
  + '</tool>';

//: 增量那份（故意与 out_complete 不同：正文用增量 ⇒ 不能用 out_complete 顶替）
const INCREMENTAL_TEXT = '<tool name="read">\n'
  + '<arg name="path">/tmp/x.py</arg>\n'
  + '<arg name="offset">226</arg>\n'
  + '<arg name="limit">40</arg>\n'
  + '</tool>\n正文尾';

function specsOf(tools) {
  const m = new Map();
  for (const t of tools) {
    const f = t.function;
    const props = new Map();
    for (const [k, v] of Object.entries(f.parameters.properties || {})) props.set(k, v.type);
    m.set(f.name, { props: props, required: f.parameters.required || [] });
  }
  return m;
}

/**
 * ⭐ 复刻流式路径的事件折叠（src/gateway/gateway.ts 的 askStream）：
 *   answer 事件 → ans；out_complete 事件 → **只在 ans 为空时**兜底进 ans。
 */
function foldStream(events) {
  const ans = [];
  for (const [kind, text] of events) {
    if (kind === "answer") { ans.push(text); continue; }
    if (kind === "reasoning") continue;
    if (kind === "out_complete" && ans.length === 0 && text) { ans.push(text); continue; }
  }
  return ans.join("");
}

function run(events) {
  const full = foldStream(events);
  const d = {};
  const [kind, val] = parseAgentReplySafe(full, ALLOWED, d, specsOf(TOOLS));
  const calls = kind === "calls" ? val : [];
  let args = {};
  if (calls[0]) { try { args = JSON.parse(calls[0][1]); } catch { args = {}; } }
  const usedOutComplete = events.some(([k]) => k === "answer")
    ? false : events.some(([k]) => k === "out_complete");
  return {
    kind: kind,
    n_calls: calls.length,
    name: calls[0] ? String(calls[0][0]) : null,
    args: args,
    empty_answer: full.trim() === "",
    proto_broken: d["proto_broken"] ? 1 : 0,
    used_out_complete: usedOutComplete,
    full_len: full.length,
  };
}

const out = {
  only_out_complete: run([["out_complete", OUT_COMPLETE_TEXT]]),
  with_incremental: run([["answer", INCREMENTAL_TEXT], ["out_complete", OUT_COMPLETE_TEXT]]),
  nothing: run([["reasoning", "在想"]]),
};

process.stdout.write(JSON.stringify(out) + "\n");
