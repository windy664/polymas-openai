#!/usr/bin/env node
// tools/gen_server_stream_vectors.mjs
//
// server/stream 层（488 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import { handleChatStream, PyNamedError, ClientGoneError } from "../src/server/stream.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/server_stream_vectors.json", import.meta.url);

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
  let streams = [...(cfg.streams || [])];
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
      resolveAuto: () => { throw new Error("no scripted resolveAuto"); },
      resolve: (c) => {
        if (cfg.resolveErr) throw new Error(cfg.resolveErr);
        return load({ kind: "hikeAiCourse", courseId: c, appCode: "app" });
      },
      ask: async () => ["", ""],
      askStream: async function* () {
        const evs = streams.shift();
        if (!evs) throw new Error("no scripted askStream");
        for (const [k, v] of evs) {
          if (v && typeof v === "object" && v.throw) {
            // 生产桩抛的是 PyNamedError / ClientGoneError（pyErrName 才认 pyName）
            const name = v.pyName || "RuntimeError";
            if (name === "BrokenPipeError" || name === "ConnectionResetError") {
              throw new ClientGoneError(name, v.throw);
            }
            throw new PyNamedError(name, v.throw);
          }
          yield [k, load(v)];
        }
      },
      setCleanTime: (ct) => tr.push(["setCleanTime", ct]),
      trace: (kind, txt, extra) => tr.push(["trace", kind, txt,
        extra ? pyDumps(extra) : null]),
      upstreamModels: () => [],
    },
  };
}

function makeDeps(cfg) {
  const logs = [], speed = [];
  let t = 999;
  return {
    logs, speed,
    nowState: () => t,
    deps: {
      env: cfg.env || {},
      now: () => { t += 1; return t; },
      nowNs: () => "NS",
      logRequest: (f) => logs.push(pyDumps(load(f))),
      logIncoming: () => {},
      speedRecord: (m, secs, o) => speed.push([m, secs, !!o.ok,
        o.toolOk === undefined ? null : !!o.toolOk,
        o.promptChars === undefined ? null : o.promptChars]),
      extractClientFacts: (s) => load({ sys: s }),
      renderEnv: () => "",
      detectEnv: () => load({}),
      heartbeatInterval: () => 0,
      sendKeepalive: () => {},
      withHeartbeat: (g) => g,
    },
  };
}

function makeSink() {
  const st = { head: null, frames: [], flushes: 0, closed: false };
  return {
    st,
    sink: {
      sendHead: (status, headers) => { st.head = { status, headers }; },
      write: (chunk) => st.frames.push(Buffer.from(chunk).toString("utf8")),
      flush: () => { st.flushes += 1; },
      closeConnection: () => { st.closed = true; },
    },
  };
}

const TOOL = { type: "function", function: { name: "read",
  parameters: { type: "object", properties: { p: { type: "string" } }, required: ["p"] } } };
const CALL = '<tool name="read">' + "\n" + 'x' + "\u003c/tool>";
const DSML = "\u003c/" + "\uFF5CDSML\uFF5C" + ">";

const CASES = [
  {
    label: "普通流式两段",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "前"], ["answer", "后"], ["__events__", []]]] },
  },
  {
    label: "流式 reasoning",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["reasoning", "想"], ["answer", "答"], ["__events__", []]]] },
  },
  {
    label: "长正文按 64 码点切",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "a".repeat(100)], ["__events__", []]]] },
  },
  {
    label: "空答复",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["__events__", [["ERROR", "boom"]]]]] },
  },
  {
    label: "上游抛错",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", { throw: "net down" }]]] },
  },
  {
    label: "客户端断开",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", { throw: "broken pipe", pyName: "BrokenPipeError" }]]] },
  },
  {
    label: "协议工具调用",
    body: { model: "m", messages: [{ role: "user", content: "读" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", CALL], ["__events__", []]]] },
  },
  {
    label: "协议文本",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "普通回答"], ["__events__", []]]] },
  },
  {
    label: "协议空答复",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["__events__", []]]] },
  },
  {
    label: "协议重试后成功",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { env: { POLYMAS_BROKEN_RETRY: "on" }, split: { m: ["", "glm-5.3"] },
      streams: [[["__events__", []]], [["answer", "好后"], ["__events__", []]]] },
  },
  {
    label: "思考草稿隐藏",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["reasoning", "想<tool name=\"r\">x\u003c/tool>完"], ["answer", "答"],
        ["__events__", []]]] },
  },
  {
    label: "成片 DSML 塌陷",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "前" + DSML.repeat(3) + "后"], ["__events__", []]]] },
  },
  {
    label: "协议工具调用被写断",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "<tool name=\"read\">" + "\n" + "x"], ["__events__", []]]] },
  },
  {
    label: "长思考两段",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["reasoning", "x".repeat(40)], ["reasoning", "y".repeat(40)],
        ["answer", "答"], ["__events__", []]]] },
  },
  {
    label: "协议 DSML 塌陷",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "前" + DSML.repeat(3) + "后"], ["__events__", []]]] },
  },
  {
    label: "协议调用带块外正文",
    body: { model: "m", messages: [{ role: "user", content: "q" }], tools: [TOOL] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "先看" + "\n" + CALL], ["__events__", []]]] },
  },
  {
    label: "空答复保护关闭",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { env: { POLYMAS_STREAM_EMPTY_GUARD: "0" }, split: { m: ["", "glm-5.3"] },
      streams: [[["__events__", [["ERROR", "x"]]]]] },
  },
  {
    label: "思考成片 DSML 被塌陷",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["reasoning", "想" + DSML.repeat(3) + "完"], ["answer", "答"],
        ["__events__", []]]] },
  },
  {
    label: "熔断后不再读后续 chunk",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["", "glm-5.3"] },
      streams: [[["answer", "前" + DSML.repeat(600)], ["answer", "后"],
        ["__events__", []]]] },
  },
  {
    label: "早退 resolve 失败",
    body: { model: "m", messages: [{ role: "user", content: "q" }] },
    cfg: { split: { m: ["c1", "glm-5.3"] }, resolveErr: "拿不到课程" },
  },
];

async function run(c) {
  const { gw, tr } = makeGw(c.cfg);
  const md = makeDeps(c.cfg);
  const { sink, st } = makeSink();
  let early = null;
  let thrown = null;
  try {
    const r = await handleChatStream(gw, load(c.body), md.deps, sink);
    early = r === null ? null : respOut(r);
  } catch (e) {
    thrown = { pyName: e && e.pyName ? e.pyName : "Error", message: String(e.message) };
  }
  return {
    label: c.label, body: text(c.body), cfg: text(c.cfg),
    early, thrown,
    head: st.head, frames: st.frames, flushes: st.flushes, closed: st.closed,
    trace: tr, logs: md.logs, speed: md.speed, nowCalls: md.nowState() - 999,
  };
}

const cases = [];
for (const c of CASES) cases.push(await run(c));
const doc = { cases };
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try { disk = readFileSync(OUT, "utf8"); }
  catch (e) { console.error("missing " + OUT.pathname); process.exit(1); }
  if (disk !== body) {
    console.error("server_stream 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("cases=" + cases.length);
