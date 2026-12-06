// upstreamclient.ts —— 真打上游的客户端封装（阶段 6 · 最小可起网关）
//
// ⭐ 为什么单独一层：src/upstream/http.ts **刻意不带默认传输**（阶段 3a 的判据要离线跑、
//    不可能误打上游）。真发包在这里接上，http.ts / sse.ts / body.ts / headers.ts 一行不改。
//
// ⚠️ 已知差异（登记在 docs/TS侧待修清单）：
//    · 凭证过期后的自动续期（Python _refresh_credentials → sidecar）**未实现**：
//      过期就抛明确错误，不静默重试。
//    · 图谱课 MapCourse 客户端**未搬** ⇒ mapInfo() 抛 NotImplementedError（不静默返回空）。
//    · URL 编码用 encodeURIComponent；Python urllib.parse.quote(safe="") 额外不转义
//      的字符集是 _.-~ 与字母数字，JS 多保留了 !'()* ⇒ 仅影响含这些字符的 courseId。
import * as https from "node:https";
import { PyDict, PyNum, pyLoads, type PyVal } from "../protocol/pyjson.ts";
import { pyStr, pyTruthy } from "../prompt/pystr.ts";
import { CLOUD_API, CHAT_PATH } from "../upstream/consts.ts";
import { buildHeaders, wireHeaders, type HeaderList } from "../upstream/headers.ts";
import {
  buildPostRequest, buildStreamRequest, isAuthExpired, type PostRequest,
} from "../upstream/http.ts";
import { refreshCredentials } from "../upstream/refresh.ts";
import { createSseParser, chatOnce as foldEvents, type SseEvent } from "../upstream/sse.ts";
import { pyDecodeUtf8Replace } from "../upstream/pytext.ts";
import type { UpstreamConfig } from "../upstream/config.ts";

// ── 传输 ────────────────────────────────────────────────────────────────

/** 上游读超时（Python: TimeoutError ⇒ ask/ask_stream 靠 isinstance 判熔断） */
export class UpstreamTimeoutError extends Error {
  readonly pyName = "TimeoutError";
  constructor(msg = "上游读超时（socket 空闲超过 timeout）") {
    super(msg);
    this.name = "UpstreamTimeoutError";
  }
}

/**
 * 上游凭证已作废（401 / 未登录）且**没有续期能力** ⇒ 明确报错。
 * ⚠️ 2026-12-06 判据抓到的真问题：原来这里会**静默返回空课程目录**，
 *    warmup 假装成功 ⇒ 之后所有请求报「课程不存在」，看不出真正原因。
 */
export class UpstreamAuthExpiredError extends Error {
  readonly pyName = "RuntimeError";
  constructor(msg: string) {
    super("上游凭证已作废（401）：" + msg + " ⇒ 需要续期（sidecar）");
    this.name = "UpstreamAuthExpiredError";
  }
}

/** 图谱课客户端未搬 ⇒ 明确报错，不静默当「没有图谱课」 */
export class NotImplementedUpstreamError extends Error {
  readonly pyName = "NotImplementedError";
  constructor(what: string) {
    super("TS 侧尚未移植：" + what);
    this.name = "NotImplementedUpstreamError";
  }
}

export interface NetResponse {
  status: number;
  headers: HeaderList;
  body: Uint8Array;
}

export interface NetStream {
  status: number;
  headers: HeaderList;
  chunks: AsyncIterable<Uint8Array>;
  close(): void;
}

export type NetPost = (req: PostRequest) => Promise<NetResponse>;
export type NetGet = (url: string, headers: HeaderList, timeout: number) => Promise<NetResponse>;
export type NetStreamOpen = (req: PostRequest) => Promise<NetStream>;

function toHeaderList(h: Record<string, string | string[] | undefined>): HeaderList {
  const out: HeaderList = [];
  for (const [k, v] of Object.entries(h)) {
    if (v === undefined) continue;
    out.push([k, Array.isArray(v) ? v.join(", ") : String(v)]);
  }
  return out;
}

function concat(chunks: Uint8Array[]): Uint8Array {
  let n = 0;
  for (const c of chunks) n += c.length;
  const out = new Uint8Array(n);
  let o = 0;
  for (const c of chunks) { out.set(c, o); o += c.length; }
  return out;
}

