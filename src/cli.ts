// cli.ts —— 对拍入口（tools/diff_ts_py.py 调它）
//   node src/cli.ts --batch corpus/index.json   ⇒ stdout 一个 JSON：{id: {kind, calls|text, diag}}
//   node src/cli.ts --parse <file>              ⇒ 单条（调试用）
import { readFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";
import { parseAgentReplySafe } from "./protocol/index.ts";
import { pyLoads, type PyVal, PyDict, PyNum, pyDumps } from "./protocol/pyjson.ts";
import { buildAgentQuestion, buildPlainQuestion, formatEnvFacts, pickQuest, pyStr } from "./prompt/index.ts";
import { configFromEnv, isConfigError, timeoutFor, type Env } from "./upstream/config.ts";
import { buildHeaders, type HeaderList } from "./upstream/headers.ts";
import { buildChatBody, systemPrompt } from "./upstream/body.ts";
import {
  buildPostRequest,
  buildStreamRequest,
  isAuthExpired,
  jsonOrSse,
  postJson,
  type HttpResponse,
  type PostRequest,
} from "./upstream/http.ts";
import { parseSseChunks, chatOnce } from "./upstream/sse.ts";
import { CLOUD_API, CHAT_PATH, DEFAULT_MODEL } from "./upstream/consts.ts";
import {
  cookieValue,
  defaultWriteCookieFile,
  isCredentialsError,
  isNonDictPayloadError,
  jwtField,
  loadCookieFile,
  loadCredentials,
  uinfoField,
} from "./upstream/creds.ts";
import { pyDecodeUtf8Replace, pySplitlines, pyUnquote } from "./upstream/pytext.ts";
// ── 阶段 4a：响应帧 / token 估算 / 日志层（全部纯函数，零网络）──────────────
import { pyLen, pySorted } from "./protocol/pyjson.ts";
import { pyDump, pyFloatRepr, encodeUtf8Strict, type DumpVal } from "./openai/pydump.ts";
import {
  openaiChunk, openaiDone, openaiFinish, openaiUsageChunk, openaiToolCallChunk,
  toOpenaiStream, chunkByCodePoints,
} from "./openai/frames.ts";
import { withHeartbeat, type HbKind, type HbQueue } from "./openai/heartbeat.ts";
import { estimateTokens, estimateTokensOf, usageFor } from "./openai/tokens.ts";
import {
  defaultPath, contentEnabled, fullEnabled, incomingPath, rotate, human, shape,
  summarizeBody, event, request, incoming, setReasoningCapProvider,
  resetReasoningCapProvider, pyScale, PyError, type EnvLike,
} from "./log/index.ts";
import {
  existsSync, mkdirSync, readdirSync, rmSync, statSync, writeFileSync,
  openSync, closeSync, renameSync,
} from "node:fs";
// ── 阶段 4b：思考链闸门 / 草稿剥离 / 一次性清洗 / tool_calls 构造 ──
import {
  ReasoningGate, stripReasoningDrafts, sanitizeReasoning, toolCallsOf,
} from "./reasoning/gate.ts";
// ── 阶段 4b-2：响应外壳 / 鉴权 / GET 路由 / POST 早退 ──
import {
  handleGet, handlePostEarly, envInt,
  type Gateway, type Deps, type Request, type Response,
} from "./server/handler.ts";
// ── 阶段 4b-3：非流式正文 ──
import {
  handleChatNonStream, type ChatGateway, type ChatDeps,
} from "./server/chat.ts";
// ── 阶段 5：速度统计（⚠️ TS 网关不做自动选择：只有判据在用，见 speed.ts 头部）──
import {
  SpeedRegistry, bucketOf, bucketLabel, pickWith,
  defaultPath as speedDefaultPath, enabled as speedEnabled,
  type SV, type SpeedIo,
} from "./catalog/speed.ts";
// ── 阶段 5b：课程目录 / 模型清单（跨学期稳定别名）──
import {
  pinyinInitial, pinyinInitials, stripTerm, courseStableKey, courseItems,
  buildCourseAliases, buildCourseIndex, buildModelAliases, buildCombinedAliases,
  splitModelCode, tierFilePath, loadTiers, modelTier, splitByTier, pickModel,
  pickFlagship, pyIsDigit, newTierCache, CatalogPyError, truthy,
  decodeUtf8Strict, realCatalogIo,
  type CatalogIo, type TierCache, type SV as CatSV,
} from "./catalog/catalog.ts";
import { gbCode, gbScan, gbTableDump } from "./catalog/gb2312.ts";
// ── 阶段 5c：显式选路（model 字段 → 课程 + 上游模型；课程 → 上游 target）──
import {
  buildStaticAliases, kgAssistantModels, aliasTable, matchModelCode, splitModel,
  resolveTarget, catalogAssemble, upstreamModelCodes, upstreamModels,
  type SelectIo,
} from "./gateway/select.ts";
// ── 阶段 5d-1：Gateway 运行时层（熔断 / 超时分档 / trace / 流事件 / cleanTime）──
import {
  newBreaker, breakerOpen, breakerFail, breakerOk, breakerErrorMsg,
  newTlsBox, setCleanTime, takeCleanTime, forwardCleanTime,
  resetStreamEvents, noteStreamEvent, takeStreamEvents,
  gatewayTimeoutFor, longCtx, cfgTimeoutFor, traceMaxBytes, traceWrite,
  type GatewayCfg, type TraceIo, type UpstreamLike,
} from "./gateway/runtime.ts";
// ── 阶段 4b-4：流式正文 ──
import {
  handleChatStream, ClientGoneError, PyNamedError,
  type StreamDeps, type StreamEvent, type StreamGateway, type StreamSink,
} from "./server/stream.ts";

/** Python dict[str, str] ⇒ Map（保住插入序；非字符串值按 Python str() 落成字符串） */
function pyDictToStrMap(d: PyDict): Map<string, string> {
  const m = new Map<string, string>();
  for (const k of d.keys) {
    const v = d.map.get(k) as PyVal;
    m.set(k, typeof v === "string" ? v : pyStr(v));
  }
  return m;
}

/** Python io.open(..., encoding="utf-8") 默认 newline=None ⇒ 通用换行（\r\n / \r → \n） */
function readText(path: string): string {
  const raw = readFileSync(path, "utf8");
  return raw.split("\r\n").join("\n").split("\r").join("\n");
}

function writeOut(s: string): void {
  const buf = Buffer.from(s, "utf8");
  let off = 0;
  while (off < buf.length) off += writeSync(1, buf, off, buf.length - off);
}

function runOne(text: string, allowed: string[]): Record<string, unknown> {
  const diag: Record<string, unknown> = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, diag);
  const rec: Record<string, unknown> = { kind, diag };
  if (kind === "calls") {
    rec["calls"] = (val as [string, string][]).map(([n, a]) => [n, a]);
  } else {
    rec["text"] = val;
  }
  return rec;
}

// ── 阶段 3a：上游客户端（请求构造 / SSE / 凭证 / 超时）─────────────────────
//
// ⚠️ 这两个入口**只跑纯函数**：不注入任何 transport ⇒ 不可能触网。

function hexToBytes(hex: string): Uint8Array {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(hex.substr(i * 2, 2), 16);
  }
  return out;
}

function hexChunks(c: Record<string, unknown>): Uint8Array[] {
  const arr = (c["chunks_hex"] || []) as string[];
  return arr.map(hexToBytes);
}

/** 与 Python 侧 capture_chat_request() 逐字段对齐的请求形态 */
function requestShape(
  appCode: string,
  question: string,
  model: string,
  cleanTime: string,
  now: number,
  randFull: string,
  timeout: number | null,
  path: string,
): Record<string, unknown> {
  const env = process.env as Env;
  const cfg = configFromEnv(env);
  // Python: str(uuid.uuid4().int)[:10]
  const rand = BigInt(randFull).toString().slice(0, 10);
  const built = buildChatBody({
    appCode,
    question,
    model,
    userNid: cfg.userNid,
    cleanTime,
    now,
    rand,
    env,
  });
  const streamReq = buildStreamRequest(
    CLOUD_API + CHAT_PATH,
    built.body,
    buildHeaders(cfg, true),
    // ⚠️ Python 是 timeout or cfg.timeout ⇒ **0 也走缺省**（?? 会错）
    timeout || cfg.timeout,
  );
  const postReq = buildPostRequest(
    CLOUD_API + path,
    built.body,
    buildHeaders(cfg, false),
    cfg.timeout,
  );
  return {
    body: built.json,
    stream_url: streamReq.url,
    // ⚠️ Python 侧 _chat_events 传给 _urllib_post_stream 的是**原始** _headers(sse=True)
    //    （latin-1 兜底发生在 _urllib_post_stream **内部**）⇒ 这里必须是原始形态
    stream_headers: buildHeaders(cfg, true),
    stream_timeout: streamReq.timeout,
    post_url: postReq.url,
    post_method: postReq.method,
    post_data: postReq.body === null ? null : new TextDecoder().decode(postReq.body),
    post_headers: postReq.headers,
    post_timeout: postReq.timeout,
  };
}

function runUpstreamCase(c: Record<string, unknown>, tmp: string): Record<string, unknown> {
  try {
    return runUpstreamCaseInner(c, tmp);
  } catch (e) {
    if (isConfigError(e)) return { error: "config_error" };
    throw e;
  }
}

