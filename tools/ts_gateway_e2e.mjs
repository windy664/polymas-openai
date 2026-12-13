// tools/ts_gateway_e2e.mjs —— 起真 TS 网关 + 注入桩上游，用真 socket 打一遍
//
// ⭐ 验的是「HTTP 入口 + 路由 + 鉴权 + handler + Gateway 装配 + SSE 写出」这条完整链路。
//    上游传输层用**注入的内存桩**（不打真上游、不碰 8402、不读凭证）。
//    端口用 0（OS 分配）⇒ 绝不可能撞上生产 8402。
//
// 输出：一份 JSON（每个用例的 status / 关键字段），由 tools/test_ts_gateway_e2e.py 比对硬编码期望。
import { TsGateway } from "../src/gateway/gateway.ts";
import { startGateway } from "../src/main.ts";
import { configFromEnv } from "../src/upstream/config.ts";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const enc = new TextEncoder();
const dec = new TextDecoder();

function jsonResp(obj, status = 200) {
  return { status, headers: [["content-type", "application/json"]], body: enc.encode(JSON.stringify(obj)) };
}

/** ⭐ 桩上游：路径与字段照 polymas 真实形状（课程 / 学伴 / 模型 / SSE） */
function makeStub(state, opts = {}) {
  const post = async (req) => {
    const path = new URL(req.url).pathname;
    state.posts.push(path);
    if (state.auth401Once) {
      state.auth401Once = false;
      // ⭐ polymas 会话过期的**真实形状**：HTTP 200 但 code=401
      return jsonResp({ code: 401, msg: "拒绝访问，未登录!" }, 200);
    }
    if (path.endsWith("queryStudentCourse")) {
      return jsonResp({ data: { list: [{
        courseId: "C1", courseName: "测试课", courseType: "hikeAiCourse",
        classId: "K1", termList: [{ termId: "T1" }],
      }] } });
    }
    if (path.endsWith("queryAgentDetail")) {
      return jsonResp({ data: { appName: "AI学伴", appType: "AUTO_SMART_ROBOT", appCategory: "X", isV5: true } });
    }
    if (path.endsWith("agent/list")) return jsonResp({ data: [] });
    return jsonResp({ data: {} });
  };
  const get = async (url) => {
    const u = new URL(url);
    state.gets.push(u.pathname);
    if (u.pathname.endsWith("getByCourseId")) return jsonResp({ data: { code: "APP1" } });
    if (u.pathname.endsWith("model/properties")) {
      // ⚠️ 型号清单决定 splitModel 认不认得客户端请求的型号码（认不出 ⇒ 实际走默认模型）
      // ⭐ 带 reasoningEffort：上游真实记录有这个展示字段，网关据此补 capabilities.reasoning
      return jsonResp({ data: { models: opts.models ?? [
        { modelCode: "glm-5.3", modelName: "GLM", reasoningEffort: "low,medium,high" },
      ] } });
    }
    return jsonResp({ data: {} });
  };
  const stream = async (req) => {
    state.streams += 1;
    // ⭐ 记录**真正发给上游的 question**（判据纪律⑥：不能只看网关自己记的变量）
    try {
      if (req && req.body) {
        const d = JSON.parse(dec.decode(req.body));
        if (typeof d.question === "string") {
          (state.questions = state.questions || []).push(d.question);
        }
      }
    } catch { /* 拿不到就留空，判据会红 */ }
    if (state.failNext > 0) {
      state.failNext -= 1;
      throw new Error("桩上游故意失败");
    }
    // ⭐ sseQueue：每次上游调用按顺序取一段（重试用例要「第一轮坏、第二轮好」）
    const src = (state.sseQueue && state.sseQueue.length > 0)
      ? state.sseQueue.shift() : state.sseChunks;
    const chunks = (Array.isArray(src) ? src : [src]).map((s) => enc.encode(s));
    return {
      status: 200,
      headers: [],
      chunks: (async function* () { for (const c of chunks) yield c; })(),
      close: () => {},
    };
  };
  const refresh = async () => {
    state.refreshCalls = (state.refreshCalls || 0) + 1;
    return true;
  };
  // ⚠️ 默认**不带** refresh：现有场景不传 ⇒ 行为不变（桩也不会回 401）
  return opts.withRefresh === true ? { post, get, stream, refresh } : { post, get, stream };
}

function sse(events) {
  let out = "";
  for (const [name, text] of events) {
    out += "event: " + name + "\n";
    out += "data: " + JSON.stringify({ text }) + "\n\n";
  }
  return out;
}

