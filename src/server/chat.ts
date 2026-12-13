// chat.ts —— POST /v1/chat/completions 的**共用前置段** + **非流式**正文（4b-3）
//
// ⚠️ 逐字照搬 Python do_POST 的前置段与非流式分支（含**每一个**日志字段与早退形状）。
// ⚠️ 流式分支在 src/server/stream.ts（4b-4），它复用本文件的 prepareChat()。
//
// ⭐ 四个必须记住的语义（都是判据抓出来的）：
//   ① `body` 必须是 **PyDict**（pyLoads 解出来的）⇒ textOf / roleOf 靠 instanceof PyDict
//   ② Python 的 `str(m.get("role") or "")` 对**非 dict** 会 AttributeError
//      ⇒ roleOf 也必须抛（否则「messages 里有非 dict」这条会静默走通）
//   ③ `msg.get("tool_calls")` 是**真值**判定（空数组 ⇒ 不追加 dump）
//   ④ 失败分支里 Python 读了**两次**时钟（record 一次、ms 一次）⇒ 不能合并成一次
import { PyDict, PyNum, pySorted, type PyVal } from "../protocol/pyjson.ts";
import { pyDump, type DumpVal } from "../openai/pydump.ts";
import { pyLen, pySlice, pyStrip, pyStr, pyLstrip, pyTruthy } from "../prompt/pystr.ts";
import { collapseStrayClosers } from "../protocol/degeneration.ts";
import { textOf, pickQuest } from "../prompt/history.ts";
import { buildAgentQuestion, buildPlainQuestion } from "../prompt/build.ts";
import { stripOldProtocolMessages } from "../prompt/oldproto.ts";
import { familyOf, type ProtoFamily } from "../prompt/family.ts";
import { kimiNativeHistoryArm, brokenRetryArm, retryMaxFirstMs, protoRepairArm } from "../prompt/switches.ts";
import { retryTriggerOf, retryAllowed, retryOkFor, maxRetriesFor } from "../prompt/retry.ts";
import { declaredToolNames } from "../prompt/schema.ts";
import { parseAgentReplySafe, stripProviderDecoration, toolSpecs, type ToolSpecs } from "../protocol/index.ts";
import { sanitizeReasoning, toolCallsOf } from "../reasoning/gate.ts";
import { usageFor } from "../openai/tokens.ts";
import {
  jsonResponse, envInt, cleanTimeMode, agentLaneMode,
  type Response, type Gateway,
} from "./handler.ts";
import { idleResetMinutesOf, sessionKeyOf, decideIdleReset, idleStore } from "./idle.ts";

export const DEFAULT_MODEL = "deepseek-v4.1-flash";
export const COMPACT_MARK =
  "Update the existing checkpoint in the conversation above into one consolidated summary";
export const NO_USER_TEXT = "(无 user 文本)";

export interface ChatGateway extends Gateway {
  splitModel(model: string): [string, string];
  isAuto(model: string): boolean;
  courseModelCodes(course: string): string[];
  splitCourseOnly(model: string): string;
  courses(): PyVal[];
  resolveAuto(model: string, agentMode: boolean, promptChars: number, forceLane?: boolean): [string, string];
  resolve(course: string): PyVal;
  // ⚠️ 阶段 6：Python 的 ask 是**阻塞**的（urllib），Node 没有同步 HTTP
  //    ⇒ 允许返回 Promise（判据桩仍返回同步元组，await 对它无影响）。
  ask(course: string, question: string, model: string): [string, string] | Promise<[string, string]>;
  setCleanTime(ct: string): void;
  trace(kind: string, text: string, extra: PyDict | null): void;
}

export interface ChatDeps {
  env: Record<string, string | undefined>;
  now(): number;
  nowNs(): string;
  logRequest(fields: Record<string, unknown>): void;
  logIncoming(req: PyVal, agent: number): void;
  speedRecord(model: string, secs: number,
              opts: { ok: boolean; toolOk?: boolean; promptChars?: number }): void;
  extractClientFacts(sysText: string): PyVal;
  renderEnv(facts: PyVal, caps: PyVal): string;
  detectEnv(): PyVal;
}

/** Python time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()) */
export function nowStamp(now: () => number): string {
  const d = new Date(now() * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) +
    " " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
}

