// tools/ts_prod_probe.mjs —— 把 tools/fixtures/prod_proto_cases.json 里的**生产真实片段**
// 逐条喂给 parseAgentReplySafe，把结果吐成 JSON（期望值全在 tools/test_prod_cases.py 里硬编码）。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法（node 不做类型剥离）。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe, toolSpecs, pyLoads } from "../src/protocol/index.ts";

const FIX = new URL("./fixtures/prod_proto_cases.json", import.meta.url);
const data = JSON.parse(readFileSync(FIX, "utf8"));
const sets = data.tool_sets || {};
const out = [];
for (const c of data.cases || []) {
  const tools = c.tool_set ? (sets[c.tool_set] || []) : [];
  let specs = new Map();
  if (tools.length) {
    const pr = pyLoads(JSON.stringify(tools));
    if (pr.ok) specs = toolSpecs(pr.value);
  }
  const d = {};
  const [kind, val] = parseAgentReplySafe(c.fragment, c.allowed || [], d, specs, true);
  const text = kind === "text" ? String(val === null || val === undefined ? "" : val) : "";
  out.push({
    label: c.label,
    expect: c.expect,
    prod_proto_broken: c.prod_proto_broken,
    prod_shape: c.prod_shape,
    kind: kind,
    n_calls: kind === "calls" ? val.length : 0,
    proto_broken: d["proto_broken"] ? 1 : 0,
    proto_shape: d["proto_shape"] ?? null,
    proto_trace: d["proto_trace"] ?? null,
    frag_len: c.fragment.length,
    answer_text_len: text.length,
    text: text.length > 20000 ? text.slice(0, 20000) : text,
  });
}
process.stdout.write(JSON.stringify(out) + "\n");
