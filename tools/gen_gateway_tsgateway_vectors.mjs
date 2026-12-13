#!/usr/bin/env node
// tools/gen_gateway_tsgateway_vectors.mjs
//
// gateway 装配层（413 行）的期望表（**由 TS 实现产出**）。
// 上游客户端与 trace io 全部脚本化：按 URL 路由响应，聊天行为由 chatMode 控制。
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import { createUpstreamClient } from "../src/gateway/upstreamclient.ts";
import { TsGateway } from "../src/gateway/gateway.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_tsgateway_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const errOf = (e) => ({
  ok: false, expect: null,
  pyName: e && e.pyName ? e.pyName : (e && e.name ? e.name : "?"),
  message: String(e && e.message ? e.message : e),
});
const asPy = (v) => {
  if (v === null) return null;
  if (v instanceof PyDict) return v;
  if (Array.isArray(v)) return v;
  return load(v);
};
const dumps = (v) => pyDumps(asPy(v));

const CFG = {
  cookieFile: "/c", sidecarSsh: "s", sidecarContainer: "k", cookie: "ck", token: "tk",
  zhsuid: "z", casToken: "cas", addr: "a", modelName: "m", apiKey: "key",
  timeout: 30, timeoutLong: 60, timeoutLongChars: 5, kgTimeout: 20,
  userNid: "u1", traceDir: "/tr", schoolId: "sch", credSource: "env",
};

const COURSES = [
  { courseId: "c1", courseName: "网络空间安全导论", courseType: "hikeAiCourse",
    termList: [{ termId: "t1" }] },
  { courseId: "c2", courseName: "程序设计基础", courseType: "hikeAiCourse",
    termList: [] },
  { courseId: "c3", courseName: "高等数学I(理)", courseType: "mapCourse" },
  { courseId: "c4", courseName: "翻转课", courseType: "spocCourse", linkUrl: "u" },
  // c5 与 c2 共用 appCode ⇒ 用来钉住「模型清单按 appCode 缓存」
  { courseId: "c5", courseName: "共享学伴课", courseType: "hikeAiCourse", termList: [] },
];

function resp(obj, status = 200) {
  return { status, headers: {}, body: Buffer.from(text(obj), "utf8") };
}

function makeNet(script) {
  const counters = { chat: 0 };
  const log = [];
  const base = {
    list: COURSES,
    agents: { c1: { appName: "助教A", appType: "TA", appCategory: "C", isV5: 1 },
      c2: { appName: "助教B", appType: "TA2", appCategory: "C2" } },
    apps: { c1: "app1", c2: "app2", c5: "app2" },
    models: { app1: [{ modelCode: "glm-5.3" }, { modelCode: "qwen3.8-max" }],
      app2: [{ modelCode: "glm-5.3" }] },
  };
  async function post(req) {
    log.push({ method: "post", url: req.url, timeout: req.timeout,
      body: req.body ? Buffer.from(req.body).toString("utf8") : null, headers: req.headers });
    const u = req.url;
    if (u.endsWith("/queryStudentCourse")) return resp({ code: 200, data: { list: base.list } });
    if (u.endsWith("/queryAgentDetail")) {
      const body = JSON.parse(Buffer.from(req.body).toString("utf8"));
      const app = body.appsCode;
      const cid = Object.keys(base.apps).find((k) => base.apps[k] === app);
      return resp({ data: base.agents[cid] || {} });
    }
    if (u.endsWith("/agent/list")) {
      return resp({ data: [{ appType: "AUTO_SMART_ROBOT", friendNid: "f1",
        friendNickName: "n1" }] });
    }
    throw new Error("unexpected post " + u);
  }
  async function get(url, headers, timeout) {
    log.push({ method: "get", url, timeout, body: null, headers });
    if (url.includes("/getByCourseId?courseId=")) {
      const cid = decodeURIComponent(url.split("courseId=")[1]);
      const app = base.apps[cid];
      return resp(app ? { data: { code: app } } : { data: {} });
    }
    if (url.includes("/model/properties?appCode=")) {
      const app = decodeURIComponent(url.split("appCode=")[1]);
      return resp({ data: { models: base.models[app] || [] } });
    }
    throw new Error("unexpected get " + url);
  }
  async function stream(req) {
    log.push({ method: "stream", url: req.url, timeout: req.timeout,
      body: req.body ? Buffer.from(req.body).toString("utf8") : null, headers: req.headers });
    counters.chat += 1;
    const n = counters.chat;
    let body;
    if (script.streamTimeout) {
      const e = new Error("timeout");
      e.name = "UpstreamTimeoutError";
      // 与真实 UpstreamTimeoutError 一致：判据按 pyName 比类名
      e.pyName = "TimeoutError";
      throw e;
    }
    if (script.chatMode === "badThenGood") {
      body = n === 1
        ? "event: ANSWER\ndata: {\"text\": \"!!!\"}\n\n"
        : "event: ANSWER\ndata: {\"text\": \"好答案\"}\n\n";
    } else if (script.chatMode === "errorThenGood") {
      body = n === 1
        ? "event: ERROR\ndata: {\"text\": \"boom\"}\n\n"
        : "event: ANSWER\ndata: {\"text\": \"好答案\"}\n\n";
    } else if (script.chatMode === "outcomplete") {
      body = "event: OUT_COMPLETE\ndata: {\"text\": \"全量答案\"}\n\n";
    } else if (script.chatMode === "alwaysBad") {
      body = "event: ANSWER\ndata: {\"text\": \"!!!\"}\n\n";
    } else if (script.chatMode === "eventsOnly") {
      body = "event: ERROR\ndata: {\"text\": \"e1\"}\n\n" +
        "event: OTHER\ndata: {\"text\": \"o\"}\n\n";
    } else {
      body = "event: REASONING\ndata: {\"text\": \"想\"}\n\n" +
        "event: ANSWER\ndata: {\"text\": \"答\"}\n\n";
    }
    return { status: 200, headers: [], chunks: [Buffer.from(body, "utf8")], close() {} };
  }
  return { net: { post, get, stream }, log, counters };
}

