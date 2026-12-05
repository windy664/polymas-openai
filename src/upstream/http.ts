// http.ts —— _urllib_post / _urllib_post_stream / _post_json 的**语义**（不触网）
//
// ⚠️⚠️ 本模块**没有任何默认传输实现**：transport 必须由调用方注入。
//    这样阶段 3a 的全部判据都能离线跑，也不可能误打上游。
//    真正发包（含 socket 读超时 = 两次读之间的间隔）留给后续阶段接。
import { PyDict, PyNum, pyDumps, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pySlice, pyStr, pyTruthy } from "../prompt/pystr.ts";
import { CLOUD_API } from "./consts.ts";
import { buildHeaders, wireHeaders, type HeaderList } from "./headers.ts";
import type { UpstreamConfig } from "./config.ts";
import { pyDecodeUtf8Replace, pySplitlines } from "./pytext.ts";

export interface PostRequest {
  url: string;
  method: "POST";
  /** 已 latin-1 兜底 + 键 capitalize（= urllib 上线形态） */
  headers: HeaderList;
  /** json.dumps(body, ensure_ascii=False).encode()；body 为 null 时是 null */
  body: Uint8Array | null;
  timeout: number;
  /** ⚠️ socket 读超时（两次读之间的间隔），不是总时长 */
  timeoutSemantics: "inter-read";
}

export interface HttpResponse {
  status: number;
  headers: HeaderList;
  body: Uint8Array;
}

export type Transport = (req: PostRequest) => HttpResponse;

/** Python _urllib_post(url, body, headers, timeout) 的请求构造 */
export function buildPostRequest(
  url: string,
  body: PyDict | null,
  headers: HeaderList,
  timeout: number,
): PostRequest {
  return {
    url,
    method: "POST",
    headers: wireHeaders(headers),
    body: body === null ? null : new TextEncoder().encode(pyDumps(body)),
    timeout,
    timeoutSemantics: "inter-read",
  };
}

/**
 * Python _urllib_post_stream：请求构造与 _urllib_post **完全相同**，
 * 区别只在「不读完」⇒ 返回 response 给调用方逐行读（SSE 用）。
 */
export function buildStreamRequest(
  url: string,
  body: PyDict,
  headers: HeaderList,
  timeout: number,
): PostRequest {
  return buildPostRequest(url, body, headers, timeout);
}

/** Python _is_auth_expired(d)：polymas 会话过期的两种表现 */
export function isAuthExpired(d: PyVal): boolean {
  if (!(d instanceof PyDict)) return false;
  // d.get("code") in (401, "401") —— Python 的 == 语义：401.0 也命中
  const code = d.get("code");
  if (typeof code === "string" && code === "401") return true;
  if (code instanceof PyNum && Number(code.raw) === 401) return true;
  // str(d.get("msg") or d.get("message") or "")
  let v: PyVal = d.get("msg");
  if (!pyTruthy(v)) v = d.get("message");
  if (!pyTruthy(v)) v = "";
  const msg = pyStr(v);
  return msg.includes("未登录") || msg.includes("拒绝访问") || msg.includes("token已失效");
}

/** Python _json_or_sse(raw)：纯 JSON 与 SSE 包装两种封装都认 */
export function jsonOrSse(raw: Uint8Array | string | null): PyDict {
  if (raw === null) return new PyDict();
  const text = pyStrip(typeof raw === "string" ? raw : pyDecodeUtf8Replace(raw));
  if (!text) return new PyDict();
  // text[0] in "{["
  const c0 = Array.from(text)[0];
  if (c0 === "{" || c0 === "[") {
    const lr = pyLoads(text);
    if (!lr.ok) return new PyDict();
    const o = lr.value;
    if (o instanceof PyDict) return o;
    const w = new PyDict();
    w.set("data", o);
    return w;
  }
  for (const line of pySplitlines(text)) {
    const l = pyStrip(line);
    if (!l.startsWith("data:")) continue;
    const payload = pyStrip(pySlice(l, 5));
    if (!payload || payload === "[DONE]") continue;
    const lr = pyLoads(payload);
    if (!lr.ok) continue;
    if (lr.value instanceof PyDict) return lr.value;
  }
  return new PyDict();
}

/** Python _post_json 的解析兜底：解析失败 ⇒ {code: status, msg: raw[:300]} */
function parseOrFallback(resp: HttpResponse): PyVal {
  const lr = pyLoads(pyDecodeUtf8Replace(resp.body));
  if (lr.ok) return lr.value;
  const d = new PyDict();
  d.set("code", new PyNum(String(resp.status)));
  d.set("msg", pyDecodeUtf8Replace(resp.body.slice(0, 300)));
  return d;
}

/**
 * Python Upstream._post_json(path, body)：
 *   解析失败 ⇒ {code: status, msg: raw[:300]}；
 *   会话过期且续期成功 ⇒ **再打一次**，重试解析失败则**落回第一次的 d**。
 */
export function postJson(
  cfg: UpstreamConfig,
  path: string,
  body: PyDict,
  transport: Transport,
  refresh?: () => boolean,
): PyVal {
  const req = (): PostRequest =>
    buildPostRequest(CLOUD_API + path, body, buildHeaders(cfg, false), cfg.timeout);
  const d = parseOrFallback(transport(req()));
  if (isAuthExpired(d) && refresh && refresh()) {
    const lr = pyLoads(pyDecodeUtf8Replace(transport(req()).body));
    if (lr.ok) return lr.value;
    // Python: except Exception: pass ⇒ 落回**第一次**的 d
  }
  return d;
}
