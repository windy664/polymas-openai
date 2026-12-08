// handler.ts —— OpenAI 兼容层的**响应外壳**（4b-2）
//
// ⭐ 设计：Handler 的核心写成「请求 → 响应字节」的**纯函数**，不碰 socket。
//   ⇒ 判据能用假 wfile 驱动 Python 的 do_GET/do_POST，逐字节对拍，
//     既能冻结时间（created / time_ns），又零网络、不占端口。
//
// ⚠️ 本文件只搬 4b-2：响应外壳 / 鉴权 / GET 路由 / POST 早退 / 空答复保护。
//   流式状态机（agent 缓冲 + 闸门 + HOLD 尾巴）在 4b-4。
import { PyDict, pyLoads, pySorted, type PyVal } from "../protocol/pyjson.ts";
import { pyDump, encodeUtf8Strict, type DumpVal } from "../openai/pydump.ts";
import { pyLen, pySlice, pyIntStrict, pyStr, pyTruthy } from "../prompt/pystr.ts";
import { KG_ASSISTANT_MODELS } from "../gateway/select.ts";
import { enrichModelDict } from "../gateway/presets.ts";
import { kimiNativeHistoryModeOf, brokenRetryModeOf, protoRepairModeOf } from "../prompt/switches.ts";
import { idleResetMinutesOf } from "./idle.ts";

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
  // ⚠️ 以下三个是 /v1/models 用的**可选**能力：没有就跳过（对应 Python 的
  //    `except Exception: pass`），所以判据桩不必实现它们。
  /** Python MODEL_ALIASES（静态基线，插入序有意义） */
  staticAliases?(): PyVal;
  /** Python gw.catalog() 的 aliases + codes（运行时探测出来的） */
  probedAliases?(): { aliases: PyVal; codes: Iterable<string> };
  /** Python gw.courses() */
  courses?(): PyVal[];
  /**
   * Python gw.up.agent_of_course(cid) —— /polymas/courses 用。
   * ⚠️ TS 侧读**预热缓存**（同步），Python 是现打上游；warmup 已把所有非图谱课拉过一遍。
   */
  agentOfCourse?(cid: string): PyVal;
  /** Python gw.mapc.map_info(cid) —— TS 侧图谱课客户端未搬 ⇒ 抛 NotImplementedUpstreamError */
  mapInfo?(cid: string): PyVal;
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

// ⛔ 2026-12-06 用户要求：空答复**不许**再往客户端正文写说明（会污染 agent 上下文）
//    ⇒ 只判定 + 记日志；失败走错误帧（见 stream.ts 收尾的 openaiErrorFrame）。