async function call(base, path, opts = {}) {
  const res = await fetch(base + path, {
    method: opts.method ?? "GET",
    headers: opts.headers ?? {},
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
  const text = await res.text();
  return { status: res.status, text };
}

const out = {};

async function main() {
  // ⭐⭐ 纪律②：离线自检必须隔离「设备会写的每一个文件」。
  //    log 层默认路径是 ~/.local/share/polymas-openai/*.jsonl；这里的 env **故意不带 HOME**
  //    ⇒ expanduser 原样返回 "~" ⇒ 日志会写进**当前工作目录下的字面 `~` 目录**
  //    （2026-12-06 实测踩过：仓库里因此多出一个垃圾目录）。
  //    ⇒ 显式指到临时目录：既不碰生产文件，也不往仓库里写。
  const logDir = mkdtempSync(join(tmpdir(), "polymas-e2e-"));
  const env = {
    POLYMAS_ADDR: "127.0.0.1:0",
    POLYMAS_LOG_FILE: join(logDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(logDir, "requests_in.jsonl"),
    // ⭐⭐ 纪律②：speed.json 也必须隔离（2026-12-06 接上真 SpeedRegistry 之后，
    //    不隔离就会把桩的假延迟写进生产统计 —— 2026-12-02 真踩过这个坑）
    POLYMAS_SPEED_FILE: join(logDir, "speed.json"),
    POLYMAS_COOKIE: "stub-cookie",
    POLYMAS_TOKEN: "stub-token",
    POLYMAS_ZHSUID: "stub-zhsuid",
    POLYMAS_USER_NID: "U1",
    POLYMAS_SCHOOL_ID: "S1",
    POLYMAS_API_KEY: "sekret",
    POLYMAS_TRACE_DIR: "",
  };
  const cfg = configFromEnv(env);
  const state = {
    posts: [], gets: [], streams: 0, failNext: 0,
    sseChunks: [sse([["REASONING", "想一想"], ["ANSWER", "测试答复"]])],
  };
  const gw = new TsGateway(cfg, { env, upstream: undefined, upstreamOpts: makeStub(state) });
  await gw.warmup();
  const started = await startGateway({ env, port: 0, host: "127.0.0.1", gateway: gw, skipCredentials: true });
  const port = started.server.address().port;
  const base = "http://127.0.0.1:" + port;

  out.port_is_not_prod = port !== 8402;

  // ── GET ──
  const h = await call(base, "/health");
  out.health = { status: h.status, json: safeJson(h.text) };
  const e = await call(base, "/polymas/env");
  out.env = { status: e.status, json: safeJson(e.text) };
  const m = await call(base, "/polymas/models?course=" + encodeURIComponent("测试课"));
  out.models = { status: m.status, json: safeJson(m.text) };
  const nf = await call(base, "/nope");
  out.notfound = { status: nf.status };
  // ⭐ /v1/models —— opencode 这类客户端靠它选模型（2026-12-06 补的端点）
  const v1m = await call(base, "/v1/models", { headers: { Authorization: "Bearer sekret" } });
  out.v1models = { status: v1m.status, json: safeJson(v1m.text) };
  const v1n = await call(base, "/v1/models");
  out.v1models_noauth = { status: v1n.status };
  // ⭐ /polymas/courses（2026-12-06 补的端点；纪律⑤：端到端验一次，不只测函数）
  const cs = await call(base, "/polymas/courses");
  out.courses = { status: cs.status, json: safeJson(cs.text) };

  // ── 凭证续期链路（401 → refresh → 重试）──
  // ⭐ 纪律⑤：设备级开关必须端到端验一次，不能只测「函数被调用」。
  const st2 = {
    posts: [], gets: [], streams: 0, failNext: 0, auth401Once: true, refreshCalls: 0,
    sseChunks: [sse([["ANSWER", "x"]])],
  };
  const gw2 = new TsGateway(cfg, {
    env, upstream: undefined, upstreamOpts: makeStub(st2, { withRefresh: true }),
  });
  let warmErr2 = "";
  try { await gw2.warmup(); } catch (e) { warmErr2 = String(e && e.message ? e.message : e); }
  out.refresh = {
    calls: st2.refreshCalls,
    posts: st2.posts,
    warm_err: warmErr2,
  };

  // 负面：不传 refresh ⇒ 过期就**明确失败**，不许静默用空目录
  const st3 = {
    posts: [], gets: [], streams: 0, failNext: 0, auth401Once: true, refreshCalls: 0,
    sseChunks: [sse([["ANSWER", "x"]])],
  };
  const gw3 = new TsGateway(cfg, { env, upstream: undefined, upstreamOpts: makeStub(st3) });
  let warmErr3 = "";
  try { await gw3.warmup(); } catch (e) { warmErr3 = String(e && e.message ? e.message : e); }
  out.no_refresh = { calls: st3.refreshCalls, posts: st3.posts.length, warm_err: warmErr3 };

  // ── 鉴权 ──
  const noauth = await call(base, "/v1/chat/completions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "你好" }] },
  });
  out.noauth = { status: noauth.status };

  const AUTH = { "Content-Type": "application/json", Authorization: "Bearer sekret" };

  // ── 非流式 ──
  const r1 = await call(base, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "你好" }] },
  });
  out.nonstream = { status: r1.status, json: safeJson(r1.text) };

  // ── 流式 ──
  const r2 = await call(base, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true, messages: [{ role: "user", content: "你好" }] },
  });
  out.stream = { status: r2.status, hasDone: r2.text.indexOf("data: [DONE]") >= 0,
    hasAnswer: r2.text.indexOf("测试答复") >= 0, hasReasoning: r2.text.indexOf("想一想") >= 0 };

  // ── agent 模式（带 tools ⇒ 上游给 tool_call）──
  // ⭐ 协议 v2：上游吐 <tool> 标签块（不是 JSON 了）
  state.sseChunks = [sse([["ANSWER",
    "<tool name=\"read\">\n<arg name=\"filePath\">a.txt</arg>\n</tool>",
  ]])];
  const r3 = await call(base, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: {
      model: "polymas/测试课/glm-5.3",
      messages: [{ role: "user", content: "读 a.txt" }],
      tools: [{ type: "function", function: { name: "read", description: "读文件",
        parameters: { type: "object", properties: { filePath: { type: "string" } } } } }],
    },
  });
  out.agent = { status: r3.status, json: safeJson(r3.text) };

  // ── 坏输入 ──
  const r5 = await call(base, "/v1/chat/completions", {
    method: "POST", headers: AUTH, body: { model: "x", messages: [], tools: "nope" },
  });
  out.badtools = { status: r5.status };
  const badjson = await fetch(base + "/v1/chat/completions", {
    method: "POST", headers: AUTH, body: "{not json",
  });
  out.badjson = { status: badjson.status };
  const wrongpath = await call(base, "/v1/other", { method: "POST", headers: AUTH, body: {} });
  out.wrongpath = { status: wrongpath.status };

  // ── 熔断：连续 3 次上游失败 ⇒ 第 4 次应 502 且报「上游暂时不可用」 ──
  state.sseChunks = [sse([["ANSWER", "x"]])];
  state.failNext = 3;
  const codes = [];
  let lastText = "";
  for (let i = 0; i < 4; i++) {
    const r = await call(base, "/v1/chat/completions", {
      method: "POST", headers: AUTH,
      body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "你好" }] },
    });
    codes.push(r.status);
    lastText = r.text;
  }
  out.breaker = { codes, lastText };

  // ⭐ 纪律② 自证：日志落在隔离目录里，且仓库里不许出现字面 `~` 目录
  // ⭐ 把机读日志的路径交给判据（判据自己读、自己数，不引用被测模块的任何常量）
  out.log_req_path = env.POLYMAS_LOG_FILE;

  out.log_isolation = {
    in_tmp: logDir.startsWith(tmpdir()),
    req_written: existsSync(env.POLYMAS_LOG_FILE),
    in_written: existsSync(env.POLYMAS_REQLOG_FILE),
    literal_tilde_dir: existsSync(join(process.cwd(), "~")),
  };

  // ⭐ speed.json：真跑过请求之后必须有内容（否则又是 no-op「看起来有、实际没有」）
  let speedStats = null;
  try {
    const raw = readFileSync(env.POLYMAS_SPEED_FILE, "utf8");
    speedStats = (JSON.parse(raw) || {}).stats || null;
  } catch { speedStats = null; }
  out.speed = {
    in_tmp: env.POLYMAS_SPEED_FILE.startsWith(tmpdir()),
    written: existsSync(env.POLYMAS_SPEED_FILE),
    stats: speedStats,
  };

  // ── Kimi 原生历史开关（⭐ 纪律⑤：设备级开关必须端到端验一次，不能只测「函数被调用」）──
  //    起第二个网关实例：env 开 on、模型 kimi-k3.1-pro、带历史（assistant tool_calls + tool 结果）
  //    ⇒ 上游真正收到的 question（从 trace 读）必须是原生 XTML 块，且日志里 kimi_hist=on。
  const kimiDir = mkdtempSync(join(tmpdir(), "polymas-kimi-"));
  const envK = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(kimiDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(kimiDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(kimiDir, "speed.json"),
    POLYMAS_TRACE_DIR: join(kimiDir, "trace"),
    POLYMAS_KIMI_NATIVE_HISTORY: "on",
  });
  const stK = { posts: [], gets: [], streams: 0, failNext: 0,
    sseChunks: [sse([["ANSWER", "好的"]])] };
  const gwK = new TsGateway(configFromEnv(envK), {
    env: envK, upstream: undefined,
    // ⭐ 桩必须上报 kimi 型号：splitModel 只认上游清单里的型号码，
    //    认不出时请求实际走默认模型 ⇒ 那时**不该**按 kimi 转历史（判据场景要真实）
    upstreamOpts: makeStub(stK, { models: [{ modelCode: "kimi-k3.1-pro", modelName: "Kimi" }] }),
  });
  await gwK.warmup();
  const startedK = await startGateway({
    env: envK, port: 0, host: "127.0.0.1", gateway: gwK, skipCredentials: true,
  });
  const baseK = "http://127.0.0.1:" + startedK.server.address().port;
  const hK = await call(baseK, "/health");
  const rK = await call(baseK, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: {
      model: "polymas/测试课/kimi-k3.1-pro",
      messages: [
        { role: "user", content: "第一句" },
        { role: "assistant", content: "", tool_calls: [{ id: "c1", type: "function",
          function: { name: "read", arguments: '{"filePath":"a.txt"}' } }] },
        { role: "tool", tool_call_id: "c1", content: "文件内容" },
        { role: "user", content: "继续" },
      ],
      tools: [{ type: "function", function: { name: "read", description: "读文件",
        parameters: { type: "object", properties: { filePath: { type: "string" } },
          required: ["filePath"] } } }],
    },
  });
  let kimiQuestion = "";
  try {
    const rawT = readFileSync(join(envK.POLYMAS_TRACE_DIR, "upstream.jsonl"), "utf8");
    for (const line of rawT.split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.kind === "question") kimiQuestion = String(d.text || "");
      } catch { /* 坏行忽略 */ }
    }
  } catch { kimiQuestion = ""; }
  let kimiLog = null;
  try {
    const rawL = readFileSync(envK.POLYMAS_LOG_FILE, "utf8");
    for (const line of rawL.split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") kimiLog = d;
      } catch { /* 坏行忽略 */ }
    }
  } catch { kimiLog = null; }
  out.kimi = {
    health: safeJson(hK.text),
    status: rK.status,
    question: kimiQuestion,
    log: kimiLog,
  };
  startedK.server.close();

  // ── 「答复不可用 ⇒ 上游重发一次」（⭐ 纪律⑤：设备级开关必须端到端验一次）──
  const retryDir = mkdtempSync(join(tmpdir(), "polymas-retry-"));
  const envR = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(retryDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(retryDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(retryDir, "speed.json"),
    POLYMAS_TRACE_DIR: join(retryDir, "trace"),
    POLYMAS_BROKEN_RETRY: "on",
  });
  const brokenChunk = sse([["ANSWER", "<tool name=\"read\">\n<arg name=\"filePath\">a.txt"]]);
  const goodChunk = sse([["ANSWER",
    "<tool name=\"read\">\n<arg name=\"filePath\">a.txt</arg>\n</tool>"]]);
  const missChunk = sse([["ANSWER",
    "<tool name=\"write\">\n<arg name=\"path\">a.txt</arg>\n</tool>"]]);
  const okWriteChunk = sse([["ANSWER",
    "<tool name=\"write\">\n<arg name=\"path\">a.txt</arg>\n<arg name=\"content\">hi</arg>\n</tool>"]]);
  const stR = { posts: [], gets: [], streams: 0, failNext: 0, sseChunks: [goodChunk], sseQueue: [] };
  const gwR = new TsGateway(configFromEnv(envR), {
    env: envR, upstream: undefined, upstreamOpts: makeStub(stR),
  });
  await gwR.warmup();
  const startedR = await startGateway({
    env: envR, port: 0, host: "127.0.0.1", gateway: gwR, skipCredentials: true,
  });
  const baseR = "http://127.0.0.1:" + startedR.server.address().port;
  const hR = await call(baseR, "/health");

  const toolsRead = [{ type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: { filePath: { type: "string" } },
      required: ["filePath"] } } }];
  const toolsWrite = [{ type: "function", function: { name: "write", description: "写文件",
    parameters: { type: "object", properties: { path: { type: "string" }, content: { type: "string" } },
      required: ["path", "content"] } } }];

  // [11a] 非流式：第一轮块没收尾 ⇒ 重发 ⇒ 第二轮好块
  stR.sseQueue = [brokenChunk, goodChunk];
  stR.streams = 0;
  const rR1 = await call(baseR, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsRead },
  });
  const streamsA = stR.streams;

  // [11b] 流式：同样第一轮坏、第二轮好
  stR.sseQueue = [brokenChunk, goodChunk];
  stR.streams = 0;
  const rR2 = await call(baseR, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  const streamsB = stR.streams;

  // [11c] 缺必填参数 ⇒ 同样重发（第一轮 write 只有 path）
  stR.sseQueue = [missChunk, okWriteChunk];
  stR.streams = 0;
  const rR3 = await call(baseR, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "写 a.txt" }],
      tools: toolsWrite },
  });
  const streamsC = stR.streams;

  const logR = [];
  try {
    for (const line of readFileSync(envR.POLYMAS_LOG_FILE, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") logR.push(d);
      } catch { /* 坏行忽略 */ }
    }
  } catch { /* 没写日志也算信息，判据会红 */ }
  const traceRetry = [];
  const traceQuestion = [];
  try {
    for (const line of readFileSync(join(envR.POLYMAS_TRACE_DIR, "upstream.jsonl"), "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.kind === "retry") traceRetry.push(String(d.text || ""));
        if (d && d.kind === "question") traceQuestion.push(String(d.text || ""));
      } catch { /* 坏行忽略 */ }
    }
  } catch { /* 同上 */ }

  out.retry = {
    health: safeJson(hR.text),
    nonstream: { status: rR1.status, json: safeJson(rR1.text), streams: streamsA },
    stream: { status: rR2.status, text: rR2.text, streams: streamsB },
    missing: { status: rR3.status, json: safeJson(rR3.text), streams: streamsC },
    log: logR,
    trace_retry: traceRetry,
    trace_question: traceQuestion,
    // ⭐ 真正发给上游的 question（三次请求 × 2 次 = 6 条）
    questions: stR.questions || [],
  };
  startedR.server.close();

  // ── [11e] 上游零字节（2026-12-07 生产：静默关流，14 条 180s 空答复）⇒ 必须纳入重发 ──
  // ⭐ 纪律⑤：这是**新触发条件 + 生产症状本身**，不端到端验一次不许上生产。
  const emptyDir = mkdtempSync(join(tmpdir(), "polymas-empty-"));
  const envE = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(emptyDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(emptyDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(emptyDir, "speed.json"),
    POLYMAS_TRACE_DIR: join(emptyDir, "trace"),
    POLYMAS_BROKEN_RETRY: "on",
  });
  const emptyChunk = sse([]); // 上游一个事件都不给
  const stE = { posts: [], gets: [], streams: 0, failNext: 0, sseChunks: [goodChunk], sseQueue: [] };
  const gwE = new TsGateway(configFromEnv(envE), {
    env: envE, upstream: undefined, upstreamOpts: makeStub(stE),
  });
  await gwE.warmup();
  const startedE = await startGateway({
    env: envE, port: 0, host: "127.0.0.1", gateway: gwE, skipCredentials: true,
  });
  const baseE = "http://127.0.0.1:" + startedE.server.address().port;
  const hE = await call(baseE, "/health");

  // ⭐⭐ 非流式必须先给**两轮**空：gateway.ask 自带一轮重打（isBadAnswer 第一条就是 isEmptyAnswer），
  //     只给一轮空会被它吃掉 ⇒ chat.ts 永远见不到空答复，broken_retry 也就不会触发（日志四个字段全空）。
  //     生产真实形状是「内部两轮都空」⇒ 第三枪才轮到 chat.ts 的 broken_retry。
  stE.sseQueue = [emptyChunk, emptyChunk, goodChunk];
  stE.streams = 0;
  const rE1 = await call(baseE, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsRead },
  });
  const streamsE1 = stE.streams;

  // ⭐ 流式走 gw.askStream（**没有**内部重打）⇒ 一轮空就能落到 stream.ts 的 broken_retry
  stE.sseQueue = [emptyChunk, goodChunk];
  stE.streams = 0;
  const rE2 = await call(baseE, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  const streamsE2 = stE.streams;

  const logE = [];
  try {
    for (const line of readFileSync(envE.POLYMAS_LOG_FILE, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") logE.push(d);
      } catch { /* 坏行忽略 */ }
    }
  } catch { /* 没写日志也算信息，判据会红 */ }
  out.retry_empty = {
    health: safeJson(hE.text),
    nonstream: { status: rE1.status, json: safeJson(rE1.text), streams: streamsE1 },
    stream: { status: rE2.status, text: rE2.text, streams: streamsE2 },
    log: logE,
    questions: stE.questions || [],
  };
  startedE.server.close();

  // ── [11f] 解析失败（模型本来要调工具、块没写完整）+ 重发也没救回 ⇒ 这条消息**不许往下游发** ──
  // ⭐⭐ 2026-12-07 用户要求：先自动修 → 修不好才重发 → 仍然坏 ⇒ 不发。
  //    生产实证：40 条 proto_broken=1 且 tool_calls=0，其中 32 条是 200 + 残片正文（opencode 只看到文本）。
  const refuseDir = mkdtempSync(join(tmpdir(), "polymas-refuse-"));
  const envF = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(refuseDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(refuseDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(refuseDir, "speed.json"),
    POLYMAS_TRACE_DIR: join(refuseDir, "trace"),
    POLYMAS_BROKEN_RETRY: "on",
  });
  // ⚠️ 坏块里**带一段正文**（生产的 32 条就是这种：残片正文 + 零工具调用）
  const brokenTextChunk = sse([["ANSWER",
    "我先看看文件。\n<tool name=\"read\">\n<arg name=\"filePath\">a.txt"]]);
  const stF = { posts: [], gets: [], streams: 0, failNext: 0,
    sseChunks: [brokenTextChunk], sseQueue: [] };
  const gwF = new TsGateway(configFromEnv(envF), {
    env: envF, upstream: undefined, upstreamOpts: makeStub(stF),
  });
  await gwF.warmup();
  const startedF = await startGateway({
    env: envF, port: 0, host: "127.0.0.1", gateway: gwF, skipCredentials: true,
  });
  const baseF = "http://127.0.0.1:" + startedF.server.address().port;

  stF.sseQueue = [brokenTextChunk, brokenTextChunk];
  stF.streams = 0;
  const rF1 = await call(baseF, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsRead },
  });
  const streamsF1 = stF.streams;

  stF.sseQueue = [brokenTextChunk, brokenTextChunk];
  stF.streams = 0;
  const rF2 = await call(baseF, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  const streamsF2 = stF.streams;

  const logF = [];
  try {
    for (const line of readFileSync(envF.POLYMAS_LOG_FILE, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") logF.push(d);
      } catch { /* 坏行忽略 */ }
    }
  } catch { /* 没写日志也算信息，判据会红 */ }
  out.refuse_broken = {
    nonstream: { status: rF1.status, text: rF1.text, streams: streamsF1 },
    stream: { status: rF2.status, text: rF2.text, streams: streamsF2 },
    log: logF,
    questions: stF.questions || [],
  };
  startedF.server.close();

  // [11d] 开关缺省（off）⇒ **不许**重发：上游只被打 1 次
  const offDir = mkdtempSync(join(tmpdir(), "polymas-retryoff-"));
  const envO = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(offDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(offDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(offDir, "speed.json"),
    POLYMAS_TRACE_DIR: join(offDir, "trace"),
  });
  const stO = { posts: [], gets: [], streams: 0, failNext: 0,
    sseChunks: [brokenChunk], sseQueue: [brokenChunk] };
  const gwO = new TsGateway(configFromEnv(envO), {
    env: envO, upstream: undefined, upstreamOpts: makeStub(stO),
  });
  await gwO.warmup();
  const startedO = await startGateway({
    env: envO, port: 0, host: "127.0.0.1", gateway: gwO, skipCredentials: true,
  });
  const baseO = "http://127.0.0.1:" + startedO.server.address().port;
  const hO = await call(baseO, "/health");
  const rO = await call(baseO, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsRead },
  });
  let logO = null;
  try {
    for (const line of readFileSync(envO.POLYMAS_LOG_FILE, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") logO = d;
      } catch { /* 坏行忽略 */ }
    }
  } catch { logO = null; }
  out.retry_off = {
    health: safeJson(hO.text),
    status: rO.status,
    text: rO.text,
    streams: stO.streams,
    log: logO,
  };
  startedO.server.close();

  // ── [12] 上游思考缺省不截断（⭐ 纪律⑤：行为变更必须端到端验一次）──
  const rDir = mkdtempSync(join(tmpdir(), "polymas-reason-"));
  const envL = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(rDir, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(rDir, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(rDir, "speed.json"),
  });
  const stL = { posts: [], gets: [], streams: 0, failNext: 0,
    sseChunks: [sse([["REASONING", "思".repeat(50000)], ["ANSWER", "好"]])] };
  const gwL = new TsGateway(configFromEnv(envL), {
    env: envL, upstream: undefined, upstreamOpts: makeStub(stL),
  });
  await gwL.warmup();
  const startedL = await startGateway({
    env: envL, port: 0, host: "127.0.0.1", gateway: gwL, skipCredentials: true,
  });
  const baseL = "http://127.0.0.1:" + startedL.server.address().port;
  const rL = await call(baseL, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "你好" }] },
  });
  let reasoningChars = 0;
  for (const line of (rL.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.reasoning_content === "string") {
        reasoningChars += delta.reasoning_content.length;
      }
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.reasoning_long = {
    status: rL.status,
    reasoning_chars: reasoningChars,
    hasDone: (rL.text || "").indexOf("data: [DONE]") >= 0,
  };
  startedL.server.close();

  // ── [13] 有工具调用时块外正文不许丢（⭐ 纪律⑤⑥：判据必须打在**客户端收到的结果**上，
  //        只验 diag.answer_text 属于「单元判据只测函数被调用」，变异 chat.ts/stream.ts 抓不到）──
  const dirKeep = mkdtempSync(join(tmpdir(), "polymas-keeptext-"));
  const envKeep = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(dirKeep, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(dirKeep, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(dirKeep, "speed.json"),
  });
  const KEEP_TEXT = "结论：已经搞定了。";
  const chunkKeep = sse([["ANSWER",
    KEEP_TEXT + "\n<tool name=\"read\">\n<arg name=\"filePath\">a.txt</arg>\n</tool>"]]);
  const stKeep = { posts: [], gets: [], streams: 0, failNext: 0, sseChunks: [chunkKeep] };
  const gwKeep = new TsGateway(configFromEnv(envKeep), {
    env: envKeep, upstream: undefined, upstreamOpts: makeStub(stKeep),
  });
  await gwKeep.warmup();
  const startedKeep = await startGateway({
    env: envKeep, port: 0, host: "127.0.0.1", gateway: gwKeep, skipCredentials: true,
  });
  const baseKeep = "http://127.0.0.1:" + startedKeep.server.address().port;
  const toolsKeep = [{ type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: { filePath: { type: "string" } },
      required: ["filePath"] } } }];
  const rKeep1 = await call(baseKeep, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsKeep },
  });
  const rKeep2 = await call(baseKeep, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsKeep },
  });
  // 流式：把 content 增量拼起来 + 数 tool_call 帧
  let streamContent = "";
  const streamFrames = [];
  for (const line of (rKeep2.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.content === "string") streamContent += delta.content;
      if (Array.isArray(delta.tool_calls)) {
        for (const tc of delta.tool_calls) streamFrames.push(tc);
      }
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.keep_text = {
    nonstream: { status: rKeep1.status, json: safeJson(rKeep1.text) },
    stream: {
      status: rKeep2.status,
      content: streamContent,
      frames: streamFrames,
      hasDone: (rKeep2.text || "").indexOf("data: [DONE]") >= 0,
    },
  };
  startedKeep.server.close();

  // ── [14] 上游退化输出：成片 `</｜DSML｜>`（2026-12-13 生产事故）──
  //   修前实测（18000 个标签）：解析层判 text 且**整坨当正文**下发；入站清洗 n=0 ⇒ 存历史 ⇒ 自我强化。
  //   ⭐ 纪律⑤⑥：判据打在**客户端收到的字节**上（流式 + 非流式各一条）。
  const dirLoop = mkdtempSync(join(tmpdir(), "polymas-loop-"));
  const envLoop = Object.assign({}, env, {
    POLYMAS_LOG_FILE: join(dirLoop, "requests.jsonl"),
    POLYMAS_REQLOG_FILE: join(dirLoop, "requests_in.jsonl"),
    POLYMAS_SPEED_FILE: join(dirLoop, "speed.json"),
    POLYMAS_TRACE_DIR: join(dirLoop, "trace"),
  });
  const LOOP_REAL = "结论：文件读完了。";
  // 思考通道那条用例的前缀（正文与思考必须分得开，否则判据分不清塌陷打在哪条通道）
  const LOOP_REASON_PREFIX = "思考开头。";
  const LOOP_REASON_N = 100;
  const LOOP_B = String.fromCharCode(0xFF5C);
  const LOOP_CL = "</" + LOOP_B + "DSML" + LOOP_B + ">";
  const loopChunk = sse([["ANSWER", LOOP_REAL + "\n" + LOOP_CL.repeat(2000)]]);
  const stLoop = { posts: [], gets: [], streams: 0, failNext: 0, sseChunks: [loopChunk], sseQueue: [] };
  const gwLoop = new TsGateway(configFromEnv(envLoop), {
    env: envLoop, upstream: undefined, upstreamOpts: makeStub(stLoop),
  });
  await gwLoop.warmup();
  const startedLoop = await startGateway({
    env: envLoop, port: 0, host: "127.0.0.1", gateway: gwLoop, skipCredentials: true,
  });
  const baseLoop = "http://127.0.0.1:" + startedLoop.server.address().port;
  const rLoop1 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", messages: [{ role: "user", content: "读 a.txt" }],
      tools: toolsRead },
  });
  const rLoop2 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  // 流式：把 content 增量拼起来（客户端真正看到的正文）
  let loopContent = "";
  for (const line of (rLoop2.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.content === "string") loopContent += delta.content;
    } catch { /* 非 JSON 帧忽略 */ }
  }
  // ── [14b] 同一条事故的**思考通道**（2026-12-13 二次事故：用户报「还在无限吐 DSML」）──
  //   旧行为：思考只做 stripProviderDecoration 就推给客户端 ⇒ 客户端存历史 ⇒ 毒饵回流；
  //   熔断也只看正文 ⇒ 真·无限流照样挂 400 秒以上。这一格验「思考也塌陷」。
  //   ⚠️ 用 100 个（< 熔断阈值 512）⇒ 只塌陷不熔断，正文照常到，两条通道的判据互不混。
  const loopReasonChunk = sse([
    ["REASONING", LOOP_REASON_PREFIX + LOOP_CL.repeat(LOOP_REASON_N)],
    ["ANSWER", LOOP_REAL],
  ]);
  stLoop.sseChunks = [loopReasonChunk];
  const rLoop3 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  let loopReason = "";
  let loopReasonBody = "";
  for (const line of (rLoop3.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.reasoning_content === "string") loopReason += delta.reasoning_content;
      if (typeof delta.content === "string") loopReasonBody += delta.content;
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.stray_closers_reasoning = {
    status: rLoop3.status,
    text: rLoop3.text,
    reasoning: loopReason,
    content: loopReasonBody,
    hasDone: (rLoop3.text || "").indexOf("data: [DONE]") >= 0,
  };

  // ── [14c] 同一事故的**非流式**路径（chat.ts 的 reasoning 组装）──
  //   ⚠️ 非流式没有「流式缓冲」可借，塌陷是在组装 reasoning_content 那一步做的 ⇒ 必须单独钉。
  const rLoop4 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3",
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  out.stray_closers_reasoning_nonstream = {
    status: rLoop4.status,
    json: safeJson(rLoop4.text),
    text: rLoop4.text,
  };

  // ── [14d] 思考通道**超熔断阈值**（600 ≥ 512）：熔断器必须连思考一起数 ──
  //   期望：停止读上游 ⇒ 正文为空 ⇒ 如实 502（而不是让客户端挂在那儿看「无限的」标签）
  const LOOP_REASON_BIG = 600;
  stLoop.sseChunks = [sse([
    ["REASONING", LOOP_REASON_PREFIX + LOOP_CL.repeat(LOOP_REASON_BIG)],
    ["ANSWER", LOOP_REAL],
  ])];
  const rLoop5 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  out.stray_closers_reasoning_cut = {
    status: rLoop5.status,
    text: rLoop5.text,
    hasDone: (rLoop5.text || "").indexOf("data: [DONE]") >= 0,
  };

  // ── [14f] 「标签汤」（2026-12-13 二次事故的真形状）──
  //   实证：客户端历史里那条 assistant 消息 7,490 字里 352 个 —— 闭合标签与**残片**交替：
  //     </｜DSML｜> ⏎ <｜DSML｜ calls> ⏎ ｜DSML｜> …
  //   旧规则只认闭合标签、且中间只许空白 ⇒ 一个都抓不到，整锅端给客户端。
  const SOUP_OPEN = "<" + LOOP_B + "DSML" + LOOP_B + " calls>";
  const SOUP_FRAG = LOOP_B + "DSML" + LOOP_B + ">";
  // ⭐ 2026-12-13 用户发现的新变体：`</爪DSML>`（即 `</(文字)DSML>`）—— 夹一个垃圾字也要认
  const SOUP_JUNK = "</爪DSML>";
  const SOUP_GROUP = [LOOP_CL, SOUP_OPEN, SOUP_JUNK, SOUP_FRAG].join("\n");
  const SOUP_REP = 50; // 每组 4 个退化记号 ⇒ 共 200 个
  stLoop.sseChunks = [sse([
    ["ANSWER", LOOP_REAL + "\n" + Array.from({ length: SOUP_REP }, () => SOUP_GROUP).join("\n")],
  ])];
  const rLoop6 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  let soupContent = "";
  for (const line of (rLoop6.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.content === "string") soupContent += delta.content;
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.stray_closers_soup = {
    status: rLoop6.status,
    text: rLoop6.text,
    content: soupContent,
    hasDone: (rLoop6.text || "").indexOf("data: [DONE]") >= 0,
  };

  // ── [16] 合法三层嵌套调用（calls > invoke > parameter）结尾天然是 3 个连续闭合 ──
  //    ⭐⭐ 2026-12-13 三次事故的**真凶**：按「连片 ≥3 就删」会把这三个合法收口吃掉
  //    ⇒ 解析判 native_truncated ⇒ 502。现在按嵌套深度判孤儿，合法收口必须原样保留。
  stLoop.sseChunks = [sse([
    ["ANSWER",
      "<" + LOOP_B + "DSML" + LOOP_B + " calls>\n" +
      "<" + LOOP_B + "DSML" + LOOP_B + " invoke name=\"read\">\n" +
      "<" + LOOP_B + "DSML" + LOOP_B + " parameter name=\"filePath\">a.txt" + LOOP_CL + "\n" +
      LOOP_CL + "\n" + LOOP_CL],
  ])];
  stLoop.sseQueue = [];
  const rLoop7 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  let nestedFrames = [];
  for (const line of (rLoop7.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (Array.isArray(delta.tool_calls)) for (const tc of delta.tool_calls) nestedFrames.push(tc);
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.nested_call = {
    status: rLoop7.status,
    text: rLoop7.text,
    frames: nestedFrames,
    hasDone: (rLoop7.text || "").indexOf("data: [DONE]") >= 0,
  };

  // ── [14g] 「空开标签汤」：只有开标签、一个闭合都没有、也没有残片 ──
  //   2026-12-13 15:30 用户在客户端实测到的形状（21,160 字里 1,719 个开标签）：
  //     <｜DSML｜> ⏎ <｜DSML｜ calls> ⏎ <｜DSML｜> ⏎ ⏎ …
  //   旧两条规则都不抓：没有闭合标签可数、也没有残片可判 ⇒ 整锅进正文。
  const OPEN_SOUP_ONE = "<" + LOOP_B + "DSML" + LOOP_B + ">";
  const OPEN_SOUP_REP = 50; // 每组 3 个开标签 ⇒ 150 个
  stLoop.sseChunks = [sse([
    ["ANSWER", LOOP_REAL + "\n" + Array.from({ length: OPEN_SOUP_REP },
      () => [OPEN_SOUP_ONE, SOUP_OPEN, OPEN_SOUP_ONE].join("\n")).join("\n\n")],
  ])];
  const rLoop8 = await call(baseLoop, "/v1/chat/completions", {
    method: "POST", headers: AUTH,
    body: { model: "polymas/测试课/glm-5.3", stream: true,
      messages: [{ role: "user", content: "读 a.txt" }], tools: toolsRead },
  });
  let openSoupContent = "";
  for (const line of (rLoop8.text || "").split("\n")) {
    if (!line.startsWith("data: ")) continue;
    const body = line.slice(6).trim();
    if (body === "[DONE]") continue;
    try {
      const d = JSON.parse(body);
      const delta = ((d.choices || [])[0] || {}).delta || {};
      if (typeof delta.content === "string") openSoupContent += delta.content;
    } catch { /* 非 JSON 帧忽略 */ }
  }
  out.stray_open_soup = {
    status: rLoop8.status,
    text: rLoop8.text,
    content: openSoupContent,
    hasDone: (rLoop8.text || "").indexOf("data: [DONE]") >= 0,
  };

  const logLoop = [];
  try {
    for (const line of readFileSync(envLoop.POLYMAS_LOG_FILE, "utf8").split("\n")) {
      if (!line.trim()) continue;
      try {
        const d = JSON.parse(line);
        if (d && d.event === "request") logLoop.push(d);
      } catch { /* 坏行忽略 */ }
    }
  } catch { /* 没写日志也算信息，判据会红 */ }
  out.stray_closers = {
    nonstream: { status: rLoop1.status, json: safeJson(rLoop1.text), streams: stLoop.streams },
    stream: {
      status: rLoop2.status, text: rLoop2.text, content: loopContent,
      hasDone: (rLoop2.text || "").indexOf("data: [DONE]") >= 0,
    },
    log: logLoop,
  };
  startedLoop.server.close();

  started.server.close();
  process.stdout.write(JSON.stringify(out) + "\n");
}

function safeJson(t) {
  try { return JSON.parse(t); } catch { return null; }
}

main().catch((e) => {
  process.stderr.write("e2e 崩了：" + String(e && e.stack || e) + "\n");
  process.exit(3);
});
