#!/usr/bin/env node
// tools/gen_server_chat_vectors.mjs
//
// server/chat 层（673 行）的期望表（**由 TS 实现产出**）。
// 网关 / deps / 时钟全部脚本化；时钟按调用顺序递增，用来钉住消耗顺序。
process.env.TZ = "UTC"; // 期望表不依赖宿主机时区（Rust 判据用 UTC 偏移对拍）
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import { pyDump } from "../src/openai/pydump.ts";
import { prepareChat, handleChatNonStream } from "../src/server/chat.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/server_chat_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const respOut = (r) => ({ status: r.status, headers: r.headers,
  body: Buffer.from(r.body).toString("utf8") });

function makeGw(cfg) {
  const tr = [];
  const asks = [...(cfg.asks || [])];
  const autos = [...(cfg.autos || [])];
  return {
    tr,
    gw: {
      apiKey: () => "",
      splitModel: (m) => (cfg.split && cfg.split[m]) || cfg.splitDefault || ["", ""],
      isAuto: (m) => m === "auto",
      courseModelCodes: () => cfg.courseCodes || [],
      splitCourseOnly: (m) => (cfg.split && cfg.split[m] ? cfg.split[m][0] : ""),
      courses: () => (cfg.courses || []).map(load),
      resolveAuto: (m, ag, n, force) => {
        const a = autos.shift();
        if (!a) throw new Error("no scripted resolveAuto");
        if (a.throw) throw new Error(a.throw);
        return a.value;
      },
      resolve: (c) => {
        if (cfg.resolveErr) throw new Error(cfg.resolveErr);
        return load({ kind: "hikeAiCourse", courseId: c, appCode: "app" });
      },
      ask: async () => {
        const a = asks.shift();
        if (!a) throw new Error("no scripted ask");
        if (a.throw) {
          const e = new Error(a.throw);
          e.pyName = a.pyName || "RuntimeError";
          throw e;
        }
        return [a.answer, a.reasoning || ""];
      },
      setCleanTime: (ct) => { tr.push(["setCleanTime", ct]); },
      trace: (kind, txt, extra) => { tr.push(["trace", kind, txt,
        extra ? pyDumps(extra) : null]); },
      upstreamModels: () => [],
    },
  };
}

function makeDeps(cfg, store = { last_seen: new Map() }) {
  const logs = [];
  const incoming = [];
  const speed = [];
  let t = 999;
  const now = () => { t += 1; return t; };
  return {
    logs, incoming, speed, nowState: () => t,
    deps: {
      env: cfg.env || {},
      now,
      nowNs: () => "NS",
      logRequest: (f) => logs.push(pyDumps(load(f))),
      logIncoming: (b, ag) => incoming.push([pyDumps(b), ag]),
      speedRecord: (m, secs, o) => speed.push([m, secs, !!o.ok,
        o.toolOk === undefined ? null : !!o.toolOk,
        o.promptChars === undefined ? null : o.promptChars]),
      extractClientFacts: (s) => load({ sys: s }),
      renderEnv: (f, caps) => "ENV:" + pyDumps(f),
      detectEnv: () => load({ caps: 1 }),
      idleStore: store,
      nowStamp: (n) => "STAMP:" + n,
    },
  };
}

