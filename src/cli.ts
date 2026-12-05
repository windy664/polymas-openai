// cli.ts —— 对拍入口（tools/diff_ts_py.py 调它）
//   node src/cli.ts --batch corpus/index.json   ⇒ stdout 一个 JSON：{id: {kind, calls|text, diag}}
//   node src/cli.ts --parse <file>              ⇒ 单条（调试用）
import { readFileSync, writeSync } from "node:fs";
import { dirname, join } from "node:path";
import { parseAgentReplySafe } from "./protocol/index.ts";
import { pyLoads, type PyVal, PyDict, pyDumps } from "./protocol/pyjson.ts";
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
function main(argv: string[]): number {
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
  }  process.stderr.write("用法: node src/cli.ts --batch <index.json> | --parse <file> | --prompt-batch <index.json> | --upstream-batch <index.json> | --upstream-cases <cases.json>\n");
  return 2;
}

process.exitCode = main(process.argv.slice(2));
