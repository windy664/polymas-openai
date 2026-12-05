// handler.ts —— OpenAI 兼容层的**响应外壳**（4b-2）
//
// ⭐ 设计：Handler 的核心写成「请求 → 响应字节」的**纯函数**，不碰 socket。
//   ⇒ 判据能用假 wfile 驱动 Python 的 do_GET/do_POST，逐字节对拍，
//     既能冻结时间（created / time_ns），又零网络、不占端口。
//
// ⚠️ 本文件只搬 4b-2：响应外壳 / 鉴权 / GET 路由 / POST 早退 / 空答复保护。
//   流式状态机（agent 缓冲 + 闸门 + HOLD 尾巴）在 4b-4。
import { PyDict, pyLoads, type PyVal } from "../protocol/pyjson.ts";
import { pyDump, encodeUtf8Strict, type DumpVal } from "../openai/pydump.ts";
import { pyLen, pySlice, pyIntStrict, pyTruthy } from "../prompt/pystr.ts";

export type Headers = [string, string][];

export interface Response {
  status: number;
  headers: Headers;
  body: Uint8Array;
}

/** 网关侧能力（阶段 5 才有真实实现；这里只要接口） */
export interface Gateway {
  apiKey(): string;
  upstreamModels(course: string): unknown[];
}

export interface Request {
  method: string;
  path: string;
  headers: Record<string, string>;
  body: Uint8Array;
}

export interface Deps {
  env: Record<string, string | undefined>;
  /** /health 的新鲜度报告（判据注入；真实实现读 /proc 与源码 mtime） */
  freshness(): {
    fresh: boolean | null;
    started_at_iso: string;
    source_newest_iso: string;
    stale_files: string[];
  };
  /** /polymas/env 的诊断（判据注入；真实实现探测本机能力） */
  envReport(): DumpVal;
}

/** HTTP header 查找（大小写不敏感，与 Python 的 HTTPMessage 一致） */
export function headerOf(h: Record<string, string>, name: string): string {
  const want = name.toLowerCase();
  for (const k of Object.keys(h)) {
    if (k.toLowerCase() === want) return h[k];
  }
  return "";
}

/** header 是否存在（Python 的 HTTPMessage.get 有默认值，**存在但为空**不算缺） */
export function headerHas(h: Record<string, string>, name: string): boolean {
  const want = name.toLowerCase();
  for (const k of Object.keys(h)) {
    if (k.toLowerCase() === want) return true;
  }
  return false;
}

/** Python _env_int(name, default)：非法值 ⇒ 退回默认，不炸 */
export function envInt(env: Record<string, string | undefined>, name: string, def: number): number {
  const raw = env[name];
  const v = (raw === undefined || raw === null ? "" : String(raw)).trim();
  if (!v) return def;
  // Python int()：十进制、可带正负号、允许数字间的下划线；小数点/十六进制都抛
  if (!/^[+-]?\d+(?:_\d+)*$/.test(v)) return def;
  const n = parseInt(v.replace(/_/g, ""), 10);
  return Number.isSafeInteger(n) ? n : def;
}

/** Python _json(code, obj) */
export function jsonResponse(code: number, obj: DumpVal): Response {
  const raw = encodeUtf8Strict(pyDump(obj));
  return {
    status: code,
    headers: [
      ["Content-Type", "application/json; charset=utf-8"],
      ["Content-Length", String(raw.length)],
    ],
    body: raw,
  };
}

function errObj(message: string, type?: string): PyDict {
  const inner = new PyDict();
  inner.set("message", message);
  if (type !== undefined) inner.set("type", type);
  const d = new PyDict();
  d.set("error", inner);
  return d;
}

const NOT_FOUND = () => {
  const d = new PyDict();
  d.set("error", "not found");
  return d;
};

/** Python _check_auth()：没设 key 就直接放行（向后兼容） */
export function checkAuth(gw: Gateway, req: Request): Response | null {
  const key = gw.apiKey();
  if (!key) return null;
  const got = headerOf(req.headers, "Authorization").trim();
  if (got === "Bearer " + key) return null;
  return jsonResponse(401, errObj("无效的 API key", "invalid_request_error"));
}

// ── 流式空答复保护（纯函数部分）──────────────────────────────────────────

export const STREAM_EMPTY_NOTE = "[网关] 上游这一轮没有返回任何内容，本轮未完成；请重试。";

/** 缺省开；POLYMAS_STREAM_EMPTY_GUARD=0 回退 */
export function streamEmptyGuardOn(env: Record<string, string | undefined>): boolean {
  const v = env["POLYMAS_STREAM_EMPTY_GUARD"];
  return (v === undefined || v === null ? "" : String(v)).trim() !== "0";
}

/** Python _fmt_stream_events(events)：上游非答复事件压成一句（最多 4 条，截 200 码点） */
export function fmtStreamEvents(events: [string, unknown][] | null | undefined): string {
  if (!events || events.length === 0) return "";
  const parts: string[] = [];
  for (const [kind, text] of events.slice(0, 4)) {
    parts.push(String(kind) + (text ? "=" + String(text) : ""));
  }
  return pySlice(parts.join("; "), 0, 200);
}

// ── GET 路由 ──────────────────────────────────────────────────────────────

