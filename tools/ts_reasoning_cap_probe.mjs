// tools/ts_reasoning_cap_probe.mjs —— tools/test_reasoning_cap.py 的探针
//
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。
import {
  sanitizeReasoning, ReasoningGate, maxReasoningChars, stripReasoningDrafts,
} from "../src/reasoning/gate.ts";

const LONG = 60000;
const longText = "思考".repeat(LONG / 2); // 60000 码点，无草稿块、无平台装饰
const draftText = "先想一下\n<tool name=\"read\">\n<arg name=\"filePath\">a.txt</arg>\n</tool>\n然后回答";

const out = {};

function feedAll(text, chunk) {
  const g = new ReasoningGate();
  let sent = "";
  for (let i = 0; i < text.length; i += chunk) {
    sent += g.feed(text.slice(i, i + chunk));
  }
  sent += g.flush();
  return { sent_len: sent.length, cut: g.cut, info: g.cutInfo(text.length), drafts: g.drafts };
}

// ── 1. 缺省：不截断 ──
delete process.env.POLYMAS_MAX_REASONING_CHARS;
out.default_cap = maxReasoningChars();
const info = {};
const san = sanitizeReasoning(longText, undefined, info);
out.sanitize_default = { len: san.length, info: info };
out.gate_default = feedAll(longText, 997);

// ── 2. 草稿块仍被挖掉（行为不变）──
out.draft = {
  strip: stripReasoningDrafts(draftText),
  sanitize_len: sanitizeReasoning(draftText).length,
  gate: feedAll(draftText, 7),
};

// ── 3. 显式传 cap 仍生效（判据不被破坏）──
const info2 = {};
out.sanitize_explicit = (() => {
  const s = sanitizeReasoning(longText, 100, info2);
  return { len: s.length, info: info2 };
})();
out.gate_explicit = (() => {
  const g = new ReasoningGate(100);
  let sent = "";
  for (let i = 0; i < longText.length; i += 997) sent += g.feed(longText.slice(i, i + 997));
  sent += g.flush();
  return { sent_len: sent.length, cut: g.cut };
})();

// ── 4. env 回滚开关 ──
process.env.POLYMAS_MAX_REASONING_CHARS = "40000";
out.env_cap = maxReasoningChars();
const info3 = {};
out.sanitize_env = (() => {
  const s = sanitizeReasoning(longText, undefined, info3);
  return { len: s.length, info: info3 };
})();
out.gate_env = feedAll(longText, 997);
process.env.POLYMAS_MAX_REASONING_CHARS = "abc";
out.env_bad = maxReasoningChars();
delete process.env.POLYMAS_MAX_REASONING_CHARS;

process.stdout.write(JSON.stringify(out) + "\n");