/**
 * Python `str(e)`。
 * ⚠️ JS 的 Error 没有 Python 异常语义：Python `str(RuntimeError(msg))` == msg，
 *    而 `String(new Error(msg))` == "Error: msg" ⇒ **必须只取 message**。
 *    （KeyError 之类 `str()` 是 repr 的异常在本网关里不出现；真出现了要另立判据。）
 */
export function errStr(e: unknown): string {
  if (e instanceof Error) return e.message;
  return pyStr(e as PyVal);
}

/** Python `str(m.get("role") or "")`；非 dict ⇒ AttributeError（照搬，不许静默） */
export function roleOf(m: PyVal): string {
  if (!(m instanceof PyDict)) {
    throw new Error("object has no attribute get");
  }
  const r = m.get("role");
  return pyTruthy(r) ? pyStr(r as PyVal) : "";
}

/** Python `{str(c.get("courseName")) for c in gw.courses()}`；非 dict ⇒ 抛 */
function courseNameOf(c: PyVal): string {
  if (!(c instanceof PyDict)) {
    throw new Error("object has no attribute get");
  }
  return pyStr(c.get("courseName"));
}

/** Python _agent_forward_system()（默认关） */
export function agentForwardSystem(env: Record<string, string | undefined>): boolean {
  const v = env["POLYMAS_FORWARD_SYSTEM"];
  const s = (v === undefined || v === null ? "" : String(v)).trim();
  return s !== "" && s !== "0";
}

/** Python _agent_inject_env()（默认关） */
export function agentInjectEnv(env: Record<string, string | undefined>): boolean {
  const v = env["POLYMAS_INJECT_ENV"];
  const s = (v === undefined || v === null ? "" : String(v)).trim();
  return s !== "" && s !== "0";
}

/** Python _compact_lite_mode()：_env_int(...) > 0 */
export function compactLiteMode(env: Record<string, string | undefined>): boolean {
  return envInt(env, "POLYMAS_COMPACT_LITE", 0) > 0;
}

/** Python _is_compaction_request(msgs)：最后一条**有正文**的 user 是不是压缩指令 */
export function isCompactionRequest(msgs: PyVal[]): boolean {
  try {
    for (let i = msgs.length - 1; i >= 0; i--) {
      const m = msgs[i];
      if (roleOf(m) !== "user") continue;
      const t = textOf(m) || "";
      if (!t) continue;
      return pyLstrip(t).startsWith(COMPACT_MARK);
    }
  } catch {
    return false;
  }
  return false;
}

/** Python _has_tool_history(msgs)：非 dict 跳过；tool_calls 走**真值** */
export function hasToolHistory(msgs: PyVal[]): boolean {
  for (const m of msgs || []) {
    if (!(m instanceof PyDict)) continue;
    if (roleOf(m) === "tool") return true;
    if (pyTruthy(m.get("tool_calls"))) return true;
  }
  return false;
}

export function errObj(message: string, type?: string): PyDict {
  const inner = new PyDict();
  inner.set("message", message);
  if (type !== undefined) inner.set("type", type);
  const d = new PyDict();
  d.set("error", inner);
  return d;
}

export function pyInt(n: number): PyNum {
  return new PyNum(String(n));
}

// ── 共用前置段（Python do_POST 3151-3389）──────────────────────────────────

