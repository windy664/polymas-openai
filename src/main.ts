// main.ts —— TS 网关的 HTTP 入口（阶段 6 · 最小可起网关）
//
// ⭐ 装配：configFromEnv → loadCredentials → TsGateway.warmup() → createServer。
//    请求路径：GET → handleGet；POST → handlePostEarly → 非流式 handleChatNonStream
//    / 流式 handleChatStream（两者都已逐字对拍过 Python）。
//
// ⛔ 红线（2026-12-06）：**绝不用 8402**（生产网关）⇒ 启动时显式拒绝，默认端口 8403
//
// ⚠️ 显式不做（登记在 docs/TS侧待修清单）：
//    · speed.json / requests_in.jsonl / 客户端能力探测（extractClientFacts 等）只做最小实现
//    · freshness() 不做源码 mtime 比对（返回 fresh=null = 未知，不假装新鲜）
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { PyDict, PyNum, type PyVal } from "./protocol/pyjson.ts";
import { request as logRequestEvent, incoming as logIncomingEvent } from "./log/index.ts";
import { pyStr, pyTruthy } from "./prompt/pystr.ts";
import {
  handleGet, handlePostEarly, jsonResponse, envInt,
  type Deps, type Request, type Response,
} from "./server/handler.ts";
import {
  handleChatNonStream, type ChatDeps,
} from "./server/chat.ts";
import {
  handleChatStream, ClientGoneError,
  type StreamDeps, type StreamSink,
} from "./server/stream.ts";
import { configFromEnv, type UpstreamConfig } from "./upstream/config.ts";
import { loadCredentials } from "./upstream/creds.ts";
import { TsGateway } from "./gateway/gateway.ts";

const PROD_PORT = 8402;
const DEFAULT_SHADOW_PORT = 8403;

export interface MainOptions {
  env?: Record<string, string | undefined>;
  port?: number;
  host?: string;
  /** 注入上游客户端（判据打桩用） */
  gateway?: TsGateway;
  /** 跳过 loadCredentials（判据用） */
  skipCredentials?: boolean;
}

function headersOf(req: IncomingMessage): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(req.headers)) {
    if (v === undefined) continue;
    out[k] = Array.isArray(v) ? v.join(", ") : String(v);
  }
  return out;
}

async function readBody(req: IncomingMessage): Promise<Uint8Array> {
  const chunks: Uint8Array[] = [];
  for await (const c of req) chunks.push(new Uint8Array(c as Buffer));
  let n = 0;
  for (const c of chunks) n += c.length;
  const out = new Uint8Array(n);
  let o = 0;
  for (const c of chunks) { out.set(c, o); o += c.length; }
  return out;
}

function writeResponse(res: ServerResponse, r: Response): void {
  if (res.headersSent) {
    try { res.end(); } catch { /* pass */ }
    return;
  }
  const h: Record<string, string> = {};
  for (const [k, v] of r.headers) h[k] = v;
  res.writeHead(r.status, h);
  try { res.end(r.body); } catch { /* pass */ }
}

function errObj(message: string, type?: string): PyDict {
  const inner = new PyDict();
  inner.set("message", message);
  if (type !== undefined) inner.set("type", type);
  const d = new PyDict();
  d.set("error", inner);
  return d;
}

/** JS 值 → PyVal（保持插入序；null/undefined ⇒ None） */
function toPyVal(v: unknown): PyVal {
  if (v === null || v === undefined) return null;
  if (typeof v === "boolean") return v;
  if (typeof v === "number") return new PyNum(String(v));
  if (typeof v === "string") return v;
  if (Array.isArray(v)) return v.map(toPyVal);
  if (typeof v === "object") return toPyDict(v as Record<string, unknown>);
  return String(v);
}

function toPyDict(o: Record<string, unknown>): PyDict {
  const d = new PyDict();
  for (const k of Object.keys(o)) d.set(k, toPyVal(o[k]));
  return d;
}

