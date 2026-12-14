#!/usr/bin/env node
// tools/gen_app_vectors.mjs
//
// 入口装配/分派（TS `src/main.ts`，418 行）的期望表。
// ⚠️ main.ts 的 handle() 不导出 ⇒ 这里用同一组**下层函数**（handleGet /
//    handlePostEarly / handleChatNonStream / handleChatStream）拼出期望，
//    与 main.ts 的分派顺序逐字一致（GET / POST / 405 / 早退 / stream / 非 stream / 500）。
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import { jsonResponse, handleGet, handlePostEarly } from "../src/server/handler.ts";
import { handleChatNonStream } from "../src/server/chat.ts";
import { handleChatStream } from "../src/server/stream.ts";
import { startGateway } from "../src/main.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/app_vectors.json", import.meta.url);
const text = (o) => JSON.stringify(o);
const load = (o) => { const r = pyLoads(text(o)); if (!r.ok) throw new Error("bad json"); return r.value; };
const respOut = (r) => ({ status: r.status, headers: r.headers,
  body: Buffer.from(r.body).toString("utf8") });
const errObj = (m, t) => { const i = new PyDict(); i.set("message", m);
  if (t !== undefined) i.set("type", t); const d = new PyDict(); d.set("error", i); return d; };

// ── 桩网关 ───────────────────────────────────────────────────────────
function makeGw(cfg) {
  const asks = [...(cfg.asks || [])];
  const streams = [...(cfg.streams || [])];
  const trace = [];
  return {
    trace,
    gw: {
      apiKey: () => cfg.apiKey ?? "",
      upstreamModels: () => (cfg.models || []).map(load),
      staticAliases: cfg.static ? () => load(cfg.static) : undefined,
      probedAliases: undefined,
      courses: () => (cfg.courses || []).map(load),
      agentOfCourse: () => null,
      mapInfo: () => { throw new Error("no map"); },
      splitModel: (m) => (cfg.split && cfg.split[m]) || ["", "glm-5.3"],
      isAuto: () => false,
      courseModelCodes: () => [],
      splitCourseOnly: () => "",
      resolveAuto: () => { throw new Error("no auto"); },
      resolve: (c) => { if (cfg.resolveErr) throw new Error(cfg.resolveErr);
        return load({ kind: "hikeAiCourse", courseId: c, appCode: "app" }); },
      ask: async () => {
        const a = asks.shift(); if (!a) throw new Error("no ask");
        if (a.throw) { const e = new Error(a.throw); e.pyName = "RuntimeError"; throw e; }
        return [a.answer, a.reasoning || ""];
      },
      askStream: async function* () {
        const evs = streams.shift(); if (!evs) throw new Error("no stream");
        for (const [k, v] of evs) yield [k, load(v)];
      },
      setCleanTime: (ct) => trace.push(["setCleanTime", ct]),
      trace: (kind, t, extra) => trace.push(["trace", kind, t,
        extra ? pyDumps(extra) : null]),
    },
  };
}

function makeDeps(cfg = {}) {
  const logs = [], speed = [];
  let t = 999;
  return { logs, speed,
    deps: {
      env: cfg.env || {},
      now: () => { t += 1; return t; },
      nowNs: () => "NS",
      logRequest: (f) => logs.push(pyDumps(load(f))),
      logIncoming: () => {},
      speedRecord: (m, s, o) => speed.push([m, s, !!o.ok,
        o.toolOk === undefined ? null : !!o.toolOk,
        o.promptChars === undefined ? null : o.promptChars]),
      extractClientFacts: () => new PyDict(),
      renderEnv: () => "",
      detectEnv: () => new PyDict(),
      heartbeatInterval: () => 0,
      sendKeepalive: () => {},
      withHeartbeat: (g) => g,
      freshness: () => ({ fresh: null, started_at_iso: "", source_newest_iso: "",
        stale_files: [] }),
      envReport: () => load({ runtime: "stub" }),
    } };
}

function mkReq(r) {
  return { method: r.method || "GET", path: r.path, headers: r.headers || {},
    body: new Uint8Array(r.body || []) };
}

const TOOL = { type: "function", function: { name: "read",
  parameters: { type: "object", properties: {}, required: [] } } };

// ── 分派场景（与 main.ts handle() 同序） ─────────────────────────────
const CASES = [
  { label: "GET 404", method: "GET", path: "/nope", gw: {} },
  { label: "GET models", method: "GET", path: "/v1/models",
    gw: { models: [{ modelCode: "glm-5.3", modelName: "GLM" }] } },
  { label: "POST 路径不对", method: "POST", path: "/v1/other", body: [] },
  { label: "PUT 405", method: "PUT", path: "/v1/chat/completions", body: [] },
  { label: "POST 坏 JSON", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from("{oops")], headers: { "Content-Length": "5" } },
  { label: "POST tools 非数组", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"tools":{},"stream":true}')],
    headers: { "Content-Length": String(Buffer.from('{"tools":{},"stream":true}').length) } },
  { label: "非流式成功", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"model":"m","messages":[{"role":"user","content":"q"}]}')],
    headers: { "Content-Length": String(Buffer.from('{"model":"m","messages":[{"role":"user","content":"q"}]}').length) },
    gw: { asks: [{ answer: "答", reasoning: "" }] } },
  { label: "流式成功", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"model":"m","stream":true,"messages":[{"role":"user","content":"q"}]}')],
    headers: { "Content-Length": String(Buffer.from('{"model":"m","stream":true,"messages":[{"role":"user","content":"q"}]}').length) },
    gw: { streams: [[["answer", "答"], ["__events__", []]]] } },
  { label: "流式早退", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"model":"m","stream":true,"messages":[{"role":"user","content":"q"}]}')],
    headers: { "Content-Length": String(Buffer.from('{"model":"m","stream":true,"messages":[{"role":"user","content":"q"}]}').length) },
    gw: { resolveErr: "拿不到课程" } },
  { label: "非 dict 消息 500", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"messages":["x"]}')],
    headers: { "Content-Length": String(Buffer.from('{"messages":["x"]}').length) } },
  { label: "非流式失败 502", method: "POST", path: "/v1/chat/completions",
    body: [...Buffer.from('{"model":"m","messages":[{"role":"user","content":"q"}]}')],
    headers: { "Content-Length": String(Buffer.from('{"model":"m","messages":[{"role":"user","content":"q"}]}').length) },
    gw: { asks: [{ throw: "net down" }] } },
];