/** Python /polymas/courses 里 map_info 的取值键（顺序逐字照搬） */
const MAP_INFO_KEYS = ["mapUid", "scMapUid", "mapName", "mapCredit", "mapClassHour", "mapAttr"];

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
    d.set("idle_reset_minutes", idleResetMinutesOf(deps.env));
    d.set("kimi_native_history", kimiNativeHistoryModeOf(deps.env));
    d.set("broken_retry", brokenRetryModeOf(deps.env));
    d.set("proto_repair", protoRepairModeOf(deps.env));
    return jsonResponse(200, d);
  }
  if (path === "/v1/models") {
    // ⭐ opencode 这类客户端**靠它选模型**（2026-12-06 真上游跑通后发现 TS 侧缺这个端点
    //    ⇒ 客户端拿不到模型列表 ⇒ 切流后没法选模型）。Python do_GET 的逐条移植。
    const unauth = checkAuth(gw, req);
    if (unauth !== null) return unauth;
    const data: PyVal[] = [];
    const first = new PyDict();
    first.set("id", "polymas");
    first.set("object", "model");
    first.set("owned_by", "polymas");
    first.set("kind", "default");
    data.push(first);
    // 上游可选模型（Python: for m in self.gw.upstream_models()）
    try {
      for (const m of gw.upstreamModels("")) {
        if (!(m instanceof PyDict)) continue;
        const code = m.get("modelCode");
        if (!pyTruthy(code)) continue;
        const row = new PyDict();
        row.set("id", code);
        row.set("object", "model");
        row.set("owned_by", "polymas");
        row.set("display_name", m.get("modelName"));
        const kindV = m.get("kind");
        row.set("kind", pyTruthy(kindV) ? kindV : "upstream");
        const eff = m.get("reasoningEffort");
        if (pyTruthy(eff)) {
          // Python: str(eff).split(",")
          const parts: PyVal[] = [];
          for (const p of pyStr(eff).split(",")) parts.push(p);
          row.set("reasoning_effort", parts);
        }
        // ⭐ 窗口/能力由网关侧补（上游 /polymas/models 只有一个上下文字段都没有的展示信息）
        //    ⇒ 客户端自动发现拿不到窗口，只能套兜底值（实测配 80000，实发 129363）
        const enriched = enrichModelDict(m);
        row.set("limit", enriched.get("limit"));
        row.set("capabilities", enriched.get("capabilities"));
        data.push(row);
      }
    } catch { /* Python: except Exception: pass */ }

    // ⭐ 告诉客户端**课程**怎么传（model 字段的语法）
    const courses: PyVal[] = [];
    try {
      const cs = gw.courses ? gw.courses() : [];
      const kgCodes = pySorted(KG_ASSISTANT_MODELS.map((p) => p[0]));
      for (const c of cs) {
        if (!(c instanceof PyDict)) continue;
        const ctype = pyStr(c.get("courseType"));
        const isKg = ctype === "mapCourse";
        const row = new PyDict();
        row.set("name", c.get("courseName"));
        row.set("courseType", c.get("courseType"));
        // Python f-string：f"polymas/{c.get('courseName')}" ⇒ str(None) 也是 "None"
        row.set("model_syntax", "polymas/" + pyStr(c.get("courseName")));
        row.set("can_switch_model", ctype === "hikeAiCourse");
        row.set("kg_models", isKg ? (kgCodes as unknown as PyVal) : null);
        row.set("switch_note", isKg
          ? "AI 学伴路可切模型（kg-*），但**不查课程知识库**；不指定模型时走 Dify 路（查课程库、模型固定）"
          : "");
        courses.push(row);
      }
    } catch { /* Python: except Exception: pass */ }

    // ⭐⭐ **扁平别名也进 /v1/models**（opencode 的 model id 里不能带 `/`）
    const seenIds = new Set<string>();
    for (const d of data) {
      if (d instanceof PyDict) seenIds.add(pyStr(d.get("id")));
    }
    try {
      const st = gw.staticAliases ? gw.staticAliases() : null;
      if (st instanceof PyDict) {
        for (const alias of st.keys) {
          if (seenIds.has(alias)) continue;
          const target = pyStr(st.get(alias));
          const row = new PyDict();
          row.set("id", alias);
          row.set("object", "model");
          row.set("owned_by", "polymas");
          row.set("probed", false);
          row.set("kind", target.includes("/") ? "combo" : "course");
          row.set("display_name", target + "（别名 " + alias + "）");
          data.push(row);
          seenIds.add(alias);
        }
      }
    } catch { /* pass */ }

    // ⭐⭐⭐ **运行时探测出来的别名**（下学期课名变了也能用）
    try {
      const pr = gw.probedAliases ? gw.probedAliases() : null;
      const probed = pr ? pr.aliases : null;
      const codeSet = new Set<string>(pr ? Array.from(pr.codes) : []);
      if (probed instanceof PyDict) {
        for (const alias of probed.keys) {
          if (seenIds.has(alias)) continue;
          const target = pyStr(probed.get(alias));
          const kind = target.includes("/")
            ? "combo"
            : (codeSet.has(target) ? "model" : "course");
          const row = new PyDict();
          row.set("id", alias);
          row.set("object", "model");
          row.set("owned_by", "polymas");
          row.set("probed", true);
          row.set("kind", kind);
          row.set("display_name", target + "（自动探测）");
          data.push(row);
          seenIds.add(alias);
        }
      }
    } catch { /* pass */ }

    // ⚠️ Python 这里还会补一条 `auto`；**TS 侧不做 auto**（2026-12-06 用户拍板）⇒ 不加
    const out = new PyDict();
    out.set("object", "list");
    out.set("data", data);
    out.set("polymas_courses", courses);
    return jsonResponse(200, out);
  }
  if (path === "/polymas/models") {
    try {
      const course = queryOf(req.path, "course");
      const d = new PyDict();
      const raw = gw.upstreamModels(course);
      const ms: PyVal[] = [];
      for (const m of raw) {
        ms.push(m instanceof PyDict ? enrichModelDict(m) : (m as PyVal));
      }
      d.set("models", ms);
      return jsonResponse(200, d);
    } catch (e) {
      return jsonResponse(500, errObj(String((e as Error).message)));
    }
  }
  if (path === "/polymas/courses") {
    // ⭐ 诊断用：课程清单 + 每门课走哪条路（Python do_GET 的逐条移植）
    //   ⚠️ 诊断端点**不校验 auth**（Python 现状，见 tools/gen_http_cases.py 注释）
    //   ⛔ 2026-12-06 之前 TS 侧**没有这个端点** ⇒ 404（对外看起来有、实际没有）
    const out: PyVal[] = [];
    const cs = gw.courses ? gw.courses() : [];
    for (const c of cs) {
      // ⚠️ Python 直接 c.get(...) ⇒ 非 dict 会抛（连接被重置）；这里同样**不静默跳过**
      //    （静默跳过 = 课程凭空消失，比报错更难查）
      const d = c as PyDict;
      const cid = pyStr(d.get("courseId"));
      const row = new PyDict();
      row.set("courseId", d.get("courseId"));
      row.set("courseName", d.get("courseName"));
      row.set("courseType", d.get("courseType"));
      row.set("termName", d.get("termName"));
      row.set("classId", d.get("classId"));
      const ctype = pyStr(d.get("courseType"));
      if (ctype === "mapCourse") {
        try {
          const m = gw.mapInfo ? gw.mapInfo(cid) : null;
          // ⚠️ Python 在这里 m.get(k) ⇒ 非 dict 会抛 ⇒ 落进下面的 except（响亮失败）
          if (!(m instanceof PyDict)) throw new Error("map_info 没有返回 dict");
          row.set("kind", "mapCourse");
          const map = new PyDict();
          for (const k of MAP_INFO_KEYS) map.set(k, m.get(k));
          row.set("map", map);
        } catch (e) {
          row.set("kind", "mapCourse");
          row.set("error", String((e as Error).message !== undefined ? (e as Error).message : e));
        }
      } else if (ctype === "spocCourse") {
        row.set("kind", "spocCourse");
        row.set("linkUrl", d.get("linkUrl"));
        row.set("note", "翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用");
      } else {
        row.set("kind", "hikeAiCourse");
        try {
          row.set("agent", gw.agentOfCourse ? gw.agentOfCourse(cid) : null);
        } catch (e) {
          row.set("error", String((e as Error).message !== undefined ? (e as Error).message : e));
        }
      }
      out.push(row);
    }
    const o = new PyDict();
    o.set("courses", out);
    return jsonResponse(200, o);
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
