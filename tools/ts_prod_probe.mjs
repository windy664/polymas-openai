// tools/ts_prod_probe.mjs —— 把 tools/fixtures/prod_proto_cases.json 里的**生产真实片段**
// 逐条喂给 parseAgentReplySafe，把结果吐成 JSON（期望值全在 tools/test_prod_cases.py 里硬编码）。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法（node 不做类型剥离）。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const FIX = new URL("./fixtures/prod_proto_cases.json", import.meta.url);
const data = JSON.parse(readFileSync(FIX, "utf8"));
// ⭐ 白名单照抄生产 trace 里 opencode 下发的工具名（run_code 等不在里面 ⇒ 必须被拒派，不许静默）
const allowed = data.allowed_tools || [];
const out = [];
for (const c of data.cases || []) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(c.fragment, allowed, d, new Map(), true);
  out.push({
    label: c.label,
    prod_proto_broken: c.prod_proto_broken,
    delivered: c.delivered,
    kind: kind,
    n_calls: kind === "calls" ? val.length : 0,
    proto_broken: d["proto_broken"] ? 1 : 0,
    proto_shape: d["proto_shape"] ?? null,
    answer_text_len: kind === "text" ? String(val === null || val === undefined ? "" : val).length : 0,
  });
}
process.stdout.write(JSON.stringify(out) + "\n");