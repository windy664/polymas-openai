// tools/ts_trace_proto_probe.mjs —— 真实 trace 语料的协议回归探针
// 每条：从原文提取「客户端可能声明过的工具名」当 allowed，再跑 parseAgentReplySafe。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe, toolSpecs, traceTagOf } from "../src/protocol/index.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const FIX = JSON.parse(readFileSync(new URL("./fixtures/trace_proto_cases.json", import.meta.url), "utf8"));
const CASES = FIX.cases || [];
const NAME_RE = /(?:<tool\s+name=|<invoke\s+name=|<\|open\|>call\s+tool=|call\s+tool=|<function=)\s*["']?([A-Za-z_][A-Za-z0-9_.-]*)/gi;
// ⚠️ 残片判定必须排除反引号内的「提及」：正文里讨论 `</parameter>` 是合法的。
const LEAK = /<\/(?:parameter|invoke|tool|arg)>/gi;
function leakOutsideBacktick(t) {
  const stripped = String(t).replace(/`[^`]*`/g, "");
  LEAK.lastIndex = 0;
  let n = 0;
  while (LEAK.exec(stripped) !== null) n += 1;
  return n;
}

function allowedOf(t) {
  const s = new Set();
  NAME_RE.lastIndex = 0;
  let m;
  while ((m = NAME_RE.exec(t)) !== null) s.add(m[1]);
  return Array.from(s);
}

const out = [];
for (const c of CASES) {
  const text = String(c.text || "");
  const allowed = allowedOf(text);
  const specs = toolSpecs(pyLoads(JSON.stringify(allowed.map((n) => ({ type: "function", function: { name: n, parameters: { type: "object", properties: {}, required: [] } } })))).value);
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, d, specs);
  const calls = kind === "calls" ? (val || []) : [];
  const outText = kind === "text" ? String(val === null || val === undefined ? "" : val) : String(d.answer_text || "");
  const firstTag = text.search(/<tool\s+name=|<\|open\|>|invoke\s+name=|<arg\s+name=|parameter\s+name=/i);
  const head = firstTag > 0 ? text.slice(0, firstTag).trim() : "";
  out.push({
    sha: c.sha,
    len: text.length,
    allowed_n: allowed.length,
    kind: kind,
    n_calls: calls.length,
    broken: d.proto_broken ? 1 : 0,
    degraded: d.proto_degraded ? 1 : 0,
    shape: d.proto_shape ? String(d.proto_shape) : null,
    recovered: d.proto_recovered ? String(d.proto_recovered) : null,
    leaked: leakOutsideBacktick(outText),
    trace_tag: traceTagOf(text),
    head_len: head.length,
    out_len: outText.length,
    family: (() => {
      if (/<\|open\|>/i.test(text)) return "kimi";
      if (/<tool_call>\s*<function=/i.test(text)) return "qwen";
      if (/<arg_key>/i.test(text)) return "glm";
      if (/invoke\s+name=/i.test(text)) return "dsml-bare";
      if (/<tool\s+name=/i.test(text)) return "tool";
      if (/<arg\s+name=/i.test(text)) return "arg";
      return "other";
    })(),
  });
}
process.stdout.write(JSON.stringify({ count: out.length, items: out }) + "\n");