/** Python _agent_lane_mode()：off / tool-history */
export function agentLaneMode(env: Record<string, string | undefined>): string {
  const v = (env["POLYMAS_AGENT_LANE_MODEL"] ?? "0");
  const s = String(v).trim().toLowerCase();
  if (s === "1" || s === "on" || s === "true" || s === "yes") return "tool-history";
  return "off";
}

/** Python _clean_time_mode()：off / agent / always（未知值一律 off） */
export function cleanTimeMode(env: Record<string, string | undefined>): string {
  const s = String(env["POLYMAS_CLEAN_TIME"] ?? "").trim().toLowerCase();
  return s === "off" || s === "agent" || s === "always" ? s : "off";
}

function queryOf(path: string, key: string): string {
  const i = path.indexOf("?");
  if (i < 0) return "";
  const q = path.slice(i + 1);
  for (const kv of q.split("&")) {
    const eq = kv.indexOf("=");
    const k = eq < 0 ? kv : kv.slice(0, eq);
    const v = eq < 0 ? "" : kv.slice(eq + 1);
    if (k === key) return decodeURIComponent(v.replace(/\+/g, " "));
  }
  return "";
}

export function handleGet(gw: Gateway, req: Request, deps: Deps): Response {
  const path = req.path.split("?")[0];
  if (path === "/health") {
    const f = deps.freshness();
    const d = new PyDict();
    d.set("status", "ok");
    d.set("code_fresh", f.fresh);
    d.set("started_at", f.started_at_iso);
    d.set("source_newest", f.source_newest_iso);
    d.set("stale_files", f.stale_files);
    d.set("agent_lane_mode", agentLaneMode(deps.env));
    d.set("clean_time_mode", cleanTimeMode(deps.env));
    return jsonResponse(200, d);
  }
  if (path === "/polymas/models") {
    try {
      const course = queryOf(req.path, "course");
      const d = new PyDict();
      d.set("models", gw.upstreamModels(course));
      return jsonResponse(200, d);
    } catch (e) {
      return jsonResponse(500, errObj(String((e as Error).message)));
    }
  }
  if (path === "/polymas/env") {
    try {
      return jsonResponse(200, deps.envReport());
    } catch (e) {
      return jsonResponse(500, errObj(String((e as Error).message)));
    }
  }
  return jsonResponse(404, NOT_FOUND());
}

// ── POST 早退（4b-3/4b-4 才接正文）───────────────────────────────────────

export interface PostEarly {
  resp: Response | null;
  /** 解析出来的请求体（早退没触发时） */
  req: PyDict | null;
  /** 早退时要不要记一条 request 日志（tools 非数组那条） */
  logFields: Record<string, unknown> | null;
}

export function handlePostEarly(gw: Gateway, req: Request): PostEarly {
  if (req.path !== "/v1/chat/completions") {
    return { resp: jsonResponse(404, NOT_FOUND()), req: null, logFields: null };
  }
  const unauth = checkAuth(gw, req);
  if (unauth !== null) return { resp: unauth, req: null, logFields: null };

  // ⚠️ Python: `n = int(self.headers.get("Content-Length", "0"))`
  //    ⇒ 头**存在**但不是合法整数 ⇒ ValueError 冒出去（不是 400，是连接被重置）
  const n = headerHas(req.headers, "Content-Length")
    ? pyIntStrict(headerOf(req.headers, "Content-Length")) : 0;
  const raw = req.body;
  // Python `rfile.read(n)`：n < 0 ⇒ 读到 EOF（全部）；n > 实际长度 ⇒ 读到什么算什么
  const slice = n < 0 ? raw : raw.subarray(0, n);
  // ⚠️ Python `json.loads(bytes)` 解码失败 ⇒ UnicodeDecodeError ⇒ 被 except 吞成 400
  let text = "";
  try {
    text = new TextDecoder("utf-8", { fatal: true }).decode(slice);
  } catch {
    return { resp: jsonResponse(400, errObj("bad json")), req: null, logFields: null };
  }
  // ⭐ 用 pyLoads（Python json.loads 的逐字移植）⇒ 拿到的就是 **PyDict**
  //    ⇒ 4b-3 的 textOf / roleOf / pyDump 全靠 PyVal 语义，不能用 JSON.parse
  const lr = pyLoads(text === "" ? "{}" : text);
  if (!lr.ok) {
    return { resp: jsonResponse(400, errObj("bad json")), req: null, logFields: null };
  }
  const parsed = lr.value;
  if (!(parsed instanceof PyDict)) {
    // ⚠️ Python 这里**不早退**：非 dict ⇒ 后面 req.get() 抛 AttributeError ⇒ 连接被重置。
    //    TS 侧记为已知偏差（docs/TS侧待修清单-2026-12-05.md），先回 400。
    return { resp: jsonResponse(400, errObj("bad json")), req: null, logFields: null };
  }
  const rawTools = parsed.get("tools");
  if (rawTools !== null && !Array.isArray(rawTools)) {
    return {
      resp: jsonResponse(400, errObj("tools 必须是数组", "invalid_request_error")),
      req: null,
      logFields: {
        status: 400, ok: 0, error: "tools 必须是数组",
        stream: pyTruthy(parsed.get("stream")) ? 1 : 0,
      },
    };
  }
  return { resp: null, req: parsed, logFields: null };
}
