// tools/ts_oldproto_probe.mjs —— tools/test_hist_oldproto.py 的探针（**哑执行器**）。
// ⭐ 输入与期望值全部硬编码在 py 判据里（纪律①：判据不能和被测对象共表），
//    这里只负责：读判据给的 spec → 跑 TS 实现 → 把结果原样回吐成 JSON。
import { readFileSync } from "node:fs";
import { stripOldProtocol, stripOldProtocolMessages } from "../src/prompt/oldproto.ts";
import { buildAgentQuestion } from "../src/prompt/build.ts";
import { pyLoads, pyDumps } from "../src/protocol/pyjson.ts";

const specPath = process.argv[2];
if (!specPath) {
  process.stderr.write("用法：node ts_oldproto_probe.mjs <spec.json>\n");
  process.exit(2);
}
const spec = JSON.parse(readFileSync(specPath, "utf-8"));

const out = { texts: [], msgs: null, agent: null };

for (const c of spec.texts || []) {
  const r = stripOldProtocol(c.text);
  out.texts.push({ name: c.name, out: r.out, n: r.n });
}

if (spec.messages) {
  const parsed = pyLoads(JSON.stringify(spec.messages));
  if (!parsed.ok) {
    process.stderr.write("messages JSON 解析失败\n");
    process.exit(3);
  }
  const before = pyDumps(parsed.value);
  const r = stripOldProtocolMessages(parsed.value);
  const after = pyDumps(parsed.value);
  out.msgs = {
    n: r.n,
    sameArray: r.msgs === parsed.value,
    before,
    after,
    cleaned: pyDumps(r.msgs),
  };
  const tools = pyLoads(JSON.stringify(spec.tools || []));
  if (!tools.ok) {
    process.stderr.write("tools JSON 解析失败\n");
    process.exit(3);
  }
  out.agent = buildAgentQuestion(r.msgs, tools.value, spec.quest || "");
}

process.stdout.write(JSON.stringify(out));