/** 前置段算出来、两条分支（流式 / 非流式）都要用的东西 */
export interface ChatPrep {
  msgs: PyVal[];
  rawTools: PyVal;
  agentMode: boolean;
  cleanTime: string;
  compactLite: boolean;
  protoMode: boolean;
  allowed: string[];
  /** 工具名 → 参数类型（协议 v2 做参数类型转换用） */
  specs: ToolSpecs;
  question: string;
  model: string;
  course: string;
  upModel: string;
  /** 0=客户端指定 / 1=auto 选路 / 2=泳道接管 */
  autoFlag: number;
  /** `up_model or DEFAULT_MODEL` */
  up: string;
  /** ⭐ 入站被吞掉的旧协议外壳块数（纪律③：留痕） */
  oldProtoStripped: number;
  /** ⭐ 入站 assistant 历史里被吞掉的原生信封残片块数（纪律③：留痕） */
  nativeStripped: number;
  /** ⭐ 本轮提示词教的是哪家的原生信封（"" = 仍教 <tool>） */
  family: ProtoFamily;
  /** ⭐ 本轮历史走哪条臂：off / on / a（原生 XTML）/ b（legacy） */
  kimiHist: string;
  /** ⭐ 原生历史路径的 diag（退回原因 / 转换块数 / 拒派块数；纪律③留痕） */
  kimiHistDiag: Record<string, unknown>;
  /** ⭐ 协议自我修复走哪条臂：off / on / a（补收尾）/ b（不补） */
  protoRepair: string;
  /** ⭐ 空闲清历史（2026-12-07）：这一轮是否清了历史；gapSec = 距上次同指纹请求的秒数（首次 null） */
  idleReset: boolean;
  idleGapSec: number | null;
}

export type ChatPrepResult =
  | { early: Response; prep: null }
  | { early: null; prep: ChatPrep };

/**
 * ⭐ 前置段：解析 body / 判 agent / cleanTime / 压缩轻量 / 拼 question /
 *   选路（split_model → is_auto → agent 泳道 → resolve_auto → 课程兜底）/ resolve。
 *
 * ⚠️ **不读 t0**：两条分支各自读（Python 非流式在 resolve 之后读 _t0，
 *    流式读 t_s）⇒ 时钟消耗顺序必须由调用方决定。
 */
