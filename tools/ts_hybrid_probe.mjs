// tools/ts_hybrid_probe.mjs —— tools/test_hybrid_tag.py 的探针
//
// 喂**生产原文**（tools/fixtures/hybrid_tag/*.txt，2026-12-07 kimi-k3.1-pro 实证）给
// parseAgentReplySafe，把 kind / calls / diag / 可见正文吐出来。
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法（node 不做类型剥离）。
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { parseAgentReplySafe, toolSpecs } from "../src/protocol/index.ts";
import { extractTagCalls, stripSpans } from "../src/protocol/tags.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const DIR = new URL("./fixtures/hybrid_tag/", import.meta.url).pathname;

const TOOLS = [
  { type: "function", function: { name: "probe_tool", description: "探针",
    parameters: { type: "object", properties: { message: { type: "string" } },
      required: ["message"] } } },
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: {
      command: { type: "string" }, background: { type: "boolean" },
      timeout: { type: "number" }, description: { type: "string" } },
      required: ["command"] } } },
  { type: "function", function: { name: "write", description: "写文件",
    parameters: { type: "object", properties: {
      path: { type: "string" }, content: { type: "string" } },
      required: ["path", "content"] } } },
  { type: "function", function: { name: "todowrite", description: "任务清单",
    parameters: { type: "object", properties: { todos: { type: "array" } },
      required: ["todos"] } } },
  { type: "function", function: { name: "execute", description: "执行代码",
    parameters: { type: "object", properties: { code: { type: "string" } },
      required: ["code"] } } },
];

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }
const specs = toolSpecs(parsed.value);
const allowed = TOOLS.map((t) => t.function.name);

const out = {};
for (const fn of readdirSync(DIR).sort()) {
  if (!fn.endsWith(".txt")) continue;
  const answer = readFileSync(join(DIR, fn), "utf8");
  const diag = {};
  const res = parseAgentReplySafe(answer, allowed, diag, specs);
  const kind = res[0];
  const val = res[1];
  const calls = kind === "calls"
    ? val.map((pair) => ({ name: pair[0], args: pair[1] }))
    : [];
  // ⭐ 标签层单独剥一遍（spans 就住在这层）⇒ 判据能直接验「残片剥干净」
  const tr = extractTagCalls(answer, allowed, specs, {});
  const tagText = stripSpans(answer, tr.spans);
  out[fn] = {
    kind: kind, calls: calls, text: kind === "text" ? String(val) : "", diag: diag,
    tagText: tagText,
  };
}
process.stdout.write(JSON.stringify(out));