function runUpstreamCaseInner(c: Record<string, unknown>, tmp: string): Record<string, unknown> {
  const kind = c["kind"] as string;
  const env = process.env as Env;
  if (kind === "body") {
    return requestShape(
      c["app_code"] as string,
      c["question"] as string,
      (c["model"] as string) ?? DEFAULT_MODEL,
      (c["clean_time"] as string) ?? "",
      c["now"] as number,
      c["rand_full"] as string,
      (c["timeout"] as number) ?? null,
      (c["path"] as string) ?? CHAT_PATH,
    );
  }
  if (kind === "sse") {
    const r = parseSseChunks(hexChunks(c));
    if (r.error) return { error: r.error };
    return { events: r.events };
  }
  if (kind === "chat_once") {
    const r = parseSseChunks(hexChunks(c));
    if (r.error) return { error: r.error };
    const o = chatOnce(r.events);
    return { answer: o.answer, reasoning: o.reasoning, events: o.events };
  }
  if (kind === "decode") {
    return { text: pyDecodeUtf8Replace(hexToBytes(c["bytes_hex"] as string)) };
  }
  if (kind === "splitlines") {
    return { lines: pySplitlines(c["text"] as string) };
  }
  if (kind === "unquote") {
    return { text: pyUnquote(c["text"] as string) };
  }
  if (kind === "sysprompt") {
    return { text: systemPrompt(env) };
  }
  if (kind === "timeout") {
    const cfg = configFromEnv(env);
    const ns = (c["prompt_chars"] || []) as unknown[];
    return { timeouts: ns.map((n) => timeoutFor(cfg, n)) };
  }
  if (kind === "cookie_file") {
    const m = loadCookieFile(join(tmp, c["cookie_file"] as string));
    return { mapping: pyDumps(m) };
  }
  if (kind === "cookie_value") {
    return { value: cookieValue(c["cookie"] as string, c["name"] as string) };
  }
  if (kind === "jwt_field") {
    return { value: jwtField(c["token"] as string, c["field"] as string) };
  }
  if (kind === "uinfo_field") {
    try {
      return { value: uinfoField(c["uinfo"] as string, c["field"] as string) };
    } catch (e) {
      if (isNonDictPayloadError(e)) return { error: "non_dict_payload" };
      throw e;
    }
  }
  if (kind === "auth_expired") {
    const lr = pyLoads(c["obj_json"] as string);
    if (!lr.ok) return { error: "bad_json" };
    return { expired: isAuthExpired(lr.value) };
  }
  if (kind === "json_or_sse") {
    const raw = c["raw_hex"] !== undefined ? hexToBytes(c["raw_hex"] as string) : ((c["raw"] as string) ?? null);
    return { obj: pyDumps(jsonOrSse(raw)) };
  }
  if (kind === "post_json") {
    const cfg = configFromEnv(env);
    const blr = pyLoads(c["body_json"] as string);
    if (!blr.ok || !(blr.value instanceof PyDict)) return { error: "bad_body_json" };
    const rs = (c["responses"] || []) as { status: number; raw_hex: string }[];
    const queue: HttpResponse[] = rs.map((r) => ({
      status: r.status,
      headers: [] as HeaderList,
      body: hexToBytes(r.raw_hex),
    }));
    let calls = 0;
    const transport = (_req: PostRequest): HttpResponse => {
      const r = queue.length === 0 ? { status: 0, headers: [] as HeaderList, body: new Uint8Array(0) } : queue[Math.min(calls, queue.length - 1)];
      calls++;
      return r;
    };
    let refreshCalls = 0;
    const refresh = (): boolean => {
      refreshCalls++;
      return !!c["refresh"];
    };
    const d = postJson(cfg, c["path"] as string, blr.value, transport, refresh);
    return { result: pyDumps(d), calls, refresh_calls: refreshCalls };
  }
  if (kind === "creds") {
    const cfg = configFromEnv(env);
    const sm = c["sidecar"] as Record<string, string> | undefined;
    let sidecarArgs: string[] = [];
    const fetchSidecar = sm
      ? (ssh: string, container: string): PyDict => {
          sidecarArgs = [ssh, container];
          const m = new PyDict();
          for (const k of Object.keys(sm)) m.set(k, sm[k] as PyVal);
          return m;
        }
      : undefined;
    // ⚠️ 只有落在合成临时目录里才允许写 cookie 文件（绝不碰真实路径）
    const allowWrite = !!c["write_cookie_file"] && tmp !== "" && cfg.cookieFile.startsWith(tmp);
    const fetchSchoolId = c["fetch_school_id"]
      ? (): string => c["fetch_school_id"] as string
      : undefined;
    try {
      const r = loadCredentials(cfg, {
        fetchSidecar,
        writeCookieFile: allowWrite ? defaultWriteCookieFile : undefined,
        fetchSchoolId,
      });
      return {
        message: r.message,
        cred_source: r.credSource,
        cookie: cfg.cookie,
        token: cfg.token,
        zhsuid: cfg.zhsuid,
        user_nid: cfg.userNid,
        cas_token: cfg.casToken,
        school_id: cfg.schoolId,
        sidecar_args: sidecarArgs,
      };
    } catch (e) {
      if (isCredentialsError(e)) {
        return { error: (e as Error).message, error_kind: "credentials_missing" };
      }
      if (isNonDictPayloadError(e)) return { error: "non_dict_payload" };
      throw e;
    }
  }
  throw new Error("未知用例 kind: " + kind);
}

// ── 阶段 4a 的用例运行器 ──────────────────────────────────────────────────

/** `类型: 文案`（与 Python 的 `"%s: %s" % (type(e).__name__, e)` 逐字对齐） */
function fmtErr(e: unknown): string {
  const err = e as { pyName?: string; name?: string; message?: string };
  const nm = err.pyName ?? err.name ?? "Error";
  return nm + ": " + (err.message ?? String(e));
}

function hexOf(u8: Uint8Array): string {
  return Buffer.from(u8).toString("hex");
}

function mustLoad(raw: string): DumpVal {
  const lr = pyLoads(raw);
  if (!lr.ok) throw new PyError("ValueError", "bad_json");
  return lr.value as DumpVal;
}

/** 大输入的生成器（Python 侧逐字镜像；判据另外核对 input_len 防两边漂移） */
function genText(g: Record<string, unknown>): string {
  const kind = g["kind"] as string;
  if (kind === "repeat") return (g["unit"] as string).repeat(g["count"] as number);
  if (kind === "lines") {
    return ((g["line"] as string) + (g["newline"] as string)).repeat(g["count"] as number);
  }
  throw new Error("未知 gen: " + kind);
}

function resolveText(c: Record<string, unknown>): string {
  if (typeof c["answer"] === "string") return c["answer"] as string;
  if (c["gen"]) return genText(c["gen"] as Record<string, unknown>);
  return "";
}

async function runHeartbeatCase(c: Record<string, unknown>): Promise<Record<string, unknown>> {
  const items = (c["items"] || []) as string[];
  const raiseAt = c["raise_at"] as number | undefined;
  const interval = c["interval"] as number;
  const emptiesBefore = (c["empties_before"] || []) as number[];
  const poll = (c["poll"] as number) ?? 0.5;
  const hbOn = c["on_heartbeat"] !== false;
  let clock = (c["t0"] as number) ?? 1000;
  const trace: string[] = [];
  let hb = 0;

  const mkGen = (): Iterable<string> =>
    (function* () {
      for (let i = 0; i < items.length; i++) {
        if (raiseAt !== undefined && i === raiseAt) {
          throw new PyError("ValueError", String(c["raise_msg"] ?? "boom"));
        }
        yield items[i];
      }
    })();

  // ⚠️ 队列自己拉 gen（等价于 Python 的 worker 线程；这里同步拉完 ⇒ 顺序确定）
  const puts: HbKind<string>[] = [];
  if (interval > 0) {
    try {
      for (const it of mkGen()) puts.push({ k: "i", v: it });
    } catch (e) {
      puts.push({ k: "e", v: e });
    }
    puts.push({ k: "eof" });
  }
  let putIdx = 0;
  let left: number | null = null;
  const q: HbQueue<string> = {
    put(x) {
      puts.push(x);
    },
    async get(_timeout: number) {
      if (putIdx >= puts.length) {
        clock += poll; // 队列空 ⇒ 永远 Empty
        return null;
      }
      if (left === null) left = emptiesBefore[putIdx] ?? 0;
      if (left > 0) {
        left--;
        clock += poll;
        return null;
      }
      left = null;
      return puts[putIdx++];
    },
  };

  const yielded: string[] = [];
  try {
    for await (const it of withHeartbeat(mkGen(), hbOn ? () => { hb++; trace.push("hb"); } : null,
      interval, { queue: q, now: () => clock, poll })) {
      trace.push("i:" + it);
      yielded.push(it);
    }
  } catch (e) {
    trace.push("e:" + fmtErr(e));
  }
  return { trace, yielded, heartbeats: hb };
}

async function runFramesCase(c: Record<string, unknown>, now: number): Promise<Record<string, unknown>> {
  const kind = c["kind"] as string;
  const clock = (): number => now;
  try {
    if (kind === "chunk") {
      return { hex: hexOf(openaiChunk(c["piece"] as string, !!c["reasoning"], clock)) };
    }
    if (kind === "done") return { hex: hexOf(openaiDone(clock)) };
    if (kind === "finish") return { hex: hexOf(openaiFinish(c["reason"] as string, clock)) };
    if (kind === "usage") return { hex: hexOf(openaiUsageChunk(mustLoad(c["value_json"] as string), clock)) };
    if (kind === "tool_call") {
      return {
        hex: hexOf(openaiToolCallChunk(
          c["index"] as number,
          (c["call_id"] as string) ?? "",
          (c["name"] as string) ?? "",
          (c["arguments"] as string) ?? "",
          clock,
        )),
      };
    }
    if (kind === "stream") {
      const answer = resolveText(c);
      const frames = toOpenaiStream(answer, clock);
      const found = chunkByCodePoints(answer);
      const used = found.length > 0 ? found : [answer];
      return {
        frames_hex: frames.map(hexOf),
        piece_count: used.length,
        piece_lens: used.map((x) => pyLen(x)),
        input_len: pyLen(answer),
      };
    }
    if (kind === "dump") return { dumped: pyDump(mustLoad(c["value_json"] as string)) };
    if (kind === "encode") return { bytes_hex: hexOf(encodeUtf8Strict(c["text"] as string)) };
    if (kind === "heartbeat") return await runHeartbeatCase(c);
    throw new Error("未知用例 kind: " + kind);
  } catch (e) {
    return { error: fmtErr(e) };
  }
}

function runTokensCase(c: Record<string, unknown>): Record<string, unknown> {
  const kind = c["kind"] as string;
  try {
    if (kind === "estimate") {
      return { value: estimateTokens((c["text"] as string | null) ?? null) };
    }
    if (kind === "estimate_of") {
      return { value: estimateTokensOf((c["parts"] || []) as (string | null)[]) };
    }
    if (kind === "usage_for") {
      return {
        dumped: pyDump(usageFor(
          (c["prompt"] as string | null) ?? null,
          (c["completion"] as string | null) ?? null,
        )),
      };
    }
    throw new Error("未知用例 kind: " + kind);
  } catch (e) {
    return { error: fmtErr(e) };
  }
}

