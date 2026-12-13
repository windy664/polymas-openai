#!/usr/bin/env node
// tools/gen_gateway_upstreamclient_vectors.mjs
//
// gateway/upstreamclient 层（397 行）的期望表（**由 TS 实现产出**）。
// 传输全部脚本化：每步消费一个预置响应，并记录请求（url/timeout/body/headers）。
import { readFileSync, writeFileSync } from "node:fs";
import { PyDict, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import { createUpstreamClient } from "../src/gateway/upstreamclient.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_upstreamclient_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const res = pyLoads(text(o));
  if (!res.ok) throw new Error("bad json: " + text(o));
  return res.value;
};
const errOf = (e) => ({
  ok: false, expect: null,
  pyName: e && e.pyName ? e.pyName : "?",
  message: String(e && e.message ? e.message : e),
});
const asPy = (v) => {
  if (v === null) return null;
  if (v instanceof PyDict) return v;
  if (Array.isArray(v)) return v; // 元素已都是 PyVal / 原始值
  return load(v); // 普通对象 / 字符串
};
const dumps = (v) => pyDumps(asPy(v));

const CFG = {
  cookieFile: "/c", sidecarSsh: "s", sidecarContainer: "k", cookie: "ck", token: "tk",
  zhsuid: "z", casToken: "cas", addr: "a", modelName: "m", apiKey: null,
  timeout: 30, timeoutLong: 60, timeoutLongChars: 5, kgTimeout: 20,
  userNid: "u1", traceDir: "/tr", schoolId: "sch", credSource: "env",
};

function respOf(r) {
  return { status: r.status, headers: Object.entries(r.headers || {}), body: Buffer.from(r.body, "utf8") };
}

function makeNet(script) {
  const queue = {
    post: [...(script.post || [])],
    get: [...(script.get || [])],
    stream: [...(script.stream || [])],
  };
  const log = [];
  const take = (m) => {
    const r = queue[m].shift();
    if (r === undefined) throw new Error("no scripted " + m);
    return respOf(r);
  };
  return {
    log,
    net: {
      async post(req) {
        log.push({
          method: "post", url: req.url, timeout: req.timeout,
          body: req.body ? Buffer.from(req.body).toString("utf8") : null,
          headers: req.headers,
        });
        if (script.throwPost) throw new Error("net down");
        return take("post");
      },
      async get(url, headers, timeout) {
        log.push({ method: "get", url, timeout, body: null, headers });
        return take("get");
      },
      async stream(req) {
        log.push({
          method: "stream", url: req.url, timeout: req.timeout,
          body: req.body ? Buffer.from(req.body).toString("utf8") : null,
          headers: req.headers,
        });
        const r = take("stream");
        return { status: r.status, headers: r.headers, chunks: [r.body], close() {} };
      },
    },
  };
}

const DATA = {
  list: [
    { courseId: "课 1!*'()", courseName: "课1", termList: [{ termId: "t1" }, { termId: "" }] },
    { courseId: "c2", courseName: "课2", termList: "x" },
  ],
};