export function prepareChat(
  gw: ChatGateway,
  body: PyDict,
  deps: ChatDeps,
): ChatPrepResult {
  const msgsV = body.get("messages");
  const rawMsgs = (pyTruthy(msgsV) ? msgsV : []) as PyVal[];
  // ⭐ 2026-12-06 用户要求：下游 opencode 传进来的**旧协议外壳**直接吞掉（绝不误伤普通 JSON）。
  //    ⚠️ 不原地改 ⇒ 下面的入站留证（trace / logIncoming）仍能看原文；
  //    ⚠️ 吞掉必须留痕（纪律③）⇒ oldProtoStripped 记进请求日志（oldproto_stripped）。
  const cleaned = stripOldProtocolMessages(rawMsgs);
  const msgs = cleaned.msgs;
  const oldProtoStripped = cleaned.n;
  const nativeStripped = cleaned.native;
  const rawTools = body.get("tools");
  const agentMode = Array.isArray(rawTools) && rawTools.length > 0;

  // ⭐ 空闲清历史（2026-12-07 用户拍板）：按会话指纹（课程+模型+首条 user）各自计时；
  //    空闲 ≥ POLYMAS_IDLE_RESET_MINUTES ⇒ 这一轮不渲染历史 + 给上游打 cleanTime。
  //    ⚠️ 首次见到的指纹不清（网关重启不该打断进行中的会话）。
  let firstUser = "";
  for (const m of msgs) {
    if (roleOf(m) !== "user") continue;
    const t = textOf(m);
    if (t) { firstUser = t; break; }
  }
  let idleKey = "";
  try {
    const [c0, m0] = gw.splitModel(body.has("model") ? pyStr(body.get("model")) : "polymas");
    idleKey = sessionKeyOf(c0, m0, firstUser);
  } catch { idleKey = sessionKeyOf("", "", firstUser); }
  const idleDec = decideIdleReset(idleStore, idleKey, deps.now(), idleResetMinutesOf(deps.env));
  const idleReset = idleDec.reset;
  const idleGapSec = idleDec.gapSec;

  const ctMode = cleanTimeMode(deps.env);
  const cleanTime = (idleReset || ctMode === "always" || (ctMode === "agent" && agentMode))
    ? nowStamp(deps.now) : "";
  try { gw.setCleanTime(cleanTime); } catch { /* Python: except Exception: pass */ }
  try { deps.logIncoming(body, agentMode ? 1 : 0); } catch { /* pass */ }

  // ⭐ 入站留证（POLYMAS_TRACE_DIR 才写；默认无副作用）。
  //    ⚠️ 整块在 try 里：任何一条消息不是 dict ⇒ 整块跳过（Python 同）。
  try {
    const roles: string[] = [];
    const byRole = new PyDict();
    for (const m of rawMsgs) {
      const r = roleOf(m);
      roles.push(r);
      const prev = byRole.get(r);
      const n0 = prev instanceof PyNum ? Number(prev.raw) : 0;
      byRole.set(r, pyInt(n0 + pyLen(textOf(m))));
    }
    const sysText = rawMsgs
      .filter((m) => { const r = roleOf(m); return r === "system" || r === "developer"; })
      .map((m) => textOf(m)).join("\n");
    let lastUser = "";
    for (let i = rawMsgs.length - 1; i >= 0; i--) {
      if (roleOf(rawMsgs[i]) !== "user") continue;
      const t = textOf(rawMsgs[i]);
      if (t) { lastUser = t; break; }
    }
    const top = new PyDict();
    for (const k of ["model", "stream", "max_completion_tokens", "max_tokens"]) {
      if (body.has(k)) top.set(k, body.get(k));
    }
    const extra = new PyDict();
    extra.set("agent", agentMode);
    extra.set("top", top);
    extra.set("top_keys", pySorted(body.keys));
    extra.set("msgs_count", pyInt(rawMsgs.length));
    extra.set("roles", roles.slice(0, 40));
    extra.set("chars_by_role", byRole);
    extra.set("system_len", pyInt(pyLen(sysText)));
    extra.set("system", sysText);
    extra.set("last_user", lastUser);
    extra.set("tools_names", agentMode ? declaredToolNames(rawTools) : []);
    extra.set("messages", rawMsgs);
    extra.set("oldproto_stripped", pyInt(oldProtoStripped));
    extra.set("native_stripped", pyInt(nativeStripped));
    extra.set("tools", pyTruthy(rawTools) ? rawTools : []);
    gw.trace("incoming", lastUser || NO_USER_TEXT, extra);
  } catch { /* pass */ }

  let family: ProtoFamily = "";
  let kimiHist = "off";
  let protoRepair = "off";
  const kimiHistDiag: Record<string, unknown> = {};
  const compactLite = agentMode && compactLiteMode(deps.env) && isCompactionRequest(msgs);
  const protoMode = agentMode && !compactLite;
  const allowed = agentMode ? declaredToolNames(rawTools) : [];
  const specs = agentMode ? toolSpecs(rawTools) : new Map();

  const userTexts: string[] = [];
  for (const m of msgs) {
    if (roleOf(m) !== "user") continue;
    userTexts.push(textOf(m));
  }
  let question = userTexts.filter((t) => t).join("\n");

  if (protoMode) {
    const quest = pickQuest(msgs, question)[1];
    let envExtra = "";
    if (agentInjectEnv(deps.env)) {
      try {
        const sysText2 = msgs
          .filter((m) => { const r = roleOf(m); return r === "system" || r === "developer"; })
          .map((m) => textOf(m)).join("\n");
        const facts = deps.extractClientFacts(sysText2);
        envExtra = deps.renderEnv(facts, deps.detectEnv());
      } catch {
        envExtra = "";
      }
    }
    // ⭐ 协议家族按**客户端请求的模型码**取：拼提示词时上游型号还没解析完
    //    （resolveAuto 要用 question 的长度），生产泳道关、auto 已死 ⇒ 两者一致。
    // ⚠️ splitModel 只认**上游模型清单里**的型号码：认不出的型号实际会走默认模型
    //    ⇒ 此时 family 为空、**不能**按 kimi 转历史（否则会给非 kimi 的上游喂 kimi 信封）。
    let famModel = "";
    try {
      const [, m0] = gw.splitModel(body.has("model") ? pyStr(body.get("model")) : "polymas");
      famModel = m0;
    } catch { famModel = ""; }
    family = familyOf(famModel);
    // ⭐ 2026-12-07 用户要求：kimi 时把**历史**转成原生 XTML（env 开关，缺省 off；ab 逐请求交替）
    const arm = kimiNativeHistoryArm(deps.env);
    kimiHist = arm;
    // ⭐ 协议自我修复的臂也只在 agent 协议模式消耗（与 kimi 历史同一条纪律）
    protoRepair = protoRepairArm(deps.env);
    question = buildAgentQuestion(
      msgs, rawTools, quest, agentForwardSystem(deps.env), envExtra, family,
      {
        kimiNativeHistory: arm === "on" || arm === "a",
        allowed: allowed,
        specs: specs,
        diag: kimiHistDiag,
        noHistory: idleReset,
      });
    const ex = new PyDict();
    ex.set("agent", true);
    ex.set("tools", pyInt((rawTools as PyVal[]).length));
    ex.set("messages", pyInt(msgs.length));
    gw.trace("question", question, ex);
  } else if (compactLite) {
    const quest = pickQuest(msgs, question)[1];
    question = buildPlainQuestion(msgs, quest, agentForwardSystem(deps.env), idleReset);
    const ex = new PyDict();
    ex.set("agent", true);
    ex.set("compact_lite", true);
    ex.set("tools", pyInt(0));
    ex.set("messages", pyInt(msgs.length));
    gw.trace("question", question, ex);
  }

  const model = body.has("model") ? pyStr(body.get("model")) : "polymas";
  let course = "";
  let upModel = "";
  [course, upModel] = gw.splitModel(model);
  let isAuto = false;
  try { isAuto = gw.isAuto(model); } catch { isAuto = false; }

  let agentLane = false;
  const laneMode = agentLaneMode(deps.env);
  if (agentMode && laneMode !== "off") {
    let ccodes: string[] = [];
    if (hasToolHistory(msgs)) {
      try { ccodes = gw.courseModelCodes(course || ""); } catch { ccodes = []; }
    }
    if (ccodes.length > 0) {
      try {
        const [c, m] = gw.resolveAuto(model, true, pyLen(question), true);
        if (m) {
          let realCourse = "";
          try { realCourse = gw.splitCourseOnly(model); } catch { realCourse = ""; }
          if (!realCourse) {
            let known: Set<string> = new Set();
            try { known = new Set(gw.courses().map((x) => courseNameOf(x))); } catch { known = new Set(); }
            realCourse = (course && known.has(course)) ? course : "";
          }
          course = realCourse || c || course;
          upModel = m;
          agentLane = true;
        }
      } catch (e) {
        deps.logRequest({
          model, agent: 1, auto: 2, status: 200, ok: 1,
          error: "agent泳道选路失败，用原模型：" + pySlice(errStr(e), 0, 160),
        });
      }
    }
  }

  const autoFlag = agentLane ? 2 : (isAuto ? 1 : 0);
  if (isAuto && !agentLane) {
    try {
      [course, upModel] = gw.resolveAuto(model, agentMode, pyLen(question));
    } catch (e) {
      deps.logRequest({
        model, agent: agentMode ? 1 : 0, auto: 1, status: 502, ok: 0,
        error: pySlice(errStr(e), 0, 200),
      });
      return {
        early: jsonResponse(502, errObj("自动选路失败：" + errStr(e), "upstream_error")),
        prep: null,
      };
    }
  }
  if (!course) {
    const c = deps.env["POLYMAS_COURSE"];
    course = c === undefined || c === null ? "" : String(c);
  }

  try {
    gw.resolve(course || "");
  } catch (e) {
    deps.logRequest({
      model, course, agent: agentMode ? 1 : 0, status: 502, ok: 0,
      error: pySlice(errStr(e), 0, 200),
    });
    return { early: jsonResponse(502, errObj(errStr(e), "upstream_error")), prep: null };
  }

  return {
    early: null,
    prep: {
      msgs, rawTools, agentMode, cleanTime, compactLite, protoMode, allowed, specs,
      question, model, course, upModel, autoFlag, oldProtoStripped, nativeStripped, family,
      kimiHist, kimiHistDiag, protoRepair, idleReset, idleGapSec,
      up: upModel || DEFAULT_MODEL,
    },
  };
}

