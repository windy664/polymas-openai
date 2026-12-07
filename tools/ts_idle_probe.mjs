// tools/ts_idle_probe.mjs —— 空闲清历史（src/server/idle.ts + build.ts 的 noHistory）探针
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。期望值全在 tools/test_idle_reset.py 里硬编码。
import { idleResetMinutesOf, sessionKeyOf, newIdleStore, decideIdleReset } from "../src/server/idle.ts";
import { buildAgentQuestion, buildPlainQuestion } from "../src/prompt/build.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const out = {};

// ── ① 开关解析 ──
out.minutes = {};
for (const [k, v] of Object.entries({
  empty: {},
  on15: { POLYMAS_IDLE_RESET_MINUTES: "15" },
  zero: { POLYMAS_IDLE_RESET_MINUTES: "0" },
  bad: { POLYMAS_IDLE_RESET_MINUTES: "abc" },
  neg: { POLYMAS_IDLE_RESET_MINUTES: "-1" },
  spaced: { POLYMAS_IDLE_RESET_MINUTES: " 15 " },
  float: { POLYMAS_IDLE_RESET_MINUTES: "1e3" },
  emptyStr: { POLYMAS_IDLE_RESET_MINUTES: "" },
})) {
  out.minutes[k] = idleResetMinutesOf(v);
}

// ── ② 会话指纹 ──
const k1 = sessionKeyOf("网络空间安全导论", "kimi-k3.1-pro", "第一条用户消息");
out.key = {
  same: sessionKeyOf("网络空间安全导论", "kimi-k3.1-pro", "第一条用户消息") === k1,
  diffFirst: sessionKeyOf("网络空间安全导论", "kimi-k3.1-pro", "另一条") !== k1,
  diffCourse: sessionKeyOf("别的课", "kimi-k3.1-pro", "第一条用户消息") !== k1,
  diffModel: sessionKeyOf("网络空间安全导论", "glm-5.3", "第一条用户消息") !== k1,
  len: k1.length,
  hex: /^[0-9a-f]+$/.test(k1),
};

// ── ③ 判定 ──
const st = newIdleStore();
const T0 = 1000;
out.decide = {
  off: decideIdleReset(newIdleStore(), "k", T0, 0),
  first: decideIdleReset(st, "k", T0, 15),
  gap10: decideIdleReset(st, "k", T0 + 10, 15),
  gap899: decideIdleReset(st, "k", T0 + 10 + 899, 15),
  gap900: decideIdleReset(st, "k", T0 + 10 + 899 + 900, 15),
  otherKey: decideIdleReset(st, "k2", T0 + 10 + 899 + 900 + 5, 15),
};

// ── ④ noHistory 真的不渲染历史 ──
const msgs = pyLoads(JSON.stringify([
  { role: "system", content: "系统设定原文" },
  { role: "user", content: "历史里的第一条用户消息" },
  { role: "assistant", content: "历史里的助手正文" },
  { role: "user", content: "当前任务原文" },
])).value;
const tools = pyLoads(JSON.stringify([
  { type: "function", function: { name: "read", description: "读文件", parameters: { type: "object", properties: { path: { type: "string" } }, required: ["path"] } } },
])).value;
const withHist = buildAgentQuestion(msgs, tools, "当前任务原文", true, "", "", {});
const noHist = buildAgentQuestion(msgs, tools, "当前任务原文", true, "", "", { noHistory: true });
const plainWith = buildPlainQuestion(msgs, "当前任务原文", true, false);
const plainNo = buildPlainQuestion(msgs, "当前任务原文", true, true);
out.build = {
  with_has_dialog: withHist.includes("<对话记录>"),
  with_has_hist_marker: withHist.includes("历史里的助手正文"),
  no_has_dialog: noHist.includes("<对话记录>"),
  no_has_hist_marker: noHist.includes("历史里的助手正文"),
  no_has_quest: noHist.includes("当前任务：当前任务原文"),
  no_has_tools: noHist.includes("read"),
  plain_with_has_dialog: plainWith.includes("<对话记录>"),
  plain_no_has_dialog: plainNo.includes("<对话记录>"),
  plain_no_has_quest: plainNo.includes("当前任务：当前任务原文"),
};

process.stdout.write(JSON.stringify(out) + "\n");