function caseEnv(fx: Record<string, unknown>, c: Record<string, unknown>, dir: string): EnvLike {
  const base = (fx["base_env"] || {}) as Record<string, string>;
  const own = (c["env"] || {}) as Record<string, string>;
  const out: EnvLike = {};
  for (const [k, v] of Object.entries({ ...base, ...own })) {
    out[k] = String(v).split("__DIR__").join(dir);
  }
  return out;
}

function readHexIfExists(p: string): string | null {
  return existsSync(p) ? readFileSync(p).toString("hex") : null;
}

function applyCap(cap: unknown): void {
  if (cap === null || cap === undefined) resetReasoningCapProvider();
  else setReasoningCapProvider(() => Number(cap));
}

function runReasoningCase(c: Record<string, unknown>): Record<string, unknown> {
  const kind = c["kind"] as string;
  if (kind === "strip") {
    const r = stripReasoningDrafts((c["text"] as string) ?? "");
    return { out: r.out, n: r.n };
  }
  if (kind === "sanitize") {
    const info: Record<string, unknown> | null = c["want_info"] ? {} : null;
    const out = sanitizeReasoning(
      (c["text"] as string) ?? "",
      c["cap"] as number | null | undefined,
      info,
    );
    return { out, info };
  }
  if (kind === "gate") {
    const g = new ReasoningGate(c["cap"] as number | null | undefined);
    const chunks = (c["chunks"] || []) as string[];
    const outs = chunks.map((x) => g.feed(x));
    const fl = g.flush();
    return {
      outs, flush: fl, drafts: g.drafts, sent: g.sent, cut: g.cut,
      cut_info: g.cutInfo(c["total"] as number | undefined),
    };
  }
  if (kind === "tool_calls") {
    const calls = (c["calls"] || []) as [string, string][];
    return { dumped: pyDump(toolCallsOf(calls, (c["stamp"] as string) ?? "")) };
  }
  throw new Error("未知用例 kind: " + kind);
}

function runHttpCase(fx: Record<string, unknown>, c: Record<string, unknown>): Record<string, unknown> {
  const env = (c["env"] || {}) as Record<string, string>;
  // ⚠️ per-case 覆盖全局（api_key / throw_models / throw_env）
  const apiKey = (c["api_key"] as string) ?? ((fx["api_key"] as string) || "");
  const throwModels = (c["throw_models"] as boolean) ?? ((fx["throw_models"] as boolean) || false);
  const throwEnv = (c["throw_env"] as boolean) ?? ((fx["throw_env"] as boolean) || false);
  const models = mustLoad(JSON.stringify(fx["models"] ?? []));
  const gw: Gateway = {
    apiKey: () => apiKey,
    upstreamModels: () => {
      if (throwModels) throw new Error(String(fx["throw_models_msg"] || "boom"));
      return models as unknown[];
    },
  };
  const deps: Deps = {
    env,
    freshness: () => fx["freshness"] as never,
    envReport: () => {
      if (throwEnv) throw new Error(String(fx["throw_env_msg"] || "env boom"));
      return mustLoad(JSON.stringify(fx["env_report"] ?? {})) as DumpVal;
    },
  };
  const bodyHex = c["body_hex"] as string | undefined;
  const req: Request = {
    method: (c["method"] as string) || "GET",
    path: (c["path"] as string) || "/",
    headers: (c["headers"] || {}) as Record<string, string>,
    body: bodyHex
      ? new Uint8Array(Buffer.from(bodyHex, "hex"))
      : encodeUtf8Strict((c["body"] as string) ?? ""),
  };
  let resp: Response | null;
  let logFields: Record<string, unknown> | null = null;
  try {
    if (req.method === "GET") {
      resp = handleGet(gw, req, deps);
    } else {
      const pe = handlePostEarly(gw, req);
      resp = pe.resp;
      logFields = pe.logFields;
    }
  } catch {
    // ⚠️ Python 侧冒出去的异常（int(Content-Length) 失败等）⇒ 连接被重置
    return { raised: true, status: null, headers: [], body_hex: "", log_fields: null };
  }
  return {
    raised: false,
    status: resp === null ? null : resp.status,
    headers: resp === null ? [] : resp.headers,
    body_hex: resp === null ? "" : Buffer.from(resp.body).toString("hex"),
    log_fields: logFields,
  };
}

// ── 阶段 4b-3：非流式正文对拍 ────────────────────────────────────────
async function runChatCase(
  fx: Record<string, unknown>,
  c: Record<string, unknown>,
): Record<string, unknown> {
  const env = (c["env"] || {}) as Record<string, string>;
  const seq = fx["now_seq"] as number[];
  let idx = 0;
  const now = (): number => {
    const v = seq[Math.min(idx, seq.length - 1)];
    idx++;
    return v;
  };
  const cap = {
    api_key: (c["api_key"] as string) ?? "",
    log_fields: [] as unknown[],
    incoming: [] as unknown[],
    speed: [] as unknown[],
    traces: [] as unknown[],
    gw_calls: {
      resolve_auto: [] as unknown[],
      resolve: [] as unknown[],
      ask: [] as unknown[],
      clean_time: [] as unknown[],
    },
    env_calls: [] as unknown[],
  };
  const spec = c["gw"] as Record<string, unknown>;
  const must = (name: string): unknown => {
    const v = spec[name];
    if (v === undefined || v === null) throw new Error("未配置的 gw 方法: " + name);
    if (typeof v === "object" && !Array.isArray(v) && "raise" in (v as object)) {
      throw new Error(String((v as Record<string, unknown>)["raise"]));
    }
    return v;
  };
  const gw: ChatGateway = {
    apiKey: () => cap.api_key,
    upstreamModels: () => [],
    splitModel: () => must("split_model") as [string, string],
    isAuto: () => Boolean(must("is_auto")),
    courseModelCodes: () => (must("course_model_codes") as string[]).slice(),
    splitCourseOnly: () => must("split_course_only") as string,
    courses: () => mustLoad(JSON.stringify(must("courses"))) as PyVal[],
    resolveAuto: (model, agentMode, promptChars, forceLane) => {
      cap.gw_calls.resolve_auto.push([model, agentMode, promptChars, forceLane === true]);
      return must(forceLane === true ? "resolve_auto_lane" : "resolve_auto") as [string, string];
    },
    resolve: (course) => {
      cap.gw_calls.resolve.push(course);
      must("resolve");
      return new PyDict();
    },
    ask: (course, question, model) => {
      cap.gw_calls.ask.push([course, question, model]);
      const v = must("ask") as [string, string];
      return [v[0], v[1]];
    },
    setCleanTime: (ct) => {
      cap.gw_calls.clean_time.push(ct);
      must("set_clean_time");
    },
    trace: (kind, text, extra) => {
      cap.traces.push({ kind, text, extra: pyDump(extra as DumpVal) });
    },
  };
  const deps: ChatDeps = {
    env,
    now,
    nowNs: () => String(fx["now_ns"]),
    logRequest: (f) => { cap.log_fields.push(Object.entries(f)); },
    logIncoming: (req, agent) => {
      cap.incoming.push([agent, pyDump(req as DumpVal)]);
    },
    speedRecord: (model, secs, o) => {
      cap.speed.push({
        model,
        seconds: secs,
        ok: o.ok,
        tool_ok: o.toolOk === undefined ? null : o.toolOk,
        prompt_chars: o.promptChars === undefined ? 0 : o.promptChars,
      });
    },
    extractClientFacts: (sysText) => {
      cap.env_calls.push({ sys_text: sysText });
      if (c["facts_raise"]) throw new Error(String(c["facts_raise"]));
      return mustLoad(JSON.stringify(fx["facts"])) as PyVal;
    },
    renderEnv: () => String(fx["rendered"]),
    detectEnv: () => mustLoad(JSON.stringify(fx["caps"])) as PyVal,
  };
  const bodyStr = (c["body"] as string) ?? "";
  const bodyBytes = encodeUtf8Strict(bodyStr);
  const req: Request = {
    method: "POST",
    path: (c["path"] as string) ?? "/v1/chat/completions",
    headers: (c["headers"] as Record<string, string>) ??
      { "Content-Length": String(bodyBytes.length) },
    body: bodyBytes,
  };
  const snap = () => ({
    log_fields: cap.log_fields,
    incoming: cap.incoming,
    speed: cap.speed,
    traces: cap.traces,
    gw_calls: cap.gw_calls,
    env_calls: cap.env_calls,
  });
  try {
    const pe = handlePostEarly(gw, req);
    if (pe.resp !== null) {
      return {
        raised: false,
        status: pe.resp.status,
        headers: pe.resp.headers,
        body_hex: Buffer.from(pe.resp.body).toString("hex"),
        log_fields: pe.logFields ? [Object.entries(pe.logFields)] : [],
        incoming: cap.incoming,
        speed: cap.speed,
        traces: cap.traces,
        gw_calls: cap.gw_calls,
        env_calls: cap.env_calls,
      };
    }
    const resp = await handleChatNonStream(gw, pe.req as PyDict, deps);
    return {
      raised: false,
      status: resp.status,
      headers: resp.headers,
      body_hex: Buffer.from(resp.body).toString("hex"),
      ...snap(),
    };
  } catch {
    return { raised: true, status: null, headers: [], body_hex: "", ...snap() };
  }
}

