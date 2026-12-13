#!/usr/bin/env node
// tools/gen_server_handler_vectors.mjs
//
// server/handler 层（452 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as h from "../src/server/handler.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/server_handler_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const asPy = (v) => {
  if (v === null) return null;
  if (v && typeof v === "object" && "map" in v) return v;
  if (Array.isArray(v)) return v;
  return load(v);
};
const dumps = (v) => pyDumps(asPy(v));

const mkGw = (cfg) => {
  const g = {
    apiKey: () => cfg.apiKey ?? "",
    upstreamModels: (course) => {
      if (cfg.upstreamErr) throw new Error("upstream boom");
      // ⚠️ cfg.models 里已经是 pyDumps 文本 ⇒ 只解一次（load() 会二次编码成字符串）
      return (cfg.models ?? []).map((m) => pyLoads(m).value);
    },
  };
  // ⚠️ staticAliases / courses / probed.aliases 存的是 pyDumps 文本 ⇒ 只解一次
  const fromText = (x) => pyLoads(x).value;
  if (cfg.hasStatic) g.staticAliases = () => fromText(cfg.staticAliases);
  if (cfg.hasProbed) {
    g.probedAliases = () => ({ aliases: fromText(cfg.probed.aliases), codes: cfg.probed.codes });
  }
  if (cfg.hasCourses) {
    g.courses = () => {
      const v = fromText(cfg.courses);
      return Array.isArray(v) ? v : [];
    };
  }
  if (cfg.hasAgents) {
    g.agentOfCourse = (cid) => {
      if (cfg.agentErr) throw new Error("agent boom");
      return load((cfg.agents || {})[cid] ?? null);
    };
  }
  if (cfg.hasMap) {
    g.mapInfo = (cid) => {
      if (cfg.mapErr) throw new Error("map boom");
      return load((cfg.mapInfoData || {})[cid] ?? null);
    };
  }
  return g;
};

const mkDeps = (cfg) => ({
  env: cfg.env || {},
  freshness: () => cfg.fresh || {
    fresh: null, started_at_iso: "s", source_newest_iso: "n", stale_files: [],
  },
  envReport: () => {
    if (cfg.envErr) throw new Error("env boom");
    return load(cfg.envReport ?? {});
  },
});

const mkReq = (r) => ({
  method: r.method || "GET",
  path: r.path,
  headers: r.headers || {},
  body: new Uint8Array(r.body || []),
});

const respOut = (r) => ({
  status: r.status,
  headers: r.headers,
  body: Buffer.from(r.body).toString("utf8"),
});

// ── 1) 小工具 ────────────────────────────────────────────────────────
const HDRS = [
  {}, { Authorization: "Bearer k" }, { authorization: "bearer k" },
  { "X-A": "" }, { "x-a": "1" },
];
const headerOf = [];
for (const hd of HDRS) {
  for (const name of ["Authorization", "x-a", "missing"]) {
    headerOf.push({ headers: hd, name, expect: h.headerOf(hd, name) });
    // headerHas 单独一组
  }
}
const headerHas = [];
for (const hd of HDRS) {
  for (const name of ["Authorization", "x-a", "missing"]) {
    headerHas.push({ headers: hd, name, expect: h.headerHas(hd, name) });
  }
}

const ENVINT = [
  [{}, "K", 7], [{ K: "" }, "K", 7], [{ K: "5" }, "K", 7], [{ K: " 5 " }, "K", 7],
  [{ K: "-3" }, "K", 7], [{ K: "+4" }, "K", 7], [{ K: "1_000" }, "K", 7],
  [{ K: "1__0" }, "K", 7], [{ K: "_1" }, "K", 7], [{ K: "1_" }, "K", 7],
  [{ K: "1.5" }, "K", 7], [{ K: "x" }, "K", 7], [{ K: "999999999999999999999" }, "K", 7],
  [{ K: "9007199254740993" }, "K", 7],
];
const envInt = ENVINT.map(([env, name, def]) => ({
  env, name, def, expect: h.envInt(env, name, def),
}));

const JSON_CASES = [
  [200, { a: 1 }], [404, "x"], [500, { text: "中文" }], [200, null],
  [200, { "键": [1, 2], b: true }],
];
const jsonResponse = JSON_CASES.map(([code, v]) => ({
  code, input: text(v), expect: respOut(h.jsonResponse(code, load(v))),
}));