function makeTraceIo() {
  const state = { files: {}, dirs: [] };
  return {
    state,
    io: {
      makedirs(d) { state.dirs.push(d); },
      exists(p) { return p in state.files; },
      getsize(p) { return (state.files[p] || "").length; },
      replace(a, b) { state.files[b] = state.files[a]; delete state.files[a]; },
      appendUtf8(p, t) { state.files[p] = (state.files[p] || "") + t; },
    },
  };
}

function build(script) {
  const { net, log, counters } = makeNet(script);
  const up = createUpstreamClient(CFG, { post: net.post, get: net.get, stream: net.stream });
  const tr = makeTraceIo();
  const gw = new TsGateway(CFG, {
    env: script.env || {},
    now: () => 1000.5,
    rand: () => "RND",
    upstream: up,
    traceIo: tr.io,
  });
  return { gw, log, counters, traceState: tr.state };
}

const SCENARIOS = [
  {
    label: "预热 + 只读接口",
    ops: [
      { op: "warmup" },
      { op: "apiKey" },
      { op: "splitModel", arg: "polymas/netsec-glm" },
      { op: "splitModel", arg: "polymas/cs-kimi" },
      { op: "splitModel", arg: "glm-5.3" },
      { op: "splitModel", arg: "高数I/math" },
      { op: "splitModel", arg: "cxsjjc-glm" },
      { op: "splitCourseOnly", arg: "polymas/netsec-glm" },
      { op: "splitCourseOnly", arg: "polymas/glm-5.3" },
      { op: "courseModelCodes", arg: "网络空间安全导论" },
      { op: "courseModelCodes", arg: "不存在" },
      { op: "courses" },
      { op: "agentOfCourse", arg: "c1" },
      { op: "agentOfCourse", arg: "zzz" },
      { op: "staticAliases" },
      { op: "probedAliases" },
      { op: "upstreamModels", arg: "" },
      { op: "upstreamModels", arg: "网络空间安全导论" },
      { op: "resolve", arg: "c1" },
      { op: "resolve", arg: "c3" },
      { op: "mapInfo", arg: "c3" },
      { op: "isAuto", arg: "x" },
      { op: "resolveAuto" },
    ],
  },
  {
    label: "未预热就 resolve",
    ops: [{ op: "resolve", arg: "c1" }],
  },
  {
    label: "ask 正常",
    ops: [{ op: "warmup" }, { op: "ask", course: "c1", question: "问", model: "glm-5.3" }],
  },
  {
    label: "ask 空 model 用默认",
    ops: [{ op: "warmup" }, { op: "ask", course: "c1", question: "问", model: "" }],
  },
  {
    label: "ask 坏答案重试",
    ops: [{ op: "warmup" }, { op: "ask", course: "c1", question: "问", model: "m" }],
    chatMode: "badThenGood",
  },
  {
    label: "ask ERROR 重试",
    ops: [{ op: "warmup" }, { op: "ask", course: "c1", question: "问", model: "m" }],
    chatMode: "errorThenGood",
  },
  {
    label: "ask 两次都坏",
    ops: [{ op: "warmup" }, { op: "ask", course: "c1", question: "问", model: "m" }],
    chatMode: "alwaysBad",
  },
  {
    label: "ask 翻转课",
    ops: [{ op: "warmup" }, { op: "ask", course: "c4", question: "问", model: "m" }],
  },
  {
    label: "askStream 正常",
    ops: [{ op: "warmup" }, { op: "askStream", course: "c1", question: "问", model: "m" }],
  },
  {
    label: "askStream out_complete 兜底",
    ops: [{ op: "warmup" }, { op: "askStream", course: "c1", question: "问", model: "m" }],
    chatMode: "outcomplete",
  },
  {
    label: "askStream 非答复事件",
    ops: [{ op: "warmup" }, { op: "askStream", course: "c1", question: "问", model: "m" }],
    chatMode: "eventsOnly",
  },
  {
    label: "cleanTime 转发",
    ops: [
      { op: "warmup" }, { op: "setCleanTime", arg: "2026-01-01 00:00:00" },
      { op: "ask", course: "c1", question: "问", model: "m" },
    ],
  },
  {
    label: "传输超时触发熔断",
    ops: [
      { op: "warmup" },
      { op: "ask", course: "c1", question: "问", model: "m" },
      { op: "ask", course: "c1", question: "问", model: "m" },
      { op: "ask", course: "c1", question: "问", model: "m" },
      { op: "ask", course: "c1", question: "问", model: "m" },
    ],
    streamTimeout: true,
  },
];