/** ⭐ 心跳：每 interval 秒往生成器里插一个哨兵（Python _with_heartbeat 的异步等价物） */
async function* withHeartbeat<T>(
  gen: AsyncIterable<T>, onHb: () => void, interval: number,
): AsyncGenerator<T> {
  const it = gen[Symbol.asyncIterator]();
  let done = false;
  let pending: Promise<IteratorResult<T>> | null = null;
  while (!done) {
    if (pending === null) pending = it.next();
    const tick = new Promise<"hb">((resolve) => {
      const t = setTimeout(() => resolve("hb"), interval * 1000);
      if (typeof t.unref === "function") t.unref();
    });
    const winner = await Promise.race([pending.then((r) => ({ r })), tick]);
    if (winner === "hb") {
      try { onHb(); } catch { /* pass */ }
      continue;
    }
    const res = (winner as { r: IteratorResult<T> }).r;
    pending = null;
    if (res.done) { done = true; break; }
    yield res.value;
  }
}

export async function startGateway(opts: MainOptions = {}) {
  const env = opts.env ?? (process.env as Record<string, string | undefined>);
  const addr = env["POLYMAS_ADDR"] || ("127.0.0.1:" + DEFAULT_SHADOW_PORT);
  const host = opts.host ?? (addr.split(":")[0] || "127.0.0.1");
  const port = opts.port ?? Number(addr.split(":")[1] || DEFAULT_SHADOW_PORT);
  // ⛔ 8402 是生产端口：默认拒绝（防止误起撞上生产）；
  //    2026-12-06 切流：确认接管生产时**显式**设 POLYMAS_ALLOW_PROD_PORT=1。
  if (port === PROD_PORT && env["POLYMAS_ALLOW_PROD_PORT"] !== "1") {
    throw new Error(
      "⛔ 端口 " + PROD_PORT + " 是生产端口；确认切流请显式设 POLYMAS_ALLOW_PROD_PORT=1");
  }

  const cfg: UpstreamConfig = configFromEnv(env);
  if (!opts.skipCredentials) {
    loadCredentials(cfg, {});
  }
  // ⭐ 凭证过期自动续期（sidecar）—— 生产必须开；
    //    判据注入 gateway 时不走这条分支，所以离线判据不会真 ssh sidecar。
  const gw = opts.gateway ?? new TsGateway(cfg, {
    env, upstreamOpts: { enableRefresh: true },
  });
  if (opts.gateway === undefined) {
    await gw.warmup();
  }

  const startedAt = new Date().toISOString();
  const logFile = env["POLYMAS_LOG_FILE"] || "";
  const reqLogFile = env["POLYMAS_REQLOG_FILE"] || "";

  const baseDeps = {
    env,
    now: () => Date.now() / 1000,
    nowNs: () => String(BigInt(Date.now()) * 1000000n),
    // ⭐⭐ 走 src/log 的 request()（逐字移植 Python polymas_log.request）：
    //    既写 POLYMAS_LOG_FILE（没设就只打摘要行），也**打一行人类可读摘要**。
    //    ⚠️ Python 是 print() 到 stdout；这里打 **stderr** —— systemd 两者都收进
    //    journal（运维体验不变），但不会污染 stdout（e2e 判据靠 stdout 末行解析 JSON）。
    logRequest: (f: Record<string, unknown>) => {
      logRequestEvent(toPyDict(f), {
        env,
        now: Date.now() / 1000,
        sink: (line: string) => { process.stderr.write(line + "\n"); },
      });
    },
    logIncoming: (req: PyVal, agent: number) => {
      const extra = new PyDict();
      extra.set("agent", new PyNum(String(agent)));
      logIncomingEvent(req, extra, { env, now: Date.now() / 1000 });
    },
    // ⚠️ 最小实现：不写 speed.json（登记在待修清单）
    speedRecord: (_model: string, _secs: number, _o: { ok: boolean; toolOk?: boolean; promptChars?: number }) => { /* no-op */ },
    // ⚠️ 只在 POLYMAS_INJECT_ENV 开启时才会被调用（默认关）
    extractClientFacts: (_sysText: string): PyVal => new PyDict(),
    renderEnv: (_facts: PyVal, _caps: PyVal): string => "",
    detectEnv: (): PyVal => new PyDict(),
  };
  const chatDeps: ChatDeps = baseDeps;

  const getDeps: Deps = {
    env,
    freshness: () => ({
      // ⚠️ 不做源码 mtime 比对 ⇒ null = 未知（不假装新鲜）
      fresh: null,
      started_at_iso: startedAt,
      source_newest_iso: "",
      stale_files: [],
    }),
    envReport: () => {
      const d = new PyDict();
      d.set("runtime", "node-ts");
      d.set("node", process.version);
      d.set("port", new PyNum(String(port)));
      d.set("map_course", false);
      d.set("cred_source", cfg.credSource);
      return d as unknown as never;
    },
  };

  const server = createServer((req, res) => {
    void handle(req, res);
  });

  async function handle(req: IncomingMessage, res: ServerResponse): Promise<void> {
    const url = req.url || "/";
    const headers = headersOf(req);
    try {
      if (req.method === "GET") {
        const rq: Request = { method: "GET", path: url, headers, body: new Uint8Array(0) };
        writeResponse(res, handleGet(gw, rq, getDeps));
        return;
      }
      if (req.method !== "POST") {
        writeResponse(res, jsonResponse(405, errObj("method not allowed") as never));
        return;
      }
      const raw = await readBody(req);
      const rq: Request = { method: "POST", path: url, headers, body: raw };
      const pre = handlePostEarly(gw, rq);
      if (pre.resp !== null) { writeResponse(res, pre.resp); return; }
      const body = pre.req as PyDict;

      if (pyTruthy(body.get("stream"))) {
        let gone = false;
        res.on("close", () => { gone = true; });
        const sink: StreamSink = {
          sendHead: (status, hs) => {
            const h: Record<string, string> = {};
            for (const [k, v] of hs) h[k] = v;
            res.writeHead(status, h);
          },
          write: (chunk) => {
            if (gone) throw new ClientGoneError("BrokenPipeError", "Broken pipe");
            res.write(chunk);
          },
          flush: () => { /* node 的 socket 无 flush 概念 */ },
          closeConnection: () => { try { res.end(); } catch { /* pass */ } },
        };
        const streamDeps: StreamDeps = {
          ...baseDeps,
          heartbeatInterval: () => envInt(env, "POLYMAS_HEARTBEAT", 0),
          sendKeepalive: () => {
            try { res.write(": keep-alive\n\n"); } catch { /* pass */ }
          },
          withHeartbeat,
        };
        const early = await handleChatStream(gw, body, streamDeps, sink);
        if (early !== null) writeResponse(res, early);
        return;
      }
      writeResponse(res, await handleChatNonStream(gw, body, chatDeps));
    } catch (e) {
      writeResponse(res, jsonResponse(500, errObj(
        "网关内部错误：" + String((e as Error).message || e),
        "server_error") as never));
    }
  }

  await new Promise<void>((resolve) => { server.listen(port, host, () => resolve()); });
  return { server, gw, port, host };
}

// 直接 `node src/main.ts` 起服务
if (import.meta.url === "file://" + process.argv[1]) {
  startGateway().then(
    (s) => {
      process.stderr.write("[polymas-ts] 已起： http://" + s.host + ":" + s.port + "\n");
    },
    (e) => {
      const err = e as Error;
      process.stderr.write("[polymas-ts] 启动失败：" + String(err && err.message ? err.message : e) + "\n");
      process.stderr.write("[polymas-ts] 错误类型：" + String(err && err.name ? err.name : typeof e) + "\n");
      if (err && err.stack) process.stderr.write(err.stack + "\n");
      process.exit(1);
    },
  );
}