// ── 阶段 4b-4：流式正文对拍（假 wfile / 桩 ask_stream / 脚本化心跳）──────
async function runStreamCase(
  fx: Record<string, unknown>,
  c: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const env = (c["env"] || {}) as Record<string, string>;
  // ⚠️ per-case 时钟覆盖（判 0.0 的 falsy 语义用）
  const seq = ((c["now_seq"] as number[]) ?? (fx["now_seq"] as number[]));
  let idx = 0;
  const now = (): number => {
    const v = seq[Math.min(idx, seq.length - 1)];
    idx++;
    return v;
  };
  const breakAt = (c["break_at_write"] as number) || 0;
  const breakPy = (c["break_py"] as string) || "BrokenPipeError";
  const breakMsg = (c["break_msg"] as string) || "Broken pipe";

  const cap = {
    api_key: (c["api_key"] as string) ?? "",
    log_fields: [] as unknown[],
    incoming: [] as unknown[],
    speed: [] as unknown[],
    traces: [] as unknown[],
    gw_calls: {
      resolve_auto: [] as unknown[],
      resolve: [] as unknown[],
      ask: [] as unknown[],
      ask_stream: [] as unknown[],
      clean_time: [] as unknown[],
    },
    env_calls: [] as unknown[],
    hb_calls: [] as unknown[],
  };
  const spec = c["gw"] as Record<string, unknown>;
  const must = (name: string): unknown => {
    const v = spec[name];
    if (v === undefined || v === null) throw new Error("未配置的 gw 方法: " + name);
    if (typeof v === "object" && !Array.isArray(v) && "raise" in (v as object)) {
      throw new Error(String((v as Record<string, unknown>)["raise"]));
    }
    return v;
  };

  // 假 wfile：记**每一次** write / flush，可按序号抛 BrokenPipe / ConnectionReset
  const chunks: Uint8Array[] = [];
  let flushes = 0;
  let wn = 0;
  let closed = false;
  let headStatus: number | null = null;
  let headHeaders: [string, string][] = [];
  const sink: StreamSink = {
    sendHead: (status, headers) => { headStatus = status; headHeaders = headers; },
    write: (chunk) => {
      wn += 1;
      if (breakAt && wn === breakAt) throw new ClientGoneError(breakPy, breakMsg);
      chunks.push(chunk);
    },
    flush: () => { flushes += 1; },
    closeConnection: () => { closed = true; },
  };

  const gw: StreamGateway = {
    apiKey: () => cap.api_key,
    upstreamModels: () => [],
    splitModel: () => must("split_model") as [string, string],
    isAuto: () => Boolean(must("is_auto")),
    courseModelCodes: () => (must("course_model_codes") as string[]).slice(),
    splitCourseOnly: () => must("split_course_only") as string,
    courses: () => mustLoad(JSON.stringify(must("courses"))) as PyVal[],
    resolveAuto: (model, agentMode, promptChars, forceLane) => {
      cap.gw_calls.resolve_auto.push([model, agentMode, promptChars, forceLane === true]);
      return must(forceLane === true ? "resolve_auto_lane" : "resolve_auto") as [string, string];
    },
    resolve: (course) => {
      cap.gw_calls.resolve.push(course);
      must("resolve");
      return new PyDict();
    },
    ask: (course, question, model) => {
      cap.gw_calls.ask.push([course, question, model]);
      const v = must("ask") as [string, string];
      return [v[0], v[1]];
    },
    // ⚠️ 必须是**生成器**：Python 侧函数体第一次 next() 才跑（记录调用也在里面）
    async *askStream(course: string, question: string, model: string): AsyncGenerator<StreamEvent> {
      cap.gw_calls.ask_stream.push([course, question, model]);
      const evs = c["ask_stream"] as unknown;
      if (evs !== undefined && evs !== null && !Array.isArray(evs) &&
          typeof evs === "object" && "raise" in (evs as object)) {
        const r = (evs as { raise: { py: string; msg: string } }).raise;
        throw new PyNamedError(r.py, r.msg);
      }
      const list = (evs || []) as [string, unknown][];
      const raiseAt = c["ask_stream_raise_at"] as number | undefined;
      for (let i = 0; i < list.length; i++) {
        if (raiseAt !== undefined && raiseAt !== null && i === raiseAt) {
          const r = c["ask_stream_raise"] as { py: string; msg: string };
          throw new PyNamedError(r.py, r.msg);
        }
        yield [list[i][0], list[i][1]] as StreamEvent;
      }
      if (raiseAt !== undefined && raiseAt !== null && raiseAt >= list.length) {
        const r = c["ask_stream_raise"] as { py: string; msg: string };
        throw new PyNamedError(r.py, r.msg);
      }
    },
    setCleanTime: (ct) => {
      cap.gw_calls.clean_time.push(ct);
      must("set_clean_time");
    },
    trace: (kind, text, extra) => {
      cap.traces.push({ kind, text, extra: pyDump(extra as DumpVal) });
    },
  };

  const deps: StreamDeps = {
    env,
    now,
    nowNs: () => String(fx["now_ns"]),
    logRequest: (f) => { cap.log_fields.push(Object.entries(f)); },
    logIncoming: (req, agent) => {
      cap.incoming.push([agent, pyDump(req as DumpVal)]);
    },
    speedRecord: (model, secs, o) => {
      cap.speed.push({
        model,
        seconds: secs,
        ok: o.ok,
        tool_ok: o.toolOk === undefined ? null : o.toolOk,
        prompt_chars: o.promptChars === undefined ? 0 : o.promptChars,
      });
    },
    extractClientFacts: (sysText) => {
      cap.env_calls.push({ sys_text: sysText });
      if (c["facts_raise"]) throw new Error(String(c["facts_raise"]));
      return mustLoad(JSON.stringify(fx["facts"])) as PyVal;
    },
    renderEnv: () => String(fx["rendered"]),
    detectEnv: () => mustLoad(JSON.stringify(fx["caps"])) as PyVal,
    heartbeatInterval: () => envInt(env, "POLYMAS_HEARTBEAT", 0),
    // Python Handler._send_keepalive()：写 SSE 注释帧，异常**全吞**
    sendKeepalive: () => {
      try {
        sink.write(encodeUtf8Strict(": keep-alive\n\n"));
        sink.flush();
      } catch { /* pass */ }
    },
    // ⚠️ 脚本化心跳（不靠真 sleep）；hb_calls 的追加也必须**惰性**
    async *withHeartbeat<T>(
      gen: AsyncIterable<T>, onHb: () => void, interval: number,
    ): AsyncGenerator<T> {
      cap.hb_calls.push(interval);
      const after = (c["heartbeats_after"] || []) as number[];
      let i = 0;
      for await (const item of gen) {
        yield item;
        i += 1;
        if (onHb && after.indexOf(i) >= 0) onHb();
      }
    },
  };

  const bodyStr = (c["body"] as string) ?? "";
  const bodyBytes = encodeUtf8Strict(bodyStr);
  const req: Request = {
    method: "POST",
    path: (c["path"] as string) ?? "/v1/chat/completions",
    headers: (c["headers"] as Record<string, string>) ??
      { "Content-Length": String(bodyBytes.length) },
    body: bodyBytes,
  };
  const snap = () => ({
    log_fields: cap.log_fields,
    incoming: cap.incoming,
    speed: cap.speed,
    traces: cap.traces,
    gw_calls: cap.gw_calls,
    env_calls: cap.env_calls,
    hb_calls: cap.hb_calls,
  });
  try {
    const pe = handlePostEarly(gw, req);
    if (pe.resp !== null) {
      return {
        raised: false,
        status: pe.resp.status,
        headers: pe.resp.headers,
        body_hex: Buffer.from(pe.resp.body).toString("hex"),
        flushes,
        closed,
        log_fields: pe.logFields ? [Object.entries(pe.logFields)] : [],
        incoming: cap.incoming,
        speed: cap.speed,
        traces: cap.traces,
        gw_calls: cap.gw_calls,
        env_calls: cap.env_calls,
        hb_calls: cap.hb_calls,
      };
    }
    const resp = await handleChatStream(gw, pe.req as PyDict, deps, sink);
    if (resp !== null) {
      return {
        raised: false,
        status: resp.status,
        headers: resp.headers,
        body_hex: Buffer.from(resp.body).toString("hex"),
        flushes,
        closed,
        ...snap(),
      };
    }
    return {
      raised: false,
      status: headStatus,
      headers: headHeaders,
      body_hex: Buffer.concat(chunks).toString("hex"),
      flushes,
      closed,
      ...snap(),
    };
  } catch {
    return { raised: true, status: null, headers: [], body_hex: "", flushes, closed, ...snap() };
  }
}

// ── 阶段 5：速度统计对拍 ─────────────────────────────────────────────
function speedErr(e: unknown): PyDict {
  const err = e as { pyName?: string; name?: string; message?: string };
  const inner = new PyDict();
  inner.set("py", err.pyName ?? err.name ?? "Error");
  inner.set("msg", err.message ?? String(e));
  const d = new PyDict();
  d.set("__err__", inner);
  return d;
}