function splitUrl(url: string): { hostname: string; port: number; path: string } {
  const u = new URL(url);
  return {
    hostname: u.hostname,
    port: u.port ? Number(u.port) : 443,
    path: u.pathname + u.search,
  };
}

/** ⭐ inter-read 超时：Node 的 request.setTimeout 就是 socket 空闲超时，与 Python 同语义 */
export const nodePost: NetPost = (req) => new Promise((resolve, reject) => {
  const t = splitUrl(req.url);
  const r = https.request({
    hostname: t.hostname, port: t.port, path: t.path, method: "POST",
    headers: Object.fromEntries(req.headers),
  }, (res) => {
    const chunks: Uint8Array[] = [];
    res.on("data", (c: Buffer) => chunks.push(new Uint8Array(c)));
    res.on("end", () => resolve({
      status: res.statusCode || 0,
      headers: toHeaderList(res.headers),
      body: concat(chunks),
    }));
    res.on("error", reject);
  });
  // ⚠️⚠️ **单位**：req.timeout 是**秒**（Python urllib 语义），Node 的 setTimeout 要**毫秒**。
  //    2026-12-06 真上游首跑抓到的真 bug：漏了 ×1000 ⇒ 120 秒被当成 120 毫秒 ⇒
  //    warmup 的第一个请求 286ms 就报「上游读超时」，整台网关起不来。
  r.setTimeout(req.timeout * 1000, () => r.destroy(new UpstreamTimeoutError()));
  r.on("error", reject);
  if (req.body) r.write(req.body);
  r.end();
});

export const nodeGet: NetGet = (url, headers, timeout) => new Promise((resolve, reject) => {
  const t = splitUrl(url);
  const r = https.request({
    hostname: t.hostname, port: t.port, path: t.path, method: "GET",
    headers: Object.fromEntries(wireHeaders(headers)),
  }, (res) => {
    const chunks: Uint8Array[] = [];
    res.on("data", (c: Buffer) => chunks.push(new Uint8Array(c)));
    res.on("end", () => resolve({
      status: res.statusCode || 0,
      headers: toHeaderList(res.headers),
      body: concat(chunks),
    }));
    res.on("error", reject);
  });
  // ⚠️⚠️ 同上：timeout 是**秒** ⇒ ×1000（漏了就是 120ms 超时）
  r.setTimeout(timeout * 1000, () => r.destroy(new UpstreamTimeoutError()));
  r.on("error", reject);
  r.end();
});

export const nodeStream: NetStreamOpen = (req) => new Promise((resolve, reject) => {
  const t = splitUrl(req.url);
  const r = https.request({
    hostname: t.hostname, port: t.port, path: t.path, method: "POST",
    headers: Object.fromEntries(req.headers),
  }, (res) => {
    const chunks: AsyncIterable<Uint8Array> = {
      async *[Symbol.asyncIterator]() {
        for await (const c of res) yield new Uint8Array(c as Buffer);
      },
    };
    resolve({
      status: res.statusCode || 0,
      headers: toHeaderList(res.headers),
      chunks,
      close: () => { try { res.destroy(); } catch { /* pass */ } },
    });
  });
  // ⚠️⚠️ **单位**：req.timeout 是**秒**（Python urllib 语义），Node 的 setTimeout 要**毫秒**。
  //    2026-12-06 真上游首跑抓到的真 bug：漏了 ×1000 ⇒ 120 秒被当成 120 毫秒 ⇒
  //    warmup 的第一个请求 286ms 就报「上游读超时」，整台网关起不来。
  r.setTimeout(req.timeout * 1000, () => r.destroy(new UpstreamTimeoutError()));
  r.on("error", reject);
  if (req.body) r.write(req.body);
  r.end();
});

// ── 上游接口（对齐 Python Upstream）─────────────────────────────────────

export interface UpstreamClient {
  /** Python Upstream.list_courses() */
  listCourses(): Promise<PyVal[]>;
  /** Python Upstream.agent_of_course(course_id) */
  agentOfCourse(courseId: string): Promise<PyVal>;
  /** Python MapCourse.map_info(course_id) —— **未搬**，抛 NotImplementedUpstreamError */
  mapInfo(courseId: string): PyVal;
  /** Python Upstream.models(app_code) */
  models(appCode: PyVal): Promise<PyVal>;
  /** Python Upstream._chat_events(body, timeout) */
  chatEvents(body: PyDict, timeout: number): AsyncIterable<SseEvent>;
  /** Python Upstream._chat_once(body, timeout) */
  chatOnce(body: PyDict, timeout: number): Promise<{ answer: string; reasoning: string; events: string[] }>;
  /** Python Upstream.set_clean_time（Gateway 转发游标） */
  setCleanTime(ct: string): void;
  /** 一次性游标（Gateway 转发用；读走即清） */
  takeCleanTime(): string;
}