// ── 非流式正文（Python do_POST 3391-3503）─────────────────────────────────

/** 非流式正文（stream=false） */
export async function handleChatNonStream(
  gw: ChatGateway,
  body: PyDict,
  deps: ChatDeps,
): Promise<Response> {
  const r = prepareChat(gw, body, deps);
  if (r.early !== null) return r.early;
  const p = r.prep;

  const t0 = deps.now();
  let answer = "";
  let reasoning = "";
  // ⭐ 2026-12-07 用户拍板：答复不可用（解析层拒派 / 派出的调用缺必填参数）⇒ 把**同一个请求**重发一次。
  //    ⚠️ 限 1 次；⚠️ **一个字节都不许加**（不追加纠正提示，否则干扰上游上下文）。
  //    ⭐ 顺序：解析里已经先跑过「自我修复」，修得好就不会走到这里 ⇒ 修不好才重发。
  const q = p.question;
  let retryArm = "off";
  let retried = 0;
  let retryReason: string | null = null;
  let retryFirstMs: number | null = null;
  let retryOk: number | null = null;
  const diag: Record<string, unknown> = {};
  let kind = "text";
  let val: unknown = "";
  // ⭐⭐ 2026-12-13 生产事故：上游退化输出（成片 `</｜DSML｜>`）⇒ 塌陷 + 留痕（纪律③）
  let loopClosers = 0;

  const parseNow = (): void => {
    // ⭐⭐ 2026-12-13 生产事故：成片孤立 DSML 闭合标签 = 上游退化输出。
    //   旧行为：没有 invoke ⇒ 解析层不认 ⇒ 整坨当正文回给客户端 ⇒ 存进历史 ⇒ 自我强化。
    //   ⇒ 解析前先塌陷（塌陷个数进日志；正文里不留任何网关痕迹 —— 纪律⑦）。
    const cg = collapseStrayClosers(answer);
    if (cg.n > 0) { loopClosers += cg.n; answer = cg.out; }
    if (p.protoMode) {
      const [k, v] = parseAgentReplySafe(
        answer, p.allowed, diag, p.specs,
        p.protoRepair === "on" || p.protoRepair === "a");
      kind = k;
      val = v;
    } else {
      kind = "text";
      val = stripProviderDecoration(answer);
    }
  };
  // ⚠️ 位置不能挪：原来就是「解析完立刻 speedRecord」，时钟消耗顺序必须保持
  const recordNow = (): void => {
    deps.speedRecord(p.up, deps.now() - t0, {
      ok: kind === "calls" || String(val === null || val === undefined ? "" : val).trim() !== "",
      toolOk: kind === "calls",
      promptChars: pyLen(p.question),
    });
  };

  try {
    [answer, reasoning] = await gw.ask(p.course || "", q, p.up);
    parseNow();
    recordNow();
    if (p.protoMode) {
      // 最多 3 次尝试 = 1 + 最多 2 次重发（原生调用被写断时给到 2 次，见 maxRetriesFor）
      for (let attempt = 0; attempt < 3; attempt++) {
        const trig = retryTriggerOf(
          diag,
          kind === "calls" ? (val as [string, string][]) : [],
          p.specs,
          // ⭐ 上游这一轮正文为空且没派调用 = 空答复（2026-12-07 静默关流实证）
          kind === "text" && pyStrip(String(val === null || val === undefined ? "" : val)) === "",
        );
        if (trig === null) break;
        // ⭐ 2026-12-13：原生调用被上游写断是随机退化 ⇒ 多给一次；其余原因仍只 1 次
        if (attempt >= maxRetriesFor(trig.reason)) break;
        // ⚠️ 只在真要重发时才读时钟（不重发的路径时钟消耗与原来逐字一致）
        const firstMs = Math.trunc((deps.now() - t0) * 1000);
        retryArm = brokenRetryArm(deps.env);
        if (!retryAllowed(retryArm, firstMs, retryMaxFirstMs(deps.env))) break;
        retried = attempt + 1;
        retryReason = trig.reason;
        retryFirstMs = firstMs;
        try {
          const ex = new PyDict();
          ex.set("agent", true);
          ex.set("reason", trig.reason);
          gw.trace("retry", q, ex);
        } catch { /* 留痕失败不许影响主流程 */ }
        [answer, reasoning] = await gw.ask(p.course || "", q, p.up);
        // ⭐ 最后一轮的 diag 才是最终结果（前几轮的拒派形状不许留在日志里）
        for (const k of Object.keys(diag)) delete diag[k];
        parseNow();
        recordNow();
        retryOk = retryOkFor(
          kind,
          kind === "calls" ? (val as [string, string][]) : [],
          p.specs,
          kind === "text" && pyStrip(String(val === null || val === undefined ? "" : val)) !== "",
          diag["proto_broken"] ? true : false,
        );
      }
    }
  } catch (e) {
    // ⚠️ Python 这里读了**两次**时钟：record 一次、ms 一次
    deps.speedRecord(p.up, deps.now() - t0, { ok: false });
    deps.logRequest({
      model: p.model, course: p.course, upstream: p.up,
      agent: p.agentMode ? 1 : 0, stream: 0, auto: p.autoFlag,
      ms: Math.trunc((deps.now() - t0) * 1000), status: 502, ok: 0,
      error: pySlice(errStr(e), 0, 200),
    });
    return jsonResponse(502, errObj(errStr(e), "upstream_error"));
  }

  let msg = new PyDict();
  msg.set("role", "assistant");
  msg.set("content", stripProviderDecoration(answer));
  let finish = "stop";

  if (p.protoMode) {
    if (kind === "calls") {
      msg = new PyDict();
      msg.set("role", "assistant");
      // ⭐⭐ 2026-12-07 用户发现：原来这里无条件 content=null ⇒ 模型写的结论正文被整个吞掉
      //    ⇒ opencode 历史里没有结论 ⇒ 它永远停不下来。OpenAI 规范允许 content 与 tool_calls 并存。
      const keep = typeof diag["answer_text"] === "string" ? (diag["answer_text"] as string) : "";
      msg.set("content", keep === "" ? null : keep);
      msg.set("tool_calls", toolCallsOf(val as [string, string][], deps.nowNs()));
      finish = "tool_calls";
    } else {
      msg.set("content", stripProviderDecoration(val as string));
    }
  }

  // ⭐⭐ 2026-12-13 二次事故：思考通道同样会被上游灌成片闭合标签（客户端存历史 ⇒ 毒饵回流）
  //   ⇒ 与正文同一套塌陷；纪律⑦：不留任何标记，只把数字记进请求日志
  if (reasoning) {
    const rg = collapseStrayClosers(reasoning);
    if (rg.n > 0) { loopClosers += rg.n; reasoning = rg.out; }
    msg.set("reasoning_content", sanitizeReasoning(stripProviderDecoration(reasoning)));
  }
  if (reasoning) {
    const ex = new PyDict();
    ex.set("agent", p.agentMode);
    ex.set("model", p.up);
    gw.trace("reasoning", reasoning, ex);
  }

  const contentV = msg.get("content");
  let comp = String(contentV === null || contentV === undefined ? "" : contentV);
  const tcs = msg.get("tool_calls");
  // ⚠️ Python: `if msg.get("tool_calls")` ⇒ **真值**（空数组不追加）
  if (pyTruthy(tcs)) comp += pyDump(tcs as DumpVal);
  const usage = usageFor(p.question, comp);
  // ⛔ 2026-12-06 用户要求：空答复**不许**编一段网关说明塞进对话流（会污染 agent 上下文）
  //    ⇒ 非流式同样按失败收口：502 + 日志留痕，正文一个字节都不写。
  // ⭐⭐ 2026-12-07 用户要求：解析失误（模型本来要调工具、协议写坏）且自动修复 + 重发都没救回
  //    ⇒ 这条消息**不许往下游发**：发出去就是「只有文本、没有工具调用」，opencode 会卡住。
  //    （生产实证：40 条 proto_broken=1 且 tool_calls=0，其中 32 条是 200 + 残片正文。）
  // ⭐ 2026-12-07 15:13 生产事故后：proto_degraded（裸参数块重建不出来）**不 502**，正文照发。
  const brokenNoCalls = p.protoMode && !pyTruthy(tcs) && diag["proto_broken"] && !diag["proto_degraded"] ? true : false;
  const blank = !pyTruthy(tcs) && (pyStrip(comp) === "" || brokenNoCalls);
  // ⭐ 2026-12-07：空答复分两种，别一律说「上游未返回任何内容」——
  //    上游其实给了内容，只是工具调用没闭合被我们拒绝执行（kimi-k3.1-pro 00:16:39 就是这种）。
  const brokenShape = diag["proto_broken"] ? String(diag["proto_shape"] ?? "") : "";
  const blankLogErr = brokenShape
    ? "truncated_tool_call: 上游工具调用不完整，已拒绝执行（" + brokenShape + "）"
    : "empty_answer: 上游未返回任何内容";
  const blankMsg = brokenShape ? "上游工具调用不完整，已拒绝执行" : "上游未返回任何内容";

  const tcsArr = pyTruthy(tcs) ? (tcs as PyVal[]) : [];
  deps.logRequest({
    model: p.model, course: p.course, upstream: p.up,
    agent: p.agentMode ? 1 : 0, stream: 0, auto: p.autoFlag,
    ct: p.cleanTime ? 1 : 0,
    // ⭐ 空闲清历史留痕（纪律③）：没清就是 0，首次/关闭时 gap 为 null
    idle_reset: p.idleReset ? 1 : 0,
    idle_gap_s: p.idleGapSec,
    oldproto_stripped: p.oldProtoStripped,
    native_stripped: p.nativeStripped,
    // ⭐ 2026-12-13：上游退化输出被塌陷掉的标签个数（纪律③；没发生就是 null）
    native_loop_closers: loopClosers > 0 ? loopClosers : null,
    proto_family: p.family || null,
    kimi_hist: p.kimiHist,
    kimi_hist_fallback: p.kimiHistDiag["kimi_hist_fallback"] ?? null,
    kimi_hist_converted: p.kimiHistDiag["kimi_hist_converted"] ?? 0,
    kimi_hist_broken: p.kimiHistDiag["kimi_hist_broken"] ?? 0,
    ms: Math.trunc((deps.now() - t0) * 1000),
    status: blank ? 502 : 200, ok: blank ? 0 : 1,
    error: blank ? blankLogErr : null,
    prompt_chars: pyLen(p.question), answer_chars: pyLen(comp),
    reasoning_chars: pyLen(reasoning || ""),
    tokens_in: usage.get("prompt_tokens"),
    tokens_out: usage.get("completion_tokens"),
    finish,
    kind: p.compactLite ? "summary" : null,
    tool_calls: tcsArr.length,
    proto_broken: diag["proto_broken"] ? 1 : 0,
    truncated: diag["truncated"] ? 1 : 0,
    stripped: diag["stripped"] ? 1 : 0,
    // ⭐ 裸参数块重建 / 降级留痕（纪律③）
    proto_recovered: diag["proto_recovered"] ?? null,
    proto_rescue: diag["proto_rescue"] ?? null,
    proto_degraded: diag["proto_degraded"] ? 1 : 0,
    bare_keys: diag["bare_keys"] ?? null,
    proto_shape: diag["proto_shape"] ?? null,
    native_family: diag["native_family"] ?? null,
    native_outer_closed: diag["native_outer_closed"] ?? null,
    native_tail_truncated: diag["native_tail_truncated"] ?? null,
    native_tag_onesided: diag["native_tag_onesided"] ?? null,
    native_name_inferred: diag["native_name_inferred"] ?? null,
    native_name_ambiguous: diag["native_name_ambiguous"] ?? null,
    tool_names: diag["tool_names"] ?? null,
    json_keys: diag["json_keys"] ?? null,
    loose_json: diag["loose_json"] ? 1 : 0,
    // ⭐ 协议自我修复留痕（纪律③）：没修就是 null
    proto_repair: p.protoRepair,
    proto_normalized: diag["proto_normalized"] ?? null,
    proto_repaired: diag["proto_repaired"] ?? null,
    // ⭐ 重试留痕（纪律③）：没重试就是 0 / null，不许靠猜
    retry: retried,
    retry_arm: retryArm,
    retry_reason: retryReason,
    retry_first_ms: retryFirstMs,
    retry_ok: retryOk,
  });

  if (blank) return jsonResponse(502, errObj(blankMsg, "upstream_error"));

  const choice = new PyDict();
  choice.set("index", 0);
  choice.set("message", msg);
  choice.set("finish_reason", finish);
  const out = new PyDict();
  out.set("id", "chatcmpl-polymas");
  out.set("object", "chat.completion");
  out.set("created", Math.trunc(deps.now()));
  out.set("model", p.model);
  out.set("choices", [choice]);
  out.set("usage", usage);
  return jsonResponse(200, out);
}