function runSpeedCase(fx: PyDict, c: PyDict, tmp: string): PyDict {
  const id = pyStr(c.get("id"));
  const dir = join(tmp, id);
  rmSync(dir, { recursive: true, force: true });
  mkdirSync(dir, { recursive: true });
  const disk = c.get("disk");
  if (disk instanceof PyDict) {
    for (const name of disk.keys) {
      const fp = join(dir, name);
      const dp = dirname(fp);
      mkdirSync(dp === "" ? dir : dp, { recursive: true });
      writeFileSync(fp, pyStr(disk.get(name)), "utf8");
    }
  }
  const ctorV = c.get("ctor");
  const ctor = ctorV instanceof PyDict ? ctorV : new PyDict();
  const rel = ctor.get("path");
  const path = join(dir, typeof rel === "string" && rel !== "" ? rel : "speed.json");
  const numOf = (v: PyVal, d: number): number => (v instanceof PyNum ? Number(v.raw) : d);

  const envV = c.get("env");
  const env: Record<string, string | undefined> = {};
  if (envV instanceof PyDict) {
    for (const k of envV.keys) {
      const v = envV.get(k);
      env[k] = typeof v === "string" ? v : pyStr(v);
    }
  }
  // ⚠️ default_path() 走 homedir() ⇒ 必须把 HOME 指到用例目录（与 Python 侧一致）
  process.env["HOME"] = dir;

  const nowSeq = (c.get("now_seq") || []) as PyVal[];
  const rSeq = (c.get("random_seq") || []) as PyVal[];
  const iSeq = (c.get("randint_seq") || []) as PyVal[];
  const st = { i: 0, j: 0, k: 0, randint_calls: [] as PyVal[], random_calls: 0 };
  const pickSeq = (seq: PyVal[], i: number): number => {
    if (seq.length === 0) return 0;
    const v = seq[Math.min(i, seq.length - 1)];
    return v instanceof PyNum ? Number(v.raw) : 0;
  };
  const io: SpeedIo = {
    env,
    now: () => { const v = pickSeq(nowSeq, st.i); st.i++; return v; },
    random: () => { st.random_calls++; const v = pickSeq(rSeq, st.j); st.j++; return v; },
    randint: (a, b) => {
      st.randint_calls.push([new PyNum(String(a)), new PyNum(String(b))]);
      const v = Math.trunc(pickSeq(iSeq, st.k));
      st.k++;
      const m = b - a + 1;
      return a + (((v % m) + m) % m);
    },
  };

  const mk = (): SpeedRegistry => new SpeedRegistry(
    io, path, numOf(ctor.get("min_samples"), 3), numOf(ctor.get("explore"), 0.15),
    numOf(ctor.get("success_floor"), 0.8), numOf(ctor.get("tool_floor"), 0.0));

  const opsOut: PyVal[] = [];
  let reg = mk();
  const ops = (c.get("ops") || []) as PyVal[];
  for (const opV of ops) {
    if (!Array.isArray(opV)) { opsOut.push(speedErr(new Error("未知 op"))); continue; }
    const name = opV[0];
    const a = opV.slice(1);
    try {
      let v: PyVal;
      if (name === "bucket_of") v = new PyNum(String(bucketOf(a[0] as SV)));
      else if (name === "bucket_label") v = bucketLabel(a[0] as SV);
      else if (name === "enabled") v = speedEnabled(env);
      else if (name === "default_path") v = speedDefaultPath(env);
      else if (name === "record") {
        reg.record(a[0] as SV, a[1] as SV, a[2] as SV, a[3] as SV, a[4] as SV);
        v = null;
      } else if (name === "rank") {
        v = reg.rank(a[0] as SV[], a[1] as SV[], a[2] as SV);
      } else if (name === "pick") {
        v = reg.pick(a[0] as SV[], a[1] as SV[], a[2] as SV, a[3] as SV);
      } else if (name === "pick_module") {
        v = pickWith(reg, env, a[0] as SV[], a[1] as SV[], a[2] as SV, a[3] as SV);
      } else if (name === "snapshot") {
        v = reg.snapshot();
      } else if (name === "bucket_stats") {
        v = reg.bucketStats();
      } else if (name === "reload") {
        reg = mk();
        v = null;
      } else if (name === "write_disk") {
        // ⚠️ 模拟「另一个进程在 save() 之前写了盘」——多进程合并的真实场景
        writeFileSync(path, pyStr(a[0]), "utf8");
        v = null;
      } else {
        throw new Error("未知 op: " + pyStr(name));
      }
      opsOut.push(v);
    } catch (e) {
      opsOut.push(speedErr(e));
    }
  }

  const res = new PyDict();
  res.set("ops", opsOut);
  res.set("randint_calls", st.randint_calls);
  res.set("random_calls", new PyNum(String(st.random_calls)));
  res.set("file_exists", existsSync(path));
  res.set("file_text", existsSync(path) ? readFileSync(path, "utf8") : null);
  res.set("tmp_left", existsSync(path + ".tmp"));
  return res;
}

// ── 阶段 5b：课程目录 / 模型清单对拍 ───────────────────────────────
function catalogErr(e: unknown): PyDict {
  const err = e as { pyName?: string; name?: string; message?: string };
  const inner = new PyDict();
  inner.set("py", err.pyName ?? err.name ?? "Error");
  inner.set("msg", err.message ?? String(e));
  const d = new PyDict();
  d.set("__err__", inner);
  return d;
}

function tierCacheDump(cache: TierCache): PyDict {
  const d = new PyDict();
  d.set("mtime", new PyNum(pyFloatRepr(cache.mtime)));
  d.set("smart", cache.smart === null ? null : cache.smart.slice());
  d.set("fast", cache.fast === null ? null : cache.fast.slice());
  return d;
}

function numOut(n: number): PyNum {
  return Number.isInteger(n) ? new PyNum(String(n)) : new PyNum(pyFloatRepr(n));
}

/**
 * Python `json.dumps(s, ensure_ascii=True)` 的字符串转义。
 * ⭐ 为什么 catalog 模式要用它：Node 写 stdout 时会把**孤立代理对**替换成 U+FFFD，
 *    而 Python 侧仍是 \udXXX ⇒ 逐字对拍会假失败。ASCII 转义两边都无损。
 * ⚠️ Python 只把 0x20..0x7e 原样输出（0x7f 也会被转义），十六进制**小写**。
 */
function quoteAscii(s: string): string {
  // ⚠️ 源码里**故意不写反斜杠字面量**（"\u" / "\"" 之类在 TS 里是非法或易错转义）
  const BS = String.fromCharCode(92);
  const QU = String.fromCharCode(34);
  let out = QU;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c === 0x22) out += BS + QU;
    else if (c === 0x5c) out += BS + BS;
    else if (c === 0x08) out += BS + "b";
    else if (c === 0x0c) out += BS + "f";
    else if (c === 0x0a) out += BS + "n";
    else if (c === 0x0d) out += BS + "r";
    else if (c === 0x09) out += BS + "t";
    else if (c >= 0x20 && c <= 0x7e) out += s[i];
    else out += BS + "u" + c.toString(16).padStart(4, "0");
  }
  return out + QU;
}

/** Python `json.dumps(v, ensure_ascii=True)`（数字 / PyNum 复用 pyDump：本来就是 ASCII） */
function dumpAscii(v: DumpVal | undefined): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return quoteAscii(v);
  if (typeof v === "number" || typeof v === "bigint" || v instanceof PyNum) return pyDump(v);
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(quoteAscii(k) + ": " + dumpAscii(v.map.get(k) as DumpVal));
    return "{" + parts.join(", ") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => dumpAscii(x)).join(", ") + "]";
  // ⚠️ 判据装置**不许**在这里抛错：TS 侧返回了 Python 不可能有的值（undefined / 函数 / Symbol）时，
  //    抛错会把「两边不一致」变成「装置崩溃」⇒ 变异测试里就分不清判据有没有牙齿（纪律⑧）。
  //    吐一个 Python 侧永远不会产出的标记 ⇒ 对拍必然判为不一致（红），而不是崩。
  if (v === undefined) return '"!TS_UNDEFINED"';
  return '"!TS_UNKNOWN:' + typeof v + '"';
}
// ── 阶段 5c：显式选路对拍 ───────────────────────────────────────────
/** PyVal 深拷贝（Python 侧 mock 用 copy.deepcopy ⇒ 构造 / 缓存不能污染 world） */
function deepCopy(v: PyVal): PyVal {
  if (v instanceof PyDict) {
    const d = new PyDict();
    for (const k of v.keys) d.set(k, deepCopy(v.get(k)));
    return d;
  }
  if (Array.isArray(v)) return v.map((x) => deepCopy(x));
  if (v instanceof PyNum) return new PyNum(v.raw);
  return v;
}

function runSelectCase(c: PyDict): PyDict {
  const wV = c.get("world");
  const world = wV instanceof PyDict ? wV : new PyDict();
  const courses = world.get("courses");
  const agentsV = world.get("agents");
  const mapV = world.get("mapinfo");
  const modelsV = world.get("models");
  const catRet = world.get("catalog_ret");
  const codesV = world.get("codes");
  const nowV = world.get("now");
  const now = nowV instanceof PyNum ? Number(nowV.raw) : 0;

  // ⚠️ codes 缺失 / null ⇒ Python 侧 model_codes_cached 抛异常
  const codes: Set<string> | null = Array.isArray(codesV)
    ? new Set(codesV.map((x) => pyStr(x as PyVal)))
    : null;

  const base = buildStaticAliases();
  // ⚠️ Python: self.catalog().get("aliases", {})；catalog() 不是 dict ⇒ except ⇒ 只剩基线
  const catAliases: PyVal = catRet instanceof PyDict
    ? (catRet.has("aliases") ? catRet.get("aliases") : new PyDict())
    : null;
  const tbl = aliasTable(base, catAliases);

  let agentCalls = 0;
  let mapCalls = 0;
  let modelsCalls = 0;
  const mkIo = (): SelectIo => ({
    agentOfCourse: (cid: string): PyVal => {
      agentCalls++;
      const a = agentsV instanceof PyDict ? agentsV.get(cid) : null;
      return a === null || a === undefined ? null : deepCopy(a);
    },
    mapInfo: (cid: string): PyVal => {
      mapCalls++;
      const m = mapV instanceof PyDict ? mapV.get(cid) : null;
      return m === null || m === undefined ? new PyDict() : deepCopy(m);
    },
    models: (appCode: PyVal): PyVal => {
      modelsCalls++;
      const m = modelsV instanceof PyDict ? modelsV.get(pyStr(appCode)) : null;
      return m === null || m === undefined ? [] : deepCopy(m);
    },
  });

  const opsOut: PyVal[] = [];
  const ops = (c.get("ops") || []) as PyVal[];
  for (const opV of ops) {
    if (!Array.isArray(opV)) { opsOut.push(catalogErr(new Error("未知 op"))); continue; }
    const name = pyStr(opV[0]);
    const a = opV.slice(1) as PyVal[];
    try {
      let v: PyVal;
      if (name === "static_aliases") {
        v = base;
      } else if (name === "kg_models") {
        v = kgAssistantModels();
      } else if (name === "alias_table") {
        v = tbl;
      } else if (name === "match_model_code") {
        v = matchModelCode(a[0], codes);
      } else if (name === "split_model") {
        const t = splitModel(a[0], tbl, codes);
        v = [t[0], t[1]];
      } else if (name === "resolve") {
        v = resolveTarget(a[0], deepCopy(courses), new Map<string, PyDict>(), mkIo());
      } else if (name === "resolve_cached") {
        const agents = new Map<string, PyDict>();
        const io = mkIo();
        const cs2 = deepCopy(courses);
        const r1 = resolveTarget(a[0], cs2, agents, io);
        const r2 = resolveTarget(a[0], cs2, agents, io);
        const d = new PyDict();
        d.set("r1", deepCopy(r1));
        d.set("r2", deepCopy(r2));
        d.set("agent_calls", numOut(agentCalls));
        d.set("map_calls", numOut(mapCalls));
        d.set("models_calls", numOut(modelsCalls));
        v = d;
      } else if (name === "catalog") {
        v = catalogAssemble(deepCopy(courses), codes, now);
      } else if (name === "upstream_model_codes") {
        const r = upstreamModelCodes(deepCopy(courses), mkIo());
        const d = new PyDict();
        d.set("out", pySorted(Array.from(r.out)) as unknown as PyVal);
        const per = new PyDict();
        for (const [k, arr] of r.per) per.set(k, arr as unknown as PyVal);
        d.set("per", per);
        v = d;
      } else if (name === "upstream_models") {
        v = upstreamModels(a[0], deepCopy(courses), new Map<string, PyDict>(), mkIo());
      } else {
        throw new Error("未知 op: " + name);
      }
      opsOut.push(v);
    } catch (err) {
      opsOut.push(catalogErr(err));
    }
  }
  const res = new PyDict();
  res.set("ops", opsOut);
  return res;
}