export interface UpstreamClientOptions {
  post?: NetPost;
  get?: NetGet;
  stream?: NetStreamOpen;
  /**
   * ⭐ 凭证过期自动续期（Python 侧默认有）。
   * ⚠️ TS 侧**默认关**、main.ts 显式开：判据注入桩上游时若默认开，
   *    续期会去真 ssh sidecar ⇒ 离线判据就不再离线了。
   */
  enableRefresh?: boolean;
  /** 判据注入用：自定义续期行为（优先于 enableRefresh） */
  refresh?: () => Promise<boolean>;
}

/** Python _q(v)：urllib.parse.quote(str(v), safe="") */
function q(v: PyVal): string {
  return encodeURIComponent(pyStr(v));
}

function dictOrEmpty(v: PyVal): PyDict {
  return v instanceof PyDict ? v : new PyDict();
}

export function createUpstreamClient(
  cfg: UpstreamConfig, opts: UpstreamClientOptions = {},
): UpstreamClient {
  const post = opts.post ?? nodePost;
  const get = opts.get ?? nodeGet;
  const stream = opts.stream ?? nodeStream;
  let cleanTime = "";

  /** ⭐ 续期回调（Python: self._refresh_credentials） */
  const refresh = opts.refresh !== undefined
    ? opts.refresh
    : (opts.enableRefresh === true
      ? (): Promise<boolean> => refreshCredentials(cfg, { post })
      : undefined);

  function parseOrFallback(resp: NetResponse): PyVal {
    const lr = pyLoads(pyDecodeUtf8Replace(resp.body));
    if (lr.ok) return lr.value;
    const d = new PyDict();
    d.set("code", new PyNum(String(resp.status)));
    d.set("msg", pyDecodeUtf8Replace(resp.body.slice(0, 300)));
    return d;
  }

  /**
   * Python _post_json：解析失败 ⇒ {code: status, msg: raw[:300]}；
   * 会话过期且续期成功 ⇒ **再打一次**；重试仍解析失败 ⇒ 落回第一次的 d。
   */
  /** 过期时的报错文案（把上游原话带上） */
  function expiredMsg(d: PyVal): string {
    const o = dictOrEmpty(d);
    const m = o.get("msg");
    return pyTruthy(m) ? pyStr(m) : pyStr(o.get("message"));
  }

  async function postJson(path: string, body: PyDict): Promise<PyVal> {
    const mk = (): PostRequest =>
      buildPostRequest(CLOUD_API + path, body, buildHeaders(cfg, false), cfg.timeout);
    const d = parseOrFallback(await post(mk()));
    if (isAuthExpired(d)) {
      // ⚠️ 没有续期能力 ⇒ **明确报错**（不许静默返回空目录）
      if (refresh === undefined) throw new UpstreamAuthExpiredError(expiredMsg(d));
      if (await refresh()) {
        const lr = pyLoads(pyDecodeUtf8Replace((await post(mk())).body));
        if (lr.ok) return lr.value;
        // Python: except Exception: pass ⇒ 落回**第一次**的 d
      }
    }
    return d;
  }

  /** Python _get_json：同样的兜底 + 过期续期重试 */
  async function getJson(path: string): Promise<PyVal> {
    const mk = (): string => CLOUD_API + path;
    const d = parseOrFallback(await get(mk(), buildHeaders(cfg, false), cfg.timeout));
    if (isAuthExpired(d)) {
      if (refresh === undefined) throw new UpstreamAuthExpiredError(expiredMsg(d));
      if (await refresh()) {
        const lr = pyLoads(pyDecodeUtf8Replace(
          (await get(mk(), buildHeaders(cfg, false), cfg.timeout)).body));
        if (lr.ok) return lr.value;
      }
    }
    return d;
  }

  async function listCourses(): Promise<PyVal[]> {
    const body = new PyDict();
    body.set("keyword", "");
    body.set("term", "");
    body.set("schoolId", cfg.schoolId);
    body.set("status", new PyNum("2"));
    body.set("page", new PyNum("1"));
    body.set("size", new PyNum("16"));
    const r = await postJson("/student-course/student/index/queryStudentCourse", body);
    const data = dictOrEmpty(dictOrEmpty(r).get("data"));
    const list = data.get("list");
    return Array.isArray(list) ? (list as PyVal[]) : [];
  }

  /** Python _term_of(course_id) */
  async function termOf(courseId: string): Promise<string> {
    for (const c of await listCourses()) {
      const d = dictOrEmpty(c);
      if (pyStr(d.get("courseId")) !== pyStr(courseId)) continue;
      const tl = d.get("termList");
      if (!Array.isArray(tl)) continue;
      for (const t of tl as PyVal[]) {
        const td = dictOrEmpty(t);
        if (pyTruthy(td.get("termId"))) return pyStr(td.get("termId"));
      }
    }
    return "";
  }

  async function agentOfCourse(courseId: string): Promise<PyVal> {
    const r = await getJson("/basic-course/agentBotCourse/getByCourseId?courseId=" + q(courseId));
    const code = dictOrEmpty(dictOrEmpty(r).get("data")).get("code");
    if (!pyTruthy(code)) return null;
    const detailBody = new PyDict();
    detailBody.set("appsCode", code);
    const detail = await postJson("/polymasApp/user/relation/agent/queryAgentDetail", detailBody);
    const d = dictOrEmpty(dictOrEmpty(detail).get("data"));
    const out = new PyDict();
    out.set("appCode", code);
    out.set("appName", d.get("appName"));
    out.set("appType", d.get("appType"));
    out.set("appCategory", d.get("appCategory"));
    out.set("isV5", pyTruthy(d.get("isV5")));
    out.set("friendNid", code);
    const term = await termOf(courseId);
    if (term) {
      const relBody = new PyDict();
      relBody.set("userNid", cfg.userNid);
      relBody.set("terminalType", "PC");
      relBody.set("term", term);
      relBody.set("roleTypeForPC", "PC_STUDENT");
      relBody.set("courseId", courseId);
      const rel = await postJson("/polymasApp/user/relation/new/agent/list", relBody);
      const items = dictOrEmpty(rel).get("data");
      if (Array.isArray(items)) {
        for (const it of items as PyVal[]) {
          const id = dictOrEmpty(it);
          if (pyStr(id.get("appType")) === "AUTO_SMART_ROBOT") {
            out.set("friendNid", id.get("friendNid"));
            out.set("friendNickName", id.get("friendNickName"));
            break;
          }
        }
      }
    }
    return out;
  }

  async function models(appCode: PyVal): Promise<PyVal> {
    const r = await getJson("/chatim/v1/robot/model/properties?appCode=" + q(appCode));
    const m = dictOrEmpty(dictOrEmpty(r).get("data")).get("models");
    return Array.isArray(m) ? (m as PyVal[]) : [];
  }

  async function* chatEvents(body: PyDict, timeout: number): AsyncGenerator<SseEvent> {
    const req = buildStreamRequest(CLOUD_API + CHAT_PATH, body, buildHeaders(cfg, true), timeout);
    const resp = await stream(req);
    const parser = createSseParser();
    try {
      for await (const chunk of resp.chunks) {
        parser.feed(chunk);
        for (const ev of parser.drain()) yield ev;
      }
      parser.flush();
      for (const ev of parser.drain()) yield ev;
    } finally {
      resp.close();
    }
  }

  async function chatOnce(body: PyDict, timeout: number) {
    const evs: SseEvent[] = [];
    for await (const ev of chatEvents(body, timeout)) evs.push(ev);
    return foldEvents(evs);
  }

  return {
    listCourses,
    agentOfCourse,
    mapInfo: (_courseId: string): PyVal => {
      throw new NotImplementedUpstreamError("图谱课 MapCourse 客户端");
    },
    models,
    chatEvents,
    chatOnce,
    setCleanTime: (ct: string) => { cleanTime = ct || ""; },
    takeCleanTime: () => {
      const v = cleanTime;
      cleanTime = "";
      return v;
    },
  };
}