const AUTH_CASES = [
  { key: "", headers: {}, expect: null },
  { key: "k", headers: {}, expect: "401" },
  { key: "k", headers: { Authorization: "Bearer k" }, expect: null },
  { key: "k", headers: { Authorization: "  Bearer k  " }, expect: null },
  { key: "k", headers: { authorization: "Bearer k" }, expect: null },
  { key: "k", headers: { Authorization: "Bearer x" }, expect: "401" },
  { key: "k", headers: { Authorization: "xxkxx" }, expect: "401" },
];
const checkAuth = AUTH_CASES.map((c) => {
  const gw = mkGw({ apiKey: c.key });
  const r = h.checkAuth(gw, mkReq({ path: "/v1/models", headers: c.headers }));
  return { key: c.key, headers: c.headers, expect: r === null ? null : c.expect };
});

const guard = [{}, { POLYMAS_STREAM_EMPTY_GUARD: "" }, { POLYMAS_STREAM_EMPTY_GUARD: "0" },
  { POLYMAS_STREAM_EMPTY_GUARD: " 0 " }, { POLYMAS_STREAM_EMPTY_GUARD: "1" }];
const streamEmptyGuardOn = guard.map((env) => ({ env, expect: h.streamEmptyGuardOn(env) }));
const lane = ["", "0", "1", "on", " TRUE ", "yes", "no", "x"].map((v) => {
  const env = v === "" ? {} : { POLYMAS_AGENT_LANE_MODEL: v };
  return { env, expect: h.agentLaneMode(env) };
});
const clean = ["", "off", "agent", "always", " AGENT ", "x"].map((v) => {
  const env = v === "" ? {} : { POLYMAS_CLEAN_TIME: v };
  return { env, expect: h.cleanTimeMode(env) };
});
const events = [
  [], [["A", "1"]], [["A", "1"], ["B", ""], ["C", "3"], ["D", "4"], ["E", "5"]],
  [["X", "y".repeat(300)]], [["", "t"]],
];
const fmtEvents = events.map((evs) => ({ input: text(evs), expect: h.fmtStreamEvents(evs) }));

// ── 2) handleGet ─────────────────────────────────────────────────────
const MODELS = [
  { modelCode: "glm-5.3", modelName: "GLM", kind: "combo", reasoningEffort: "low,high" },
  { modelCode: "kg-kimi", modelName: "KIMI", kind: "kg" },
  { modelCode: "", modelName: "空码" },
  { modelCode: "no-kind", modelName: "无 kind" },
  5,
];
const STATIC = { glm: "glm-5.3", "netsec-glm": "网络空间安全导论/glm-5.3", "kg-bot": "kg-bot" };
const PROBED = { aliases: { wlkjaqdl: "网络空间安全导论", "cs-kimi": "程序设计基础/kg-kimi" },
  codes: ["glm-5.3", "kg-kimi"] };
const COURSES = [
  { courseId: "c1", courseName: "网络空间安全导论", courseType: "hikeAiCourse",
    termName: "T", classId: "k" },
  { courseId: "c2", courseName: "高等数学I(理)", courseType: "mapCourse" },
  { courseId: "c3", courseName: "翻转课", courseType: "spocCourse", linkUrl: "u" },
];
const MAPINFO = { c2: { mapUid: "u", scMapUid: "s", mapName: "m", mapCredit: 4,
  mapClassHour: 72, mapAttr: "a", extra: 1 } };
const AGENTS = { c1: { appCode: "app1", appName: "助教" } };

const GET_CASES = [
  { label: "404", req: { path: "/nope" }, gw: {} },
  { label: "health 默认", req: { path: "/health" }, gw: {}, deps: {} },
  { label: "health 模式", req: { path: "/health?x=1" }, gw: {},
    deps: { env: { POLYMAS_AGENT_LANE_MODEL: "1", POLYMAS_CLEAN_TIME: "always",
      POLYMAS_KIMI_NATIVE_HISTORY: "ab", POLYMAS_BROKEN_RETRY: "on",
      POLYMAS_PROTO_REPAIR: "on", POLYMAS_IDLE_RESET_MINUTES: "5" },
      fresh: { fresh: true, started_at_iso: "a", source_newest_iso: "b",
        stale_files: ["x"] } } },
  { label: "models 全量", req: { path: "/v1/models" },
    gw: { models: MODELS.map(text), hasStatic: true, staticAliases: text(STATIC),
      hasProbed: true, probed: { aliases: text(PROBED.aliases), codes: PROBED.codes },
      hasCourses: true, courses: text(COURSES) } },
  { label: "models 需鉴权", req: { path: "/v1/models" }, gw: { apiKey: "k" } },
  { label: "models 鉴权通过", req: { path: "/v1/models", headers: { Authorization: "Bearer k" } },
    gw: { apiKey: "k", models: MODELS.map(text) } },
  { label: "models 上游抛错", req: { path: "/v1/models" }, gw: { upstreamErr: true } },
  { label: "models 无可选能力", req: { path: "/v1/models" }, gw: { models: MODELS.map(text) } },
  { label: "poly models 成功", req: { path: "/polymas/models?course=polymas%2F%E8%AF%BE" },
    gw: { models: MODELS.map(text) } },
  { label: "poly models 失败", req: { path: "/polymas/models" }, gw: { upstreamErr: true } },
  { label: "poly courses 全类型", req: { path: "/polymas/courses" },
    gw: { hasCourses: true, courses: text(COURSES), hasAgents: true, agents: AGENTS,
      hasMap: true, mapInfoData: MAPINFO } },
  { label: "poly courses map 抛错", req: { path: "/polymas/courses" },
    gw: { hasCourses: true, courses: text(COURSES), hasAgents: true, agents: AGENTS,
      hasMap: true, mapErr: true } },
  { label: "poly courses agent 抛错", req: { path: "/polymas/courses" },
    gw: { hasCourses: true, courses: text(COURSES), hasAgents: true, agentErr: true,
      hasMap: true, mapInfoData: MAPINFO } },
  { label: "poly env 成功", req: { path: "/polymas/env" }, gw: {}, deps: { envReport: { k: 1 } } },
  { label: "poly env 失败", req: { path: "/polymas/env" }, gw: {}, deps: { envErr: true } },
];