// ── 阶段 5d-1：运行时层对拍 ─────────────────────────────────────────
/** 列目录（文件 ⇒ 文本；目录 ⇒ "!DIR"）；目录不存在 ⇒ 空 dict */
function rtListDir(root: string): PyDict {
  const out = new PyDict();
  let names: string[];
  try {
    names = readdirSync(root).sort();
  } catch {
    return out;
  }
  for (const n of names) {
    const f = join(root, n);
    let st;
    try {
      st = statSync(f);
    } catch {
      continue;
    }
    if (st.isDirectory()) {
      out.set(n, "!DIR");
      continue;
    }
    let text = "";
    try {
      text = readFileSync(f, "utf8");
    } catch {
      text = "!UNREADABLE";
    }
    out.set(n, text);
  }
  return out;
}

/** PyVal ⇒ JS number（只用于注入的时钟值） */
function rtNum(v: PyVal): number {
  if (v instanceof PyNum) return Number(v.raw);
  if (typeof v === "boolean") return v ? 1 : 0;
  if (v === null) return 0;
  return Number(pyStr(v));
}

function runRuntimeCase(c: PyDict): PyDict {
  const wV = c.get("world");
  const world = wV instanceof PyDict ? wV : new PyDict();
  const tmpRoot = process.env["RUNTIME_DIFF_TMP"] ?? "";
  const cid = pyStr(c.get("id"));

  // ── 熔断 ──
  const br = newBreaker();

  // ── cfg（real = 真 Config.timeout_for；ret = 固定返回；raise = 抛）──
  const cfgSpec = world.get("cfg");
  const cfgD = cfgSpec instanceof PyDict ? cfgSpec : new PyDict();
  const cfgMode = pyStr(cfgD.get("mode"));
  const cfg: GatewayCfg = {
    timeoutFor: (x: PyVal): PyVal => {
      if (cfgMode === "ret") return cfgD.has("value") ? (cfgD.get("value") as PyVal) : null;
      if (cfgMode === "raise") throw new CatalogPyError("RuntimeError", "cfg 炸了");
      return cfgTimeoutFor({
        timeout: cfgD.get("timeout") as PyVal,
        timeoutLong: cfgD.get("timeout_long") as PyVal,
        timeoutLongChars: cfgD.get("timeout_long_chars") as PyVal,
      }, x);
    },
    timeoutLongChars: cfgD.has("timeout_long_chars")
      ? (cfgD.get("timeout_long_chars") as PyVal) : null,
  };

  // ── thread-local 盒子 ──
  const box = newTlsBox();
  if (pyStr(world.get("tls_init")) === "empty") box.tls = {};

  // ── 上游 setter ──
  const setterMode = pyStr(world.get("up_setter"));
  const calls: PyVal[] = [];
  let up: UpstreamLike | null = null;
  if (setterMode === "ok") up = { set_clean_time: (v: PyVal) => { calls.push(v); } };
  else if (setterMode === "missing") up = {};
  else if (setterMode === "notcallable") up = { set_clean_time: "x" };
  else if (setterMode === "raises") up = { set_clean_time: () => { throw new Error("up 炸了"); } };
  // "no_up" ⇒ up 保持 null（Python: getattr(self, "up", None) 拿到 None）

  // ── trace（真目录：<RUNTIME_DIFF_TMP>/<case_id>/<dir>）──
  const trSpec = world.get("trace");
  const tr = trSpec instanceof PyDict ? trSpec : new PyDict();
  const trDir = pyStr(tr.get("dir"));
  const caseRoot = join(tmpRoot, cid);
  const trRoot = join(caseRoot, trDir);
  let seeded = false;
  const seed = (): void => {
    if (seeded) return;
    seeded = true;
    rmSync(caseRoot, { recursive: true, force: true });
    mkdirSync(caseRoot, { recursive: true });
    if (truthy(tr.get("dir_is_file"))) {
      writeFileSync(trRoot, "我是个文件，不是目录");
      return;
    }
    // ⚠️ **只有要预置文件时才建 trace 目录** —— 否则 os.makedirs 的作用会被 seed 掩盖
    //    （2026-12-06 变异测试：tw_no_makedirs 因此逃逸）
    const sd = tr.get("seed_dirs");
    const sf = tr.get("seed");
    const hasDirs = Array.isArray(sd) && sd.length > 0;
    const hasFiles = sf instanceof PyDict && sf.keys.length > 0;
    if (!hasDirs && !hasFiles) return;
    mkdirSync(trRoot, { recursive: true });
    if (Array.isArray(sd)) {
      for (const n of sd) mkdirSync(join(trRoot, pyStr(n as PyVal)), { recursive: true });
    }
    if (sf instanceof PyDict) {
      for (const k of sf.keys) writeFileSync(join(trRoot, k), pyStr(sf.get(k)));
    }
  };
  const io: TraceIo = {
    // ⚠️ Python: os.makedirs(d, exist_ok=True) —— d 已存在但是**文件**时抛 FileExistsError
    //    （Node 的 recursive mkdir 行为不明确 ⇒ 这里显式判）
    makedirs: (d: string) => {
      if (existsSync(d)) {
        let isDir = false;
        try {
          isDir = statSync(d).isDirectory();
        } catch {
          isDir = false;
        }
        if (!isDir) {
          throw new CatalogPyError("FileExistsError", "[Errno 17] File exists: '" + d + "'");
        }
        return;
      }
      mkdirSync(d, { recursive: true });
    },
    exists: (p: string) => existsSync(p),
    getsize: (p: string) => statSync(p).size,
    replace: (a: string, b: string) => { renameSync(a, b); },
    appendUtf8: (p: string, text: string) => {
      // ⚠️ Python: with open(path, "a", encoding="utf-8") as f: f.write(line)
      //    ⇒ **先建文件再编码**（编码失败时文件已经存在且为空）
      const fd = openSync(p, "a");
      try {
        writeSync(fd, encodeUtf8Strict(text));
      } finally {
        closeSync(fd);
      }
    },
  };
  const maxBytesV = tr.get("max_bytes");
  const maxBytes = maxBytesV instanceof PyNum ? Number(maxBytesV.raw) : 268435456;

  const opsOut: PyVal[] = [];
  const ops = (c.get("ops") || []) as PyVal[];
  for (const opV of ops) {
    if (!Array.isArray(opV)) { opsOut.push(catalogErr(new Error("未知 op"))); continue; }
    const name = pyStr(opV[0]);
    const a = opV.slice(1) as PyVal[];
    try {
      let v: PyVal;
      if (name === "breaker_fail") {
        const args = a[0] as PyVal[];
        breakerFail(br, rtNum(args[2]), args[0], args[1]);
        v = null;
      } else if (name === "breaker_open") {
        v = breakerOpen(br, rtNum(a[0]));
      } else if (name === "breaker_ok") {
        breakerOk(br);
        v = null;
      } else if (name === "breaker_error") {
        const d = new PyDict();
        d.set("cls", "RuntimeError");
        d.set("msg", breakerErrorMsg(br));
        v = d;
      } else if (name === "breaker_state") {
        const d = new PyDict();
        d.set("fails", numOut(br.upFails));
        d.set("timeouts", numOut(br.upTimeouts));
        d.set("fail_at", new PyNum(pyFloatRepr(br.upFailAt)));
        v = d;
      } else if (name === "timeout_for") {
        v = gatewayTimeoutFor(cfg, a[0]);
      } else if (name === "cfg_timeout_for") {
        v = cfg.timeoutFor(a[0]);
      } else if (name === "long_ctx") {
        v = longCtx(cfg, a[0]);
      } else if (name === "trace_max_bytes") {
        v = new PyNum(String(traceMaxBytes(a[0] === null ? null : pyStr(a[0]))));
      } else if (name === "set_clean_time") {
        setCleanTime(box, a[0]);
        v = null;
      } else if (name === "take_clean_time") {
        v = takeCleanTime(box);
      } else if (name === "forward_clean_time") {
        calls.length = 0;
        forwardCleanTime(up, a[0]);
        v = calls.slice() as unknown as PyVal;
      } else if (name === "reset_stream_events") {
        resetStreamEvents(box);
        v = null;
      } else if (name === "note_stream_event") {
        const args = a[0] as PyVal[];
        noteStreamEvent(box, args[0], args[1]);
        v = null;
      } else if (name === "take_stream_events") {
        v = takeStreamEvents(box) as unknown as PyVal;
      } else if (name === "trace") {
        const args = a[0] as PyVal[];
        seed();
        traceWrite(io, {
          traceDir: trDir === "" ? "" : trRoot,
          now: rtNum(args[2]),
          kind: args[0],
          text: args[1],
          extra: args.length > 3 ? args[3] : null,
          maxBytes,
        });
        v = rtListDir(trRoot);
      } else {
        throw new Error("未知 op: " + name);
      }
      opsOut.push(v);
    } catch (err) {
      opsOut.push(catalogErr(err));
    }
  }
  const res = new PyDict();
  res.set("ops", opsOut);
  return res;
}