const SCENARIOS = [
  {
    label: "list_courses 成功",
    ops: [{ op: "listCourses" }],
    post: [{ status: 200, body: JSON.stringify({ code: 200, data: DATA }) }],
  },
  {
    label: "list_courses 非 list",
    ops: [{ op: "listCourses" }],
    post: [{ status: 200, body: JSON.stringify({ code: 200, data: { list: "x" } }) }],
  },
  {
    label: "list_courses 解析失败回落",
    ops: [{ op: "listCourses" }],
    post: [{ status: 500, body: "<html>oops</html>" }],
  },
  {
    label: "过期无续期",
    ops: [{ op: "listCourses" }],
    post: [{ status: 401, body: JSON.stringify({ code: 401, msg: "未登录" }) }],
  },
  {
    label: "过期续期成功重打",
    ops: [{ op: "listCourses" }],
    post: [
      { status: 401, body: JSON.stringify({ code: 401, msg: "未登录" }) },
      { status: 200, body: JSON.stringify({ code: 200, data: DATA }) },
    ],
    refresh: true,
  },
  {
    label: "过期续期失败",
    ops: [{ op: "listCourses" }],
    post: [{ status: 401, body: JSON.stringify({ code: 401, message: "m2" }) }],
    refresh: false,
  },
  {
    label: "过期续期成功但重打仍是坏 JSON",
    ops: [{ op: "listCourses" }],
    post: [
      { status: 401, body: JSON.stringify({ code: 401, msg: "m3" }) },
      { status: 502, body: "bad" },
    ],
    refresh: true,
  },
  {
    label: "agent_of_course 全链路",
    ops: [{ op: "agentOfCourse", arg: "课 1!*'()" }],
    get: [
      { status: 200, body: JSON.stringify({ data: { code: "appX" } }) },
    ],
    post: [
      { status: 200, body: JSON.stringify({ data: { appName: "名", appType: "T",
        appCategory: "C", isV5: 1 } }) },
      { status: 200, body: JSON.stringify({ code: 200, data: DATA }) },
      { status: 200, body: JSON.stringify({ data: [
        { appType: "OTHER", friendNid: "no" },
        { appType: "AUTO_SMART_ROBOT", friendNid: "f1", friendNickName: "n1" },
      ] }) },
    ],
  },
  {
    label: "agent_of_course 无 code",
    ops: [{ op: "agentOfCourse", arg: "c9" }],
    get: [{ status: 200, body: JSON.stringify({ data: {} }) }],
  },
  {
    label: "models list",
    ops: [{ op: "models", arg: "app1" }],
    get: [{ status: 200, body: JSON.stringify({ data: { models: [{ modelCode: "m" }] } }) }],
  },
  {
    label: "models 非 list",
    ops: [{ op: "models", arg: "app1" }],
    get: [{ status: 200, body: JSON.stringify({ data: { models: "x" } }) }],
  },
  {
    label: "chat_events 分块",
    ops: [{ op: "chatEvents", body: { q: 1 }, timeout: 12 }],
    stream: [{ status: 200, body:
      "event: ANSWER\ndata: {\"text\": \"你好\"}\n\n" +
      "event: ANSWER\ndata: {\"text\": \"世界\"}\n\n" +
      "event: OUT_COMPLETE\ndata: {\"text\": \"全量\"}\n\n" }],
  },
  {
    label: "chat_events 半行拼接",
    ops: [{ op: "chatEvents", body: { q: 1 }, timeout: 12 }],
    stream: [{ status: 200, body: "event: ANSWER\ndata: {\"text\": \"尾\"}" }],
  },
  {
    label: "chat_events 非 dict 载荷",
    ops: [{ op: "chatEvents", body: { q: 1 }, timeout: 12 }],
    stream: [{ status: 200, body: "event: ANSWER\ndata: [1]\n\n" }],
  },
  {
    label: "chat_once",
    ops: [{ op: "chatOnce", body: { q: 1 }, timeout: 12 }],
    stream: [{ status: 200, body:
      "event: REASONING\ndata: {\"text\": \"想\"}\n\n" +
      "event: ANSWER\ndata: {\"text\": \"答\"}\n\n" +
      "event: ERROR\ndata: {\"text\": \"e\"}\n\n" }],
  },
  {
    label: "cleanTime 读走即清",
    ops: [{ op: "setCleanTime", arg: "a" }, { op: "takeCleanTime" },
      { op: "takeCleanTime" }, { op: "setCleanTime", arg: "" }, { op: "takeCleanTime" }],
  },
  {
    label: "mapInfo 未实现",
    ops: [{ op: "mapInfo", arg: "c1" }],
  },
  {
    label: "传输错误",
    ops: [{ op: "listCourses" }],
    post: [{ status: 200, body: "{}" }],
    transportError: "post",
  },
];

async function runScenario(sc) {
  const { net, log } = makeNet({ ...sc, throwPost: sc.transportError === "post" });
  let refreshCount = 0;
  const opts = {
    post: net.post, get: net.get, stream: net.stream,
    refresh: sc.refresh === undefined ? undefined : async () => { refreshCount++; return sc.refresh; },
  };
  const client = createUpstreamClient(CFG, opts);
  const results = [];
  for (const op of sc.ops) {
    try {
      let v;
      if (op.op === "listCourses") v = await client.listCourses();
      else if (op.op === "agentOfCourse") v = await client.agentOfCourse(op.arg);
      else if (op.op === "models") v = await client.models(load(op.arg));
      else if (op.op === "chatEvents") v = Array.from(await (async () => {
        const out = []; for await (const ev of client.chatEvents(load(op.body), op.timeout)) out.push(ev);
        return out;
      })());
      else if (op.op === "chatOnce") {
        const r = await client.chatOnce(load(op.body), op.timeout);
        v = { answer: r.answer, reasoning: r.reasoning, events: r.events };
      } else if (op.op === "setCleanTime") { client.setCleanTime(op.arg); v = null; }
      else if (op.op === "takeCleanTime") v = client.takeCleanTime();
      else if (op.op === "mapInfo") v = client.mapInfo(op.arg);
      else if (op.op === "postJson") v = await client.postJson(op.path, load(op.body));
      else if (op.op === "getJson") v = await client.getJson(op.path);
      else throw new Error("unknown op " + op.op);
      results.push({ op: op.op, ok: true, expect: v === null ? null : dumps(v) });
    } catch (e) {
      results.push({ op: op.op, ...errOf(e) });
    }
  }
  return {
    label: sc.label, cfg: CFG, ops: sc.ops,
    refresh: sc.refresh === undefined ? null : sc.refresh,
    transportError: sc.transportError || null,
    throwPost: !!sc.transportError,
    post: sc.post || [], get: sc.get || [], stream: sc.stream || [],
    results,
    requests: log,
    refreshCount,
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
    console.error("gateway_upstreamclient 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("scenarios=" + scenarios.length + " ops=" +
  scenarios.reduce((n, s) => n + s.results.length, 0));