const handleGet = [];
for (const c of GET_CASES) {
  const gw = mkGw(c.gw || {});
  const deps = mkDeps(c.deps || {});
  const r = h.handleGet(gw, mkReq(c.req), deps);
  handleGet.push({ label: c.label, req: c.req, gw: c.gw || {}, deps: c.deps || {},
    expect: respOut(r) });
}

// ── 3) handlePostEarly ───────────────────────────────────────────────
const JSON_BODY = (o) => Buffer.from(JSON.stringify(o), "utf8");
const POST_CASES = [
  { label: "路径不对", path: "/v1/other", body: [] },
  { label: "需要鉴权", path: "/v1/chat/completions", body: [], apiKey: "k" },
  { label: "无 Content-Length 空体", path: "/v1/chat/completions", body: [] },
  { label: "正常", path: "/v1/chat/completions", body: [...JSON_BODY({ model: "m", tools: [] })],
    headers: { "content-length": String(JSON_BODY({ model: "m", tools: [] }).length) } },
  { label: "CL 大于体长", path: "/v1/chat/completions", body: [...JSON_BODY({ model: "m" })],
    headers: { "Content-Length": "999" } },
  { label: "CL 截断成坏 JSON", path: "/v1/chat/completions",
    body: [...JSON_BODY({ model: "m" })], headers: { "Content-Length": "3" } },
  { label: "CL 负数读全", path: "/v1/chat/completions", body: [...JSON_BODY({ model: "m" })],
    headers: { "Content-Length": "-1" } },
  { label: "非法 UTF-8", path: "/v1/chat/completions", body: [0xff, 0xfe],
    headers: { "Content-Length": "2" } },
  { label: "坏 JSON", path: "/v1/chat/completions", body: [...Buffer.from("{oops")],
    headers: { "Content-Length": "5" } },
  { label: "非 dict JSON", path: "/v1/chat/completions", body: [...Buffer.from("[1,2]")],
    headers: { "Content-Length": "5" } },
  { label: "tools 非数组（stream=1）", path: "/v1/chat/completions",
    body: [...JSON_BODY({ tools: {}, stream: true })],
    headers: { "Content-Length": String(JSON_BODY({ tools: {}, stream: true }).length) } },
  { label: "tools 非数组（stream 缺）", path: "/v1/chat/completions",
    body: [...JSON_BODY({ tools: "x" })],
    headers: { "Content-Length": String(JSON_BODY({ tools: "x" }).length) } },
];
const handlePostEarly = POST_CASES.map((c) => {
  const gw = mkGw({ apiKey: c.apiKey });
  const r = h.handlePostEarly(gw, mkReq({ method: "POST", path: c.path,
    headers: c.headers || {}, body: c.body }));
  return {
    label: c.label, path: c.path, apiKey: c.apiKey || "",
    headers: c.headers || {}, body: c.body,
    expect: {
      resp: r.resp === null ? null : respOut(r.resp),
      req: r.req === null ? null : dumps(r.req),
      logFields: r.logFields === null ? null : dumps(load(r.logFields)),
    },
  };
});

const doc = {
  headerOf, headerHas, envInt, jsonResponse, checkAuth,
  streamEmptyGuardOn, lane, clean, fmtEvents,
  handleGet, handlePostEarly,
};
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
    console.error("server_handler 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("headerOf=" + headerOf.length + " envInt=" + envInt.length +
  " jsonResponse=" + jsonResponse.length + " handleGet=" + handleGet.length +
  " handlePostEarly=" + handlePostEarly.length);