function runCatalogCase(c: PyDict): PyDict {
  const env: Record<string, string | undefined> = {};
  const envV = c.get("env");
  if (envV instanceof PyDict) {
    for (const k of envV.keys) {
      const v = envV.get(k);
      env[k] = typeof v === "string" ? v : pyStr(v as PyVal);
    }
  }
  // ⚠️ `$TMP` 占位：判据脚本给的临时目录（真实文件系统用例用）
  const tmpRoot = process.env["CATALOG_DIFF_TMP"] ?? "";
  for (const k of Object.keys(env)) {
    const v = env[k];
    if (typeof v === "string") env[k] = v.split("$TMP").join(tmpRoot);
  }
  // ⚠️ 档位文件走**虚拟文件系统**（判据零落盘 ⇒ 不污染任何真实文件）
  const vfs = new Map<string, { mtime: number; bytes: Uint8Array }>();
  const vfsV = c.get("vfs");
  if (vfsV instanceof PyDict) {
    for (const p of vfsV.keys) {
      const e = vfsV.get(p);
      if (!(e instanceof PyDict)) continue;
      const mv = e.get("mtime");
      const mtime = mv instanceof PyNum ? Number(mv.raw) : 0;
      const b64v = e.get("b64");
      const txtv = e.get("text");
      const bytes = typeof b64v === "string"
        ? new Uint8Array(Buffer.from(b64v, "base64"))
        : new TextEncoder().encode(typeof txtv === "string" ? txtv : "");
      vfs.set(p, { mtime, bytes });
    }
  }
  const io: CatalogIo = {
    getmtime: (p) => {
      const e = vfs.get(p);
      if (e === undefined) throw new CatalogPyError("OSError", "No such file or directory: " + p);
      return e.mtime;
    },
    readText: (p) => {
      const e = vfs.get(p);
      if (e === undefined) throw new CatalogPyError("OSError", "No such file or directory: " + p);
      // ⚠️ 与生产读盘共用 decodeUtf8Strict（不吞 BOM）
      return decodeUtf8Strict(e.bytes);
    },
  };
  // ⚠️ `$uN` 占位：用例的 units 表（UTF-16 码元）⇒ 运行时拼字符串。
  //    孤立代理对不能写进 fixture（json.dump 写不出、Node 读回来会变 U+FFFD）。
  const units = (c.get("units") || []) as PyVal[];
  const BS = String.fromCharCode(92);
  const UNIT_RE = new RegExp("^" + BS + "$u(" + BS + "d+)$");
  const expandUnit = (x: PyVal): PyVal => {
    if (typeof x !== "string") return x;
    const m = UNIT_RE.exec(x);
    if (m === null) return x;
    const u = units[Number(m[1])];
    if (!Array.isArray(u)) return x;
    return u.map((n) => String.fromCharCode(n instanceof PyNum ? Number(n.raw) : 0)).join("");
  };
  let cache = newTierCache();
  const opsOut: PyVal[] = [];
  const ops = (c.get("ops") || []) as PyVal[];
  for (const opV of ops) {
    if (!Array.isArray(opV)) { opsOut.push(catalogErr(new Error("未知 op"))); continue; }
    const name = pyStr(opV[0]);
    const a = opV.slice(1).map((x) => expandUnit(x)) as CatSV[];
    try {
      let v: PyVal;
      if (name === "gb_code") {
        const g = gbCode(pyStr(a[0] as PyVal));
        v = g === null ? null : numOut(g);
      } else if (name === "gb_table_dump") {
        v = gbTableDump().map(([ch, code]) => [ch, numOut(code)] as PyVal[]);
      } else if (name === "gb_scan") {
        const from = a[0] instanceof PyNum ? Number(a[0].raw) : 0;
        const to = a[1] instanceof PyNum ? Number(a[1].raw) : 0;
        v = gbScan(from, to).map(([cp, code]) => [numOut(cp), numOut(code)] as PyVal[]);
      } else if (name === "pinyin_initial") {
        v = pinyinInitial(pyStr(a[0] as PyVal));
      } else if (name === "bool_of_num") {
        // ⚠️ 裸 JS number 走 truthy 的 number 分支（PyNum 走另一条）⇒ Python bool(float(spec))
        v = truthy(Number(pyStr(a[0] as PyVal)));
      } else if (name === "pinyin_initials") {
        v = pinyinInitials(pyStr(a[0] as PyVal));
      } else if (name === "strip_term") {
        v = stripTerm(a[0]);
      } else if (name === "course_stable_key") {
        v = courseStableKey(a[0]);
      } else if (name === "course_items") {
        v = courseItems(a[0]).map((it) => [it.key, it.name, it.cid] as PyVal[]);
      } else if (name === "build_course_aliases") {
        v = buildCourseAliases(a[0]);
      } else if (name === "build_course_index") {
        v = buildCourseIndex(a[0]);
      } else if (name === "split_model_code") {
        const t = splitModelCode(a[0]);
        v = [t[0], t[1], t[2]];
      } else if (name === "build_model_aliases") {
        v = buildModelAliases(a[0]);
      } else if (name === "build_combined_aliases") {
        v = buildCombinedAliases(a[0], a[1]);
      } else if (name === "tier_file_path") {
        v = tierFilePath(env);
      } else if (name === "load_tiers") {
        const t = loadTiers(cache, env, io);
        v = [t[0], t[1]];
      } else if (name === "model_tier") {
        v = modelTier(a[0], cache, env, io);
      } else if (name === "split_by_tier") {
        const t = splitByTier(a[0], cache, env, io);
        v = [t[0], t[1]];
      } else if (name === "pick_model") {
        v = pickModel(a[0], a[1]);
      } else if (name === "pick_flagship") {
        v = pickFlagship(a[0]);
      } else if (name === "py_isdigit") {
        v = pyIsDigit(pyStr(a[0] as PyVal));
      } else if (name === "vfs_set") {
        // ⚠️ 判据用：改虚拟档位文件（mtime + 内容）⇒ 测缓存失效 / 不失效
        const p = pyStr(a[0] as PyVal);
        const mv = a[1];
        const mtime = mv instanceof PyNum ? Number(mv.raw) : 0;
        const tv = a[2];
        vfs.set(p, {
          mtime,
          bytes: new TextEncoder().encode(typeof tv === "string" ? tv : ""),
        });
        v = null;
      } else if (name === "vfs_del") {
        vfs.delete(pyStr(a[0] as PyVal));
        v = null;
      } else if (name === "reset_tier_cache") {
        cache = newTierCache();
        v = null;
      } else if (name === "real_load_tiers") {
        // ⭐ 端到端：走**生产实际用的** realCatalogIo()（真 statSync / readFileSync）
        const t = loadTiers(cache, env, realCatalogIo());
        v = [t[0], t[1]];
      } else if (name === "real_tier_cache") {
        v = tierCacheDump(cache);
      } else if (name === "tier_cache") {
        v = tierCacheDump(cache);
      } else {
        throw new Error("未知 op: " + name);
      }
      opsOut.push(v);
    } catch (e) {
      opsOut.push(catalogErr(e));
    }
  }
  const res = new PyDict();
  res.set("ops", opsOut);
  res.set("tier_cache", tierCacheDump(cache));
  // ⚠️ TS 侧专属：Python 是 except Exception: pass（静默）⇒ 判据只断言「确实留痕」
  res.set("tier_swallowed", new PyNum(String(cache.swallowed)));
  return res;
}

function runLogCase(
  fx: Record<string, unknown>, c: Record<string, unknown>, tmp: string,
): Record<string, unknown> {
  const kind = c["kind"] as string;
  const id = c["id"] as string;
  const dir = join(tmp, id);
  const now = (c["now"] as number) ?? 1700000000.0;
  try {
    const env = caseEnv(fx, c, dir);
    if (kind === "default_path") return { path: defaultPath(env) };
    if (kind === "content_enabled") return { value: contentEnabled(env) };
    if (kind === "full_enabled") return { value: fullEnabled(env) };
    if (kind === "incoming_path") return { path: incomingPath(env) };
    if (kind === "scale") {
      return { text: pyScale(mustLoad(c["value_json"] as string) as PyVal) };
    }
    if (kind === "shape") return { text: shape(mustLoad(c["value_json"] as string)) };
    if (kind === "human") {
      applyCap(c["cap"]);
      const rec = mustLoad(c["rec_json"] as string);
      if (!(rec instanceof PyDict)) throw new Error("rec 必须是 dict");
      return { line: human(rec, now) };
    }
    if (kind === "rotate") {
      rmSync(dir, { recursive: true, force: true });
      mkdirSync(dir, { recursive: true });
      const files = (c["files"] || {}) as Record<string, string>;
      for (const [name, content] of Object.entries(files)) {
        writeFileSync(join(dir, name), content);
      }
      rotate(join(dir, c["target"] as string), c["max_bytes"] as number, c["keep"] as number);
      const listing: Record<string, number> = {};
      for (const f of pySorted(readdirSync(dir))) listing[f] = statSync(join(dir, f)).size;
      return { listing };
    }
    if (kind === "event" || kind === "request") {
      rmSync(dir, { recursive: true, force: true });
      mkdirSync(dir, { recursive: true });
      applyCap(c["cap"]);
      const fields = c["fields_json"] ? mustLoad(c["fields_json"] as string) : null;
      if (fields !== null && !(fields instanceof PyDict)) throw new Error("fields 必须是 dict");
      const lines: string[] = [];
      const opts = { env, now, sink: (l: string): void => { lines.push(l); } };
      if (kind === "request") request(fields as PyDict | null, opts);
      else event(c["name"] as string, fields as PyDict | null, opts);
      const p = defaultPath(env);
      return { stdout: lines, file_hex: p ? readHexIfExists(p) : null };
    }
    if (kind === "summarize") {
      return { dumped: pyDump(summarizeBody(mustLoad(c["body_json"] as string), env)) };
    }
    if (kind === "incoming") {
      rmSync(dir, { recursive: true, force: true });
      mkdirSync(dir, { recursive: true });
      const extra = c["extra_json"] ? mustLoad(c["extra_json"] as string) : null;
      if (extra !== null && !(extra instanceof PyDict)) throw new Error("extra 必须是 dict");
      incoming(mustLoad(c["body_json"] as string), extra as PyDict | null, { env, now });
      return {
        in_hex: readHexIfExists(join(dir, "requests_in.jsonl")),
        full_hex: readHexIfExists(join(dir, "requests_full.jsonl")),
      };
    }
    throw new Error("未知用例 kind: " + kind);
  } catch (e) {
    return { error: fmtErr(e) };
  } finally {
    resetReasoningCapProvider();
  }
}

