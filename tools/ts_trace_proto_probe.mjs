// tools/ts_trace_proto_probe.mjs —— 真实 trace 语料的协议回归探针
// 每条：从原文提取「客户端可能声明过的工具名」当 allowed，再跑 parseAgentReplySafe。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe, toolSpecs, traceTagOf, stripProviderDecoration } from "../src/protocol/index.ts";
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
  // ⚠️ schema 必须按**原文里实际出现的参数名**构造：生产传给解析器的是客户端真 schema，
  //    探针若给空 properties，签名匹配永远失败 => 走到「不剥」分支 =>
  //    会把「生产其实能救」的样本误判成残片泄漏（2026-12-08 抓到）。
  const argNames = Array.from(new Set(Array.from(text.matchAll(/<(?:arg|argument|parameter)\b[^>]*?(?:name|key)="([A-Za-z_][A-Za-z0-9_.-]*)"/gi), (m) => m[1])));
  const props = {};
  for (const k of argNames) props[k] = { type: "string" };
  const toolDefs = allowed.map((n) => ({ type: "function", function: { name: n, parameters: { type: "object", properties: props, required: [] } } }));
  const specs = toolSpecs(pyLoads(JSON.stringify(toolDefs)).value);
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
    // 2026-12-08: 必须算在「解析器实际看到的文本」上（先剥平台装饰），
    //   否则末尾水印里的 <br/> 会让「通篇没有 > 的病态输出」看起来有调用意图，
    //   判据就测不到真实路径。
    trace_tag: traceTagOf(stripProviderDecoration(text)),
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