// TS 的 decideIdleReset 用的是模块级 idleStore（我们不注入）；为确定性，
// 每个场景只调用一次 prepare，idle 用例单独用两次顺序调用。
const PREP_CASES = [
  {
    label: "普通问答",
    body: { model: "gh", messages: [{ role: "user", content: "你好" }] },
    cfg: { split: { gh: ["", "glm-5.3"] } },
  },
  {
    label: "多 user 文本合并",
    body: { messages: [
      { role: "user", content: "一" }, { role: "assistant", content: "a" },
      { role: "user", content: "二" }] },
    cfg: { splitDefault: ["", "glm-5.3"] },
  },
  {
    label: "agent 模式",
    body: { model: "netsec-glm", messages: [
      { role: "system", content: "sys" },
      { role: "user", content: "读文件" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: { p: { type: "string" } }, required: ["p"] } } }] },
    cfg: { split: { "netsec-glm": ["网络空间安全导论", "glm-5.3"] } },
  },
  {
    label: "agent + tool 历史",
    body: { model: "m", messages: [
      { role: "user", content: "q" },
      { role: "assistant", tool_calls: [{ id: "c", function: { name: "read", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "c", content: "r" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "compact lite",
    body: { model: "m", messages: [{ role: "user",
      content: "Update the existing checkpoint in the conversation above into one consolidated summary 并继续" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { env: { POLYMAS_COMPACT_LITE: "1" }, split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "cleanTime always",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { env: { POLYMAS_CLEAN_TIME: "always" }, split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "cleanTime agent",
    body: { model: "m", messages: [{ role: "user", content: "q" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { env: { POLYMAS_CLEAN_TIME: "agent" }, split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "auto 选路",
    body: { model: "auto", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { auto: ["", ""] }, autos: [{ value: ["网络空间安全导论", "qwen3.8-max"] }] },
  },
  {
    label: "auto 选路失败",
    body: { model: "auto", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { auto: ["", ""] }, autos: [{ throw: "boom" }] },
  },
  {
    label: "resolve 失败",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["c1", "glm-5.3"] }, resolveErr: "拿不到课程" },
  },
  {
    label: "POLYMAS_COURSE 兜底",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { env: { POLYMAS_COURSE: "c9" }, split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "泳道接管",
    body: { model: "m", messages: [
      { role: "user", content: "q" },
      { role: "tool", content: "r" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { env: { POLYMAS_AGENT_LANE_MODEL: "1" }, split: { m: ["课程A", "glm-5.3"] },
      courseCodes: ["m1"], autos: [{ value: ["课程A", "qwen3.7-max"] }] },
  },
  {
    label: "非 dict 消息",
    body: { messages: ["x"] },
    cfg: { splitDefault: ["", "glm-5.3"] },
  },
  {
    label: "up 为空落默认模型",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["c1", ""] } },
  },
  {
    label: "无 model 字段",
    body: { messages: [{ role: "user", content: "q" }] },
    cfg: { splitDefault: ["", "glm-5.3"] },
  },
  {
    label: "空 tools 不算 agent",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [] },
    cfg: { split: { m: ["", "glm-5.3"] } },
  },
  {
    label: "kimi 原生历史 on",
    body: { model: "km", messages: [
      { role: "user", content: "q" },
      { role: "assistant", content: "a" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { env: { POLYMAS_KIMI_NATIVE_HISTORY: "on" },
      split: { km: ["", "kg-kimi"] } },
  },
  {
    label: "proto repair on",
    body: { model: "m", messages: [{ role: "user", content: "q" }],
      tools: [{ type: "function", function: { name: "read", parameters: { type: "object", properties: {}, required: [] } } }] },
    cfg: { env: { POLYMAS_PROTO_REPAIR: "on" }, split: { m: ["", "glm-5.3"] } },
  },
];

function prepOut(p) {
  return {
    msgs: pyDumps(p.msgs), raw_tools: pyDumps(p.rawTools),
    agent_mode: p.agentMode, clean_time: p.cleanTime, compact_lite: p.compactLite,
    proto_mode: p.protoMode, allowed: p.allowed, question: p.question, model: p.model,
    course: p.course, up_model: p.upModel, auto_flag: p.autoFlag, up: p.up,
    old_proto_stripped: p.oldProtoStripped, native_stripped: p.nativeStripped,
    family: p.family, kimi_hist: p.kimiHist,
    kimi_hist_diag: JSON.stringify(p.kimiHistDiag),
    proto_repair: p.protoRepair, idle_reset: p.idleReset, idle_gap_sec: p.idleGapSec,
  };
}

const prep = [];
for (const c of PREP_CASES) {
  const { gw, tr } = makeGw(c.cfg);
  const md = makeDeps(c.cfg);
  let out;
  try {
    const r = prepareChat(gw, load(c.body), md.deps);
    out = r.early !== null
      ? { early: respOut(r.early), prep: null }
      : { early: null, prep: prepOut(r.prep) };
    prep.push({ label: c.label, body: text(c.body), cfg: text(c.cfg), out,
      trace: tr, logs: md.logs, incoming: md.incoming, speed: md.speed,
      nowCalls: md.nowState() - 999 });
  } catch (e) {
    prep.push({ label: c.label, body: text(c.body), cfg: text(c.cfg),
      throw: { pyName: e && e.pyName ? e.pyName : "Error", message: String(e.message) } });
  }
}

// ── 非流式 ─────────────────────────────────────────────────────────────
const TOOL = { type: "function", function: { name: "read",
  parameters: { type: "object", properties: { p: { type: "string" } }, required: ["p"] } } };
const CHAT_CASES = [
  { label: "普通成功", body: { model: "m", messages: [{ role: "user", content: "问题" }] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer: "答案", reasoning: "" }] } },
  { label: "带 reasoning", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer: "答", reasoning: "想" }] } },
  { label: "空答复", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer: "   ", reasoning: "" }] } },
  { label: "上游抛错", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ throw: "net down" }] } },
  { label: "agent 文本", body: { model: "m", messages: [{ role: "user", content: "q" }],
      tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer: "普通回答", reasoning: "" }] } },
  { label: "agent 工具调用", body: { model: "m", messages: [{ role: "user", content: "读" }],
      tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer:
      '<tool name="read">' + "\n" + 'x' + "\u003c/tool>", reasoning: "" }] } },
  { label: "agent 工具调用带正文", body: { model: "m", messages: [{ role: "user", content: "读" }],
      tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer:
      '先看看' + "\n" + '<tool name="read">' + "\n" + 'x' + "\u003c/tool>", reasoning: "" }] } },
  { label: "空答复重试后成功", body: { model: "m", messages: [{ role: "user", content: "q" }],
      tools: [TOOL] },
    cfg: { env: { POLYMAS_BROKEN_RETRY: "on" }, split: { m: ["", "glm-5.3"] },
      asks: [{ answer: "", reasoning: "" }, { answer: "好后", reasoning: "" }] } },
  { label: "工具调用被写断", body: { model: "m", messages: [{ role: "user", content: "q" }],
      tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] }, asks: [{ answer: '<tool name="read">' + "\n" + 'x', reasoning: "" }] } },
  { label: "平台装饰被去", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      asks: [{ answer: "答案<br/><span style=\"color: #C9CDD4;\">（AI生成）</span>", reasoning: "" }] } },
  { label: "成片 DSML 闭合被塌陷", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      asks: [{ answer: "前" + ("\u003c/\uFF5CDSML\uFF5C>").repeat(3) + "后", reasoning: "" }] } },
  { label: "思考草稿被隐藏", body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      asks: [{ answer: "答", reasoning: "想<tool name=\"r\">x\u003c/tool>完" }] } },
];

const chat = [];
for (const c of CHAT_CASES) {
  const { gw, tr } = makeGw(c.cfg);
  const md = makeDeps(c.cfg);
  try {
    const r = await handleChatNonStream(gw, load(c.body), md.deps);
    chat.push({ label: c.label, body: text(c.body), cfg: text(c.cfg), out: respOut(r),
      trace: tr, logs: md.logs, incoming: md.incoming, speed: md.speed,
      nowCalls: md.nowState() - 999 });
  } catch (e) {
    chat.push({ label: c.label, body: text(c.body), cfg: text(c.cfg),
      throw: { pyName: e && e.pyName ? e.pyName : "Error", message: String(e.message) } });
  }
}

const doc = { prep, chat };
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("server_chat 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("prep=" + prep.length + " chat=" + chat.length);