async function runScenario(sc) {
  const { gw, log, counters, traceState } = build(sc);
  const results = [];
  for (const op of sc.ops) {
    const kind = op.op;
    try {
      let v = null;
      if (kind === "warmup") { await gw.warmup(); v = null; }
      else if (kind === "apiKey") v = gw.apiKey();
      else if (kind === "splitModel") v = gw.splitModel(op.arg);
      else if (kind === "splitCourseOnly") v = gw.splitCourseOnly(op.arg);
      else if (kind === "courseModelCodes") v = gw.courseModelCodes(op.arg);
      else if (kind === "courses") v = gw.courses();
      else if (kind === "agentOfCourse") v = gw.agentOfCourse(op.arg);
      else if (kind === "staticAliases") v = gw.staticAliases();
      else if (kind === "probedAliases") {
        const p = gw.probedAliases();
        v = { aliases: pyDumps(p.aliases), codes: Array.from(p.codes) };
      } else if (kind === "upstreamModels") v = gw.upstreamModels(op.arg);
      else if (kind === "resolve") v = gw.resolve(op.arg);
      else if (kind === "mapInfo") v = gw.mapInfo(op.arg);
      else if (kind === "isAuto") v = gw.isAuto(op.arg);
      else if (kind === "resolveAuto") v = gw.resolveAuto("m", false, 10);
      else if (kind === "setCleanTime") { gw.setCleanTime(op.arg); v = null; }
      else if (kind === "ask") v = await gw.ask(op.course, op.question, op.model);
      else if (kind === "askStream") {
        const out = [];
        for await (const ev of gw.askStream(op.course, op.question, op.model)) out.push(ev);
        v = out;
      } else throw new Error("unknown op " + kind);
      results.push({ op: kind, ok: true, expect: dumps(v) });
    } catch (e) {
      results.push({ op: kind, ...errOf(e) });
    }
  }
  return {
    label: sc.label, env: sc.env || {}, chatMode: sc.chatMode || "",
    streamTimeout: !!sc.streamTimeout, ops: sc.ops,
    results, requests: log, chatCalls: counters.chat,
    trace: traceState,
  };
}

const scenarios = [];
for (const sc of SCENARIOS) scenarios.push(await runScenario(sc));
const doc = { cfg: CFG, scenarios };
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
    console.error("gateway 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("scenarios=" + scenarios.length + " ops=" +
  scenarios.reduce((n, s) => n + s.results.length, 0));