async function main(argv: string[]): Promise<number> {
  const mode = argv[0];
  if (mode === "--batch") {
    const idxPath = argv[1];
    if (!idxPath) {
      process.stderr.write("用法: node src/cli.ts --batch corpus/index.json\n");
      return 2;
    }
    const base = dirname(idxPath);
    // index.json 是我们自己写的合法 JSON（不是上游协议）⇒ 这里可以用 JSON.parse
    const idx = JSON.parse(readFileSync(idxPath, "utf8")) as {
      allowed: string[];
      items: { id: string; file?: string | null }[];
    };
    const out: Record<string, unknown> = {};
    for (const it of idx.items) {
      if (!it.file) continue;
      const text = readText(join(base, it.file));
      out[it.id] = runOne(text, idx.allowed);
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--prompt-batch") {
    const idxPath = argv[1];
    if (!idxPath) {
      process.stderr.write("用法: node src/cli.ts --prompt-batch corpus/prompts/index.json\n");
      return 2;
    }
    const base = dirname(idxPath);
    // index.json 是我们自己写的合法 JSON（不是上游协议）⇒ 这里可以用 JSON.parse
    const idx = JSON.parse(readFileSync(idxPath, "utf8")) as {
      items: { id: string; file?: string | null }[];
    };
    const out: Record<string, unknown> = {};
    for (const it of idx.items) {
      if (!it.file) continue;
      // ⚠️ 记录里的 messages / tools **必须走 pyLoads**：JSON.parse 会把
      //    「整数样式键」提前 ⇒ schema 属性名顺序与 Python dict 插入序不一致
      const raw = readText(join(base, it.file));
      const lr = pyLoads(raw);
      if (!lr.ok || !(lr.value instanceof PyDict)) {
        process.stderr.write("无法解析语料: " + it.file + "\n");
        return 2;
      }
      const rec = lr.value;
      const messages = rec.get("messages");
      const tools = rec.get("tools");
      const compactV = rec.get("compact_lite");
      const fsV = rec.get("forward_system");
      const compact = compactV === true;
      const fs = fsV === true;
      const quest = pickQuest(messages as PyVal, "")[1];
      const text = compact
        ? buildPlainQuestion(messages as PyVal, quest, fs)
        : buildAgentQuestion(messages as PyVal, tools as PyVal, quest, fs, "");
      out[it.id] = { text };
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--env-facts") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --env-facts <cases.json>\n");
      return 2;
    }
    // ⚠️ 键序必须保住 ⇒ 走 pyLoads，不能用 JSON.parse
    const lr = pyLoads(readText(f));
    if (!lr.ok || !(lr.value instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = lr.value.get("cases");
    const out: Record<string, unknown> = {};
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        const idV = c.get("id");
        const id = typeof idV === "string" ? idV : String(idV);
        const factsV = c.get("facts");
        const extraV = c.get("extra");
        const facts = factsV instanceof PyDict ? pyDictToStrMap(factsV) : new Map<string, string>();
        const extra = typeof extraV === "string" ? extraV : "";
        out[id] = { text: formatEnvFacts(facts, extra) };
      }
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--parse") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --parse <file>\n");
      return 2;
    }
    const allowed = [
      "edit", "glob", "grep", "question", "read", "shell", "skill",
      "subagent", "todowrite", "webfetch", "websearch", "write", "execute",
    ];
    writeOut(JSON.stringify(runOne(readText(f), allowed)) + "\n");
    return 0;
  }
  if (mode === "--upstream-batch") {
    const idxPath = argv[1];
    if (!idxPath) {
      process.stderr.write("用法: node src/cli.ts --upstream-batch corpus/prompts/index.json\n");
      return 2;
    }
    const base = dirname(idxPath);
    const idx = JSON.parse(readFileSync(idxPath, "utf8")) as {
      items: { id: string; file?: string | null }[];
    };
    const appCode = process.env["UPSTREAM_SYNTH_APP_CODE"] ?? "FAKE_APPCODE";
    const model = process.env["UPSTREAM_SYNTH_MODEL"] ?? DEFAULT_MODEL;
    const cleanTime = process.env["UPSTREAM_SYNTH_CLEAN_TIME"] ?? "";
    const now = Number(process.env["UPSTREAM_SYNTH_NOW"] ?? "1700000000");
    const randFull = process.env["UPSTREAM_SYNTH_RAND_FULL"] ?? "12345678901234567890123456789012345678";
    const out: Record<string, unknown> = {};
    for (const it of idx.items) {
      if (!it.file) continue;
      const lr = pyLoads(readText(join(base, it.file)));
      if (!lr.ok || !(lr.value instanceof PyDict)) {
        process.stderr.write("无法解析语料: " + it.file + "\n");
        return 2;
      }
      const want = lr.value.get("want");
      const question = typeof want === "string" ? want : pyStr(want as PyVal);
      out[it.id] = requestShape(appCode, question, model, cleanTime, now, randFull, null, CHAT_PATH);
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--upstream-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --upstream-cases <cases.json>\n");
      return 2;
    }
    // fixture 是我们自己写的合法 JSON ⇒ JSON.parse 够用（cookie 名不是整数样式键）
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
    };
    const tmp = process.env["UPSTREAM_SYNTH_TMP"] ?? "";
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) {
      out[c["id"] as string] = runUpstreamCase(c, tmp);
    }
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--frames-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --frames-cases <cases.json>\n");
      return 2;
    }
    // fixture 是我们自己写的合法 JSON（字符串里可能带 \\udXXX 孤立代理对）⇒ JSON.parse 够用
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
      now?: number;
    };
    const now = fx.now ?? 1700000000;
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = await runFramesCase(c, now);
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--tokens-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --tokens-cases <cases.json>\n");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as { cases: Record<string, unknown>[] };
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = runTokensCase(c);
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  if (mode === "--reasoning-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --reasoning-cases <cases.json>");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as { cases: Record<string, unknown>[] };
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = runReasoningCase(c);
    writeOut(JSON.stringify(out) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--http-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --http-cases <cases.json>");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
    };
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = runHttpCase(fx, c);
    writeOut(JSON.stringify(out) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--chat-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --chat-cases <cases.json>\n");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
    };
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = await runChatCase(fx, c);
    writeOut(JSON.stringify(out) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--stream-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --stream-cases <cases.json>\n");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
    };
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = await runStreamCase(fx, c);
    writeOut(JSON.stringify(out) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--speed-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --speed-cases <cases.json>\n");
      return 2;
    }
    const tmp = process.env["SPEED_DIFF_TMP"] ?? "";
    // ⚠️ fixture 里有裸 NaN / Infinity ⇒ 必须走 pyLoads（JSON.parse 会炸）
    const flr = pyLoads(readText(f));
    const fx = flr.ok ? flr.value : null;
    if (fx === null || !(fx instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = fx.get("cases");
    const out = new PyDict();
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        out.set(pyStr(c.get("id")), runSpeedCase(fx, c, tmp));
      }
    }
    // ⚠️ 用 pyDump（不是 JSON.stringify）：NaN / Infinity 必须按 Python 的字面量写
    writeOut(pyDump(out as unknown as DumpVal) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--catalog-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --catalog-cases <cases.json>\n");
      return 2;
    }
    // ⚠️ fixture 里可能有裸 NaN / 孤立代理对 ⇒ 必须走 pyLoads（JSON.parse 会炸）
    const flr = pyLoads(readText(f));
    const fx = flr.ok ? flr.value : null;
    if (fx === null || !(fx instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = fx.get("cases");
    const out = new PyDict();
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        out.set(pyStr(c.get("id")), runCatalogCase(c));
      }
    }
    // ⚠️ 用 dumpAscii（ensure_ascii=True）：孤立代理对两边都无损
    writeOut(dumpAscii(out as unknown as DumpVal) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--select-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --select-cases <cases.json>\n");
      return 2;
    }
    const flr = pyLoads(readText(f));
    const fx = flr.ok ? flr.value : null;
    if (fx === null || !(fx instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = fx.get("cases");
    const out = new PyDict();
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        out.set(pyStr(c.get("id")), runSelectCase(c));
      }
    }
    // ⚠️ 用 dumpAscii（ensure_ascii=True）：两边无损
    writeOut(dumpAscii(out as unknown as DumpVal) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--runtime-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --runtime-cases <cases.json>\n");
      return 2;
    }
    if (!process.env["RUNTIME_DIFF_TMP"]) {
      process.stderr.write("缺 RUNTIME_DIFF_TMP（trace 对拍用的临时根目录）\n");
      return 2;
    }
    const flr = pyLoads(readText(f));
    const fx = flr.ok ? flr.value : null;
    if (fx === null || !(fx instanceof PyDict)) {
      process.stderr.write("无法解析: " + f + "\n");
      return 2;
    }
    const cases = fx.get("cases");
    const out = new PyDict();
    if (Array.isArray(cases)) {
      for (const c of cases) {
        if (!(c instanceof PyDict)) continue;
        out.set(pyStr(c.get("id")), runRuntimeCase(c));
      }
    }
    writeOut(dumpAscii(out as unknown as DumpVal) + String.fromCharCode(10));
    return 0;
  }
  if (mode === "--log-cases") {
    const f = argv[1];
    if (!f) {
      process.stderr.write("用法: node src/cli.ts --log-cases <cases.json>\n");
      return 2;
    }
    const fx = JSON.parse(readFileSync(f, "utf8")) as {
      cases: Record<string, unknown>[];
      base_env?: Record<string, string>;
    };
    const tmp = process.env["LOG_DIFF_TMP"] ?? "";
    const out: Record<string, unknown> = {};
    for (const c of fx.cases) out[c["id"] as string] = runLogCase(fx, c, tmp);
    writeOut(JSON.stringify(out) + "\n");
    return 0;
  }
  process.stderr.write("用法: node src/cli.ts --batch <index.json> | --parse <file> | --prompt-batch <index.json> | --upstream-batch <index.json> | --upstream-cases <cases.json> | --frames-cases <cases.json> | --tokens-cases <cases.json> | --log-cases <cases.json> | --reasoning-cases <cases.json> | --http-cases <cases.json> | --catalog-cases <cases.json> | --select-cases <cases.json> | --runtime-cases <cases.json>\n");
  return 2;
}

main(process.argv.slice(2)).then(
  (code) => {
    process.exitCode = code;
  },
  (e) => {
    process.stderr.write(String((e as Error).stack ?? e) + "\n");
    process.exitCode = 1;
  },
);