const dispatch = [];
for (const c of CASES) {
  const { gw } = makeGw(c.gw || {});
  const { deps } = makeDeps({});
  const rq = mkReq({ method: c.method, path: c.path, headers: c.headers, body: c.body });
  let out;
  try {
    if (c.method === "GET") {
      out = respOut(handleGet(gw, rq, deps));
    } else if (c.method !== "POST") {
      out = respOut(jsonResponse(405, errObj("method not allowed")));
    } else {
      const pre = handlePostEarly(gw, rq);
      if (pre.resp !== null) out = respOut(pre.resp);
      else if (pre.req.get("stream") && pre.req.get("stream") !== false) {
        const chunks = [];
        const sink = { sendHead() {}, write: (b) => chunks.push(Buffer.from(b)),
          flush() {}, closeConnection() {} };
        const early = await handleChatStream(gw, pre.req, deps, sink);
        out = early !== null ? respOut(early)
          : { status: 200, headers: [["Content-Type", "text/event-stream; charset=utf-8"],
            ["Cache-Control", "no-cache"], ["Connection", "close"]],
            body: Buffer.concat(chunks).toString("utf8") };
      } else {
        out = respOut(await handleChatNonStream(gw, pre.req, deps));
      }
    }
  } catch (e) {
    out = respOut(jsonResponse(500,
      errObj("网关内部错误：" + (e.message || String(e)), "server_error")));
  }
  dispatch.push({ label: c.label, method: c.method, path: c.path,
    headers: c.headers || {}, body: c.body || [], gw: c.gw || {}, out });
}

// ── env / 端点（startGateway 的启动校验） ───────────────────────────
const fakeGw = { warmup: async () => {} };
const ENV_CASES = [
  { env: { POLYMAS_MAX_DESC_CHARS: "1 # x" } },
  { env: { POLYMAS_MAX_CONTEXT_CHARS: "abc" } },
  { env: { POLYMAS_CONTEXT_HEAD_RATIO: "x" } },
  { env: { POLYMAS_CONTEXT_HEAD_RATIO: "0.5" }, okPort: 0 },
  { env: { POLYMAS_MAX_CONTEXT_CHARS: "200000" }, okPort: 0 },
  { env: { POLYMAS_MAX_CONTEXT_CHARS: " 200000 " }, okPort: 0 },
  { env: { POLYMAS_MAX_CONTEXT_CHARS: "+5" }, okPort: 0 },
  { env: { POLYMAS_CONTEXT_HEAD_RATIO: "1e-1" }, okPort: 0 },
  { env: { POLYMAS_MAX_CONTEXT_CHARS: "x", POLYMAS_DESC_BUDGET: "y" } },
];
const envChecks = [];
for (const c of ENV_CASES) {
  const env = { ...c.env };
  let out;
  try {
    const s = await startGateway({ env, port: c.okPort, host: "127.0.0.1",
      gateway: fakeGw, skipCredentials: true });
    await new Promise((r) => s.server.close(r));
    out = { ok: true, port: s.port, host: s.host };
  } catch (e) {
    out = { ok: false, message: String(e.message) };
  }
  envChecks.push({ env: c.env, okPort: c.okPort, out });
}

const endpointChecks = [];
const END_CASES = [
  { env: { POLYMAS_ADDR: "127.0.0.1:0" }, port: undefined, host: undefined },
  { env: { POLYMAS_ADDR: "0.0.0.0:0" }, port: undefined, host: "127.0.0.1" },
  { env: { POLYMAS_ADDR: ":0" }, port: undefined, host: undefined },
  { env: {}, port: 0, host: undefined },
  { env: { POLYMAS_ADDR: "127.0.0.1:8402" }, port: undefined, host: undefined },
];
for (const c of END_CASES) {
  let out;
  try {
    const s = await startGateway({ env: c.env, port: c.port, host: c.host,
      gateway: fakeGw, skipCredentials: true });
    await new Promise((r) => s.server.close(r));
    out = { ok: true, port: s.port, host: s.host };
  } catch (e) {
    out = { ok: false, message: String(e.message) };
  }
  endpointChecks.push({ env: c.env, port: c.port ?? null, host: c.host ?? null, out });
}

const doc = { dispatch, envChecks, endpointChecks };
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) { writeFileSync(OUT, body, "utf8"); console.log("wrote " + OUT.pathname); }
else if (doCheck) {
  let disk = "";
  try { disk = readFileSync(OUT, "utf8"); } catch { console.error("missing " + OUT.pathname); process.exit(1); }
  if (disk !== body) { console.error("app 期望表与 TS 实现不一致（改实现或重跑 --write）"); process.exit(1); }
  console.log("ok " + OUT.pathname);
} else console.log(body);
console.error("dispatch=" + dispatch.length + " env=" + envChecks.length +
  " endpoint=" + endpointChecks.length);
