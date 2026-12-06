// tools/ts_no_gateway_prose_probe.mjs —— tools/test_no_gateway_prose.py 的探针
// ⭐ 期望值全部硬编码在 py 判据里（纪律①）；本探针只负责「跑被测对象 + 吐原始结果」。
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { parseAgentReplySafe, toolSpecs } from "../src/protocol/index.ts";
import { detectEmptyStream } from "../src/server/stream.ts";
import { openaiErrorFrame } from "../src/openai/frames.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } }, required: ["command"] } } },
];
const ALLOWED = ["shell"];
const parsed = pyLoads(JSON.stringify(TOOLS));
const specs = toolSpecs(parsed.value);

function parse(text) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, ALLOWED, d, specs);
  return { kind: kind, val: val, diag: d };
}

const UNCLOSED = "<tool name=\"shell\">\nrm -rf /tmp/x";
const UNCLOSED_WITH_PROSE = "前言\n<tool name=\"shell\">\nrm -rf /tmp/x";

/** ⛔ 这些字样一旦出现在 src 里，就说明有人又把网关账目写回客户端对话流 */
const MARKS = ["[网关]", "本轮未完成", "请重试", "[上游错误]", "这次的工具调用没有执行"];

function scanSrc() {
  const root = fileURLToPath(new URL("../src/", import.meta.url));
  const hits = [];
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      const p = join(dir, name);
      if (statSync(p).isDirectory()) { walk(p); continue; }
      if (!p.endsWith(".ts")) continue;
      const txt = readFileSync(p, "utf8");
      for (const mark of MARKS) {
        if (txt.includes(mark)) hits.push(p.slice(root.length) + " :: " + mark);
      }
    }
  };
  walk(root);
  return hits;
}

const dec = new TextDecoder();
process.stdout.write(JSON.stringify({
  unclosed: parse(UNCLOSED),
  unclosed_with_prose: parse(UNCLOSED_WITH_PROSE),
  empty_on: detectEmptyStream([], null, { env: {} }),
  empty_off: detectEmptyStream([], null, { env: { POLYMAS_STREAM_EMPTY_GUARD: "0" } }),
  empty_not_triggered: detectEmptyStream(["有内容"], null, { env: {} }),
  err_frame: dec.decode(openaiErrorFrame("empty_answer", "upstream returned no content")),
  src_marks: scanSrc(),
}));
