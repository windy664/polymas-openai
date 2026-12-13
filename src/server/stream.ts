// stream.ts —— POST /v1/chat/completions 的**流式**正文流程（4b-4）
//
// ⚠️ 逐字照搬 Python do_POST 的流式分支（3505-3762），含**每一次** wfile.write / flush
//   与**每一次**时钟读取（帧的 created 也读时钟 ⇒ 顺序必须与 Python 完全一致）。
//
// ⭐ 五个必须记住的语义：
//   ① **时钟消耗顺序**：每个帧函数（chunk / finish / usage / tool_call）各读一次 now()，
//      与 t_s / _t0s / t_first_r / t_last_r / t_ans / LOG.ms 交织 ⇒ 判据冻结时钟后
//      两边必须消耗完全相同的序列。**不要用 frames.ts 的 defaultClock**。
//   ② **异常类型名**：`up_err = f"{type(e).__name__}: {e}"[:200]` 要 Python 异常类名
//      ⇒ 用 PyNamedError.pyName（判据桩抛 RuntimeError / BrokenPipeError）。
//   ③ **客户端断开**（BrokenPipe / ConnectionReset）⇒ 记 499 + ok=0，**不写错误帧**。
//   ④ `think_ms` / `gap_ms` / `first_r_ms` 用 Python 真值判定（0.0 也算 falsy）。
//   ⑤ 非协议路径的 `HOLD = 64` 与 `pending[:-HOLD]` / `pending[-HOLD:]` 全是**码点**。
import { PyDict, type PyVal } from "../protocol/pyjson.ts";
import { pyDump, encodeUtf8Strict, type DumpVal } from "../openai/pydump.ts";
import { pyLen, pySlice, pyStrip, pyTruthy } from "../prompt/pystr.ts";
import { parseAgentReplySafe, stripProviderDecoration } from "../protocol/index.ts";
import { collapseStrayClosers, NativeLoopGuard } from "../protocol/degeneration.ts";
import { ReasoningGate } from "../reasoning/gate.ts";
import { estimateTokens, usageFor } from "../openai/tokens.ts";
import {
  openaiChunk, openaiFinish, openaiUsageChunk, openaiToolCallChunk, openaiErrorFrame,
} from "../openai/frames.ts";
import { envInt, streamEmptyGuardOn, fmtStreamEvents, type Response } from "./handler.ts";
import { brokenRetryArm, retryMaxFirstMs } from "../prompt/switches.ts";
import { retryTriggerOf, retryAllowed, retryOkFor, maxRetriesFor } from "../prompt/retry.ts";
import {
  prepareChat, errStr, pyInt,
  type ChatGateway, type ChatDeps,
} from "./chat.ts";

/** 上游流式事件：(kind, text)；kind 为 "reasoning" / "answer" / "__events__" */
export type StreamEvent = [string, unknown];

export interface StreamGateway extends ChatGateway {
  askStream(course: string, question: string, model: string): AsyncIterable<StreamEvent>;
}

/** 往客户端写字节的出口（判据注入假实现 ⇒ 零网络、不占端口） */
export interface StreamSink {
  sendHead(status: number, headers: [string, string][]): void;
  write(chunk: Uint8Array): void;
  flush(): void;
  closeConnection(): void;
}

export interface StreamDeps extends ChatDeps {
  /** Python _env_int("POLYMAS_HEARTBEAT", 0) */
  heartbeatInterval(): number;
  /** Python Handler._send_keepalive()：写一个 SSE 注释帧（异常吞掉） */
  sendKeepalive(): void;
  /** Python _with_heartbeat(gen, on_hb, interval)；真实实现是异步的 */
  withHeartbeat<T>(gen: AsyncIterable<T>, onHb: () => void, interval: number): AsyncIterable<T>;
}

/** 带 Python 异常类名的错误（判据桩与真实实现都用它） */
export class PyNamedError extends Error {
  readonly pyName: string;
  constructor(pyName: string, message: string) {
    super(message);
    this.pyName = pyName;
  }
}

/** 客户端中途断开（Python 的 BrokenPipeError / ConnectionResetError） */
export class ClientGoneError extends PyNamedError {}

export function isClientGone(e: unknown): boolean {
  return e instanceof ClientGoneError &&
    (e.pyName === "BrokenPipeError" || e.pyName === "ConnectionResetError");
}

/** Python `type(e).__name__` */
export function pyErrName(e: unknown): string {
  if (e instanceof PyNamedError) return e.pyName;
  if (e instanceof Error) return e.constructor.name;
  return "Exception";
}

/**
 * 空答复判定 ⇒ 日志用的 error 串（空串 = 没触发）。
 *
 * ⛔ 2026-12-06 用户要求：**不许**再往客户端正文写说明（会被 agent 存进历史 ⇒ 污染上下文）。
 *    ⇒ 这里只判定 + 返回日志串；失败由收尾走 openaiErrorFrame。
 */
export function detectEmptyStream(
  emitted: string[],
  events: [string, unknown][] | null,
  deps: StreamDeps,
): string {
  if (!streamEmptyGuardOn(deps.env)) return "";
  if (pyStrip(emitted.join("")) !== "") return "";
  const evTxt = fmtStreamEvents(events);
  return "empty_answer: 上游未返回任何内容"
    + (evTxt ? "（上游事件：" + evTxt + "）" : "");
}

/**
 * 流式正文（stream=true）。
 *
 * @returns 非 null ⇒ **早退**（前置段的 502 等），响应由调用方按普通 JSON 写出；
 *          null ⇒ 已全部写进 sink（含 `data: [DONE]` 与 closeConnection）。
 */
export async function handleChatStream(
  gw: StreamGateway,
  body: PyDict,
  deps: StreamDeps,
  sink: StreamSink,
): Promise<Response | null> {
  const r = prepareChat(gw, body, deps);
  if (r.early !== null) return r.early;
  const p = r.prep;

  sink.sendHead(200, [
    ["Content-Type", "text/event-stream; charset=utf-8"],
    ["Cache-Control", "no-cache"],
    // ⚠️ 必须 close：HTTP/1.1 keep-alive 下不关，客户端会一直等连接结束
    ["Connection", "close"],
  ]);

  // ⭐ 记录**真正发给客户端**的正文 ⇒ 收尾时报准确的 completion token
  const emitted: string[] = [];
  const rawReasoning: string[] = [];
  let sKind = p.compactLite ? "summary" : "";
  let sAnsChars = 0;
  let sToolCalls = 0;
  const sDiag: Record<string, unknown> = {};
  const tS = deps.now();
  let tFirstR: number | null = null;
  let tLastR: number | null = null;
  let tAns: number | null = null;
  let upErr = "";
  let clientGone = "";
  let finishReason = "stop";
  // ⛔ 2026-12-07 真事故：这个变量**曾经没声明**（43a6875 引入）⇒ 下面记日志那行读它就抛
  //    ReferenceError ⇒ 被 `catch { /* pass */ }` 吞掉 ⇒ 每个流式请求都「不记日志 + 不关连接」
  //    ⇒ opencode 一直挂着（00:24:49 上生产后所有 stream=1 请求全中）。
  let tailErr = "";
  // ⭐ 2026-12-07 用户拍板：答复不可用（解析层拒派 / 派出的调用缺必填参数）⇒ 把**同一个请求**重发一次。
  //    ⚠️ 限 1 次；⚠️ **一个字节都不许加**（不追加纠正提示，否则干扰上游上下文）。
  //    ⭐ 顺序：解析里已经先跑过「自我修复」，修得好就不会走到这里 ⇒ 修不好才重发。
  let retryArm = "off";
  let retried = 0;
  let retryReason: string | null = null;
  let retryFirstMs: number | null = null;
  let retryOk: number | null = null;
  // ⭐⭐ 2026-12-13 生产事故：上游退化输出（成片 `</｜DSML｜>`）
  //   ⇒ 塌陷（不进正文）+ 熔断（真·无限流不许把请求挂死）+ 留痕（纪律③）
  const loopGuard = new NativeLoopGuard();
  let loopClosers = 0;
  let loopCut = 0;
  // ⭐⭐ 2026-12-13 二次事故（用户报「还在无限吐 DSML」）：**思考通道**同样会成片吐闭合标签。
  //   旧行为：思考只做 stripProviderDecoration 就原样推给客户端 ⇒
  //     ① 客户端把思考存进历史 ⇒ 下一轮当历史喂回上游（毒饵回流）；
  //     ② 熔断也没扫思考 ⇒ 真正的无限流照样把请求挂到 400 秒以上。
  //   ⇒ 思考与正文用**同一套规则**：同一个成片阈值、同一个熔断阈值，不另设。
  let rPending = "";
  // 比一个标签的最大长度（9 码点）大 ⇒ 跨 chunk 的连片也能在缓冲里凑齐
  const REASON_HOLD = 64;
  /** 吃一个思考 chunk，返回可立刻下发的安全前缀（已塌陷；可能为空串） */
  const drainReasoning = (chunk: string): string => {
    rPending += chunk;
    loopGuard.scan(chunk); // 只负责计数与 tripped；break 由调用方判 loopGuard.tripped
    const rg = collapseStrayClosers(rPending);
    if (rg.n > 0) { loopClosers += rg.n; rPending = rg.out; }
    const n = pyLen(rPending);
    if (n <= REASON_HOLD) return "";
    const head = pySlice(rPending, 0, n - REASON_HOLD);
    rPending = pySlice(rPending, n - REASON_HOLD);
    return head;
  };
  /** 收尾：把思考缓冲里剩下的吐干净（此时已塌陷过） */
  const takeReasoningTail = (): string => {
    const t = rPending;
    rPending = "";
    return t;
  };

  /** 单轮取答复：思考实时推给客户端，正文缓冲（agent 协议必须等末尾才完整） */
  const runOnce = async (
    question: string,
  ): Promise<{ full: string; events: [string, unknown][] | null }> => {
    const buf: string[] = [];
    const gate = new ReasoningGate();
    let gen = gw.askStream(p.course || "", question, p.up);
    const hb = deps.heartbeatInterval();
    if (hb > 0) gen = deps.withHeartbeat(gen, deps.sendKeepalive, hb);
    let upEvents: [string, unknown][] | null = null;
    for await (const [kind, text] of gen) {
      if (kind === "__events__") {
        upEvents = text as [string, unknown][];
        continue;
      }
      // ⚠️ Python 的 if not text 是**真值**判定（空数组也 falsy）⇒ 不能用 JS 的 !
      if (!pyTruthy(text as PyVal)) continue;
      if (kind === "reasoning") {
        rawReasoning.push(text as string);
        // ⭐ 思考也要塌陷 + 熔断（否则毒标签从思考通道直接进客户端历史）
        const safe = drainReasoning(text as string);
        if (loopGuard.tripped) { loopCut = 1; break; }
        // ⚠️ 平台装饰（思考开头就挂着「（AI生成）」）先去掉
        const keep = safe ? gate.feed(stripProviderDecoration(safe)) : "";
        if (keep) {
          sink.write(openaiChunk(keep, true, deps.now));
          sink.flush();
          const now = deps.now();
          tFirstR = tFirstR !== null ? tFirstR : now;
          tLastR = now;
        }
      } else {
        buf.push(text as string);
        // ⭐ 熔断：连片到阈值就停止读上游（否则"无限的"闭合标签会把请求永远挂住）
        if (loopGuard.scan(text as string)) { loopCut = 1; break; }
      }
    }
    const rTail = takeReasoningTail();
    if (rTail) {
      const k = gate.feed(stripProviderDecoration(rTail));
      if (k) {
        sink.write(openaiChunk(k, true, deps.now));
        sink.flush();
        const now = deps.now();
        tFirstR = tFirstR !== null ? tFirstR : now;
        tLastR = now;
      }
    }
    const tail = gate.flush();
    if (tail) {
      sink.write(openaiChunk(tail, true, deps.now));
      sink.flush();
    }
    // ⭐ 出口侧塌陷：成片孤立闭合标签绝不进解析 / 正文（否则客户端存历史 ⇒ 自我强化）
    const cg = collapseStrayClosers(buf.join(""));
    loopClosers += cg.n;
    return { full: cg.out, events: upEvents };
  };

  try {
    if (p.protoMode) {
      // ⭐⭐ agent 流式：上游内容**必须缓冲**（JSON 只有末尾才完整）
      //    ⇒ 但思考过程照样实时推（对客户端有用）
      const t0s = deps.now();
      const q = p.question;
      let akind = "text";
      let aval: unknown = "";
      let upEvents: [string, unknown][] | null = null;
      // 最多 3 次尝试 = 1 + 最多 2 次重发（原生调用被写断时给到 2 次，见 maxRetriesFor）
      for (let attempt = 0; attempt < 3; attempt++) {
        const once = await runOnce(q);
        upEvents = once.events;
        const d2: Record<string, unknown> = {};
        const [k2, v2] = parseAgentReplySafe(
          once.full, p.allowed, d2, p.specs,
          p.protoRepair === "on" || p.protoRepair === "a");
        akind = k2;
        aval = v2;
        // ⭐ 只留**最后一轮**的 diag（第一轮的拒派形状不许进日志）
        for (const k of Object.keys(sDiag)) delete sDiag[k];
        for (const k of Object.keys(d2)) sDiag[k] = d2[k];
        const trig = retryTriggerOf(
          d2,
          akind === "calls" ? (aval as [string, string][]) : [],
          p.specs,
          // ⭐ 上游这一轮没给任何内容（静默关流）⇒ 纳入原样重发（2026-12-07 实证）
          akind === "text" && pyStrip(String(aval === null || aval === undefined ? "" : aval)) === "",
        );
        if (trig === null) break;
        // ⭐ 原生调用被写断值得多给一次（随机退化）；其余原因仍只 1 次
        if (attempt >= maxRetriesFor(trig.reason)) break;
        // ⚠️ 只在真要重发时才读时钟（不重发的路径时钟消耗与原来一致）
        const firstMs = Math.trunc((deps.now() - t0s) * 1000);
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
      }
      if (retried > 0) {
        retryOk = retryOkFor(
          akind,
          akind === "calls" ? (aval as [string, string][]) : [],
          p.specs,
          akind === "text" && pyStrip(String(aval === null || aval === undefined ? "" : aval)) !== "",
          sDiag["proto_broken"] ? true : false,
        );
      }
      tAns = deps.now();
      sKind = akind;
      // ⚠️ Python `len(aval or "")`：calls 时数**元素个数**，text 时数码点
      sAnsChars = Array.isArray(aval)
        ? aval.length
        : pyLen(String(aval === null || aval === undefined ? "" : aval));
      sToolCalls = akind === "calls" ? (aval as unknown[]).length : 0;
      deps.speedRecord(p.up, deps.now() - t0s, {
        ok: akind === "calls" || pyStrip(String(aval === null || aval === undefined ? "" : aval)) !== "",
        toolOk: akind === "calls",
        promptChars: pyLen(p.question),
      });
      if (akind === "calls") {
        // ⭐⭐ 2026-12-07 用户发现：块外正文（模型的结论/分析）原来被整个吞掉 ⇒ 永远停不下来。
        //    ⇒ 与 tool_calls 并存，一起交给客户端（OpenAI 规范允许）。
        const keep = typeof sDiag["answer_text"] === "string" ? (sDiag["answer_text"] as string) : "";
        if (pyTruthy(keep)) {
          emitted.push(keep);
          sink.write(openaiChunk(keep, false, deps.now));
          sink.flush();
        }
        const stamp = deps.nowNs();
        emitted.push(pyDump(aval as DumpVal));
        const calls = aval as [string, string][];
        for (let i = 0; i < calls.length; i++) {
          const [name, args] = calls[i];
          sink.write(openaiToolCallChunk(i, "call_" + i + "_" + stamp, name, "", deps.now));
          sink.write(openaiToolCallChunk(i, "", "", args, deps.now));
        }
        finishReason = "tool_calls";
      } else if (sDiag["proto_broken"] && !sDiag["proto_degraded"]) {
        // ⭐⭐ 2026-12-07 用户要求：解析失误（模型本来要调工具、协议写坏）且自动修复 + 重发都没救回
        //    ⇒ 这条消息**不许往下游发**：否则客户端只拿到残片文本、一个工具调用都没有。
        upErr = "truncated_tool_call: 上游工具调用不完整，已拒绝执行（"
          + String(sDiag["proto_shape"] ?? "unknown") + "）";
      } else {
        // ⚠️⚠️ 必须写解析后的文本（aval），**不能**写原始 full！
        if (pyTruthy(aval as PyVal)) {
          const txt = stripProviderDecoration(aval as string);
          emitted.push(txt);
          sink.write(openaiChunk(txt, false, deps.now));
        }
      }
      const emptyErr = detectEmptyStream(emitted, upEvents, deps);
      if (emptyErr && !upErr) upErr = emptyErr;
    } else {
      // ★ 真流式：上游吐一段就转一段
      // ⚠️ 尾巴留 64 码点再发（平台装饰可能被切成两块）
      const HOLD = 64;
      let pending = "";
      let gen = gw.askStream(p.course || "", p.question, p.up);
      const hb = deps.heartbeatInterval();
      if (hb > 0) gen = deps.withHeartbeat(gen, deps.sendKeepalive, hb);
      let upEvents: [string, unknown][] | null = null;
      for await (const [kind, text] of gen) {
        if (kind === "__events__") {
          upEvents = text as [string, unknown][];
          continue;
        }
        // ⚠️ Python `if not text` 是**真值**判定（空数组也 falsy）⇒ 不能用 JS 的 !
        if (!pyTruthy(text as PyVal)) continue;
        if (kind === "reasoning") {
          rawReasoning.push(text as string);
          // ⭐ 与协议路径同一套：思考也塌陷 + 熔断（这条路径是「上游吐一段就转一段」）
          const safe = drainReasoning(text as string);
          if (loopGuard.tripped) { loopCut = 1; break; }
          const out = safe ? stripProviderDecoration(safe) : "";
          if (out) {
            sink.write(openaiChunk(out, true, deps.now));
            sink.flush();
            const now = deps.now();
            tFirstR = tFirstR !== null ? tFirstR : now;
            tLastR = now;
          }
          continue;
        }
        pending += text as string;
        if (loopGuard.scan(text as string)) { loopCut = 1; break; }
        // ⭐ 就地塌陷：HOLD=64 码点 > 一个标签 9 码点 ⇒ 跨 chunk 的连片也能在 pending 里凑齐
        const cg = collapseStrayClosers(pending);
        if (cg.n > 0) { loopClosers += cg.n; pending = cg.out; }
        const n = pyLen(pending);
        if (n > HOLD) {
          const head = pySlice(pending, 0, n - HOLD);
          pending = pySlice(pending, n - HOLD);
          const h2 = stripProviderDecoration(head);
          if (h2) {
            emitted.push(h2);
            sink.write(openaiChunk(h2, false, deps.now));
            sink.flush();
          }
        }
      }
      const rTail2 = takeReasoningTail();
      if (rTail2) {
        const out = stripProviderDecoration(rTail2);
        if (out) {
          sink.write(openaiChunk(out, true, deps.now));
          sink.flush();
          const now = deps.now();
          tFirstR = tFirstR !== null ? tFirstR : now;
          tLastR = now;
        }
      }
      const tail2 = stripProviderDecoration(pending);
      if (tail2) {
        emitted.push(tail2);
        sink.write(openaiChunk(tail2, false, deps.now));
        sink.flush();
      }
      tAns = deps.now();
      // ⭐ 非协议路径（含压缩轻量）也要记 answer_chars（否则看着像「上游一个字节都没给」）
      sAnsChars = pyLen(emitted.join(""));
      deps.speedRecord(p.up, tAns - tS, {
        ok: pyStrip(emitted.join("")) !== "",
        toolOk: false,
        promptChars: pyLen(p.question),
      });
      // ⚠️ 必须放在 SPEED 记录**之后**（判空不能影响 ok 的判定）
      const emptyErr = detectEmptyStream(emitted, upEvents, deps);
      if (emptyErr) upErr = emptyErr;
    }
  } catch (e) {
    if (isClientGone(e)) {
      // ⭐⭐⭐ 客户端提前断开 ⇒ 不许再记成 200/ok=1
      clientGone = "client_gone: " + pyErrName(e) + ": " + pySlice(errStr(e), 0, 80);
    } else {
      // 上游挂了：只记日志；收尾走**失败帧**（⛔ 不许把网关账目写进 content）
      upErr = pySlice(pyErrName(e) + ": " + errStr(e), 0, 200);
    }
  }

  try {
    if (rawReasoning.length) {
      const ex = new PyDict();
      ex.set("agent", p.agentMode);
      ex.set("model", p.up);
      gw.trace("reasoning", rawReasoning.join(""), ex);
    }
    if (upErr) {
      // ⛔ 失败 ⇒ 不写 finish / usage / [DONE]：客户端按失败处理，
      //    不会把网关账目当成 assistant 正文存进对话历史（2026-12-06 用户要求）
      // ⭐ 空答复分两种：真没内容 / 工具调用没闭合被我们拒绝执行（2026-12-07 kimi 实证）
      const code = upErr.startsWith("empty_answer")
        ? (sDiag["proto_broken"] ? "truncated_tool_call" : "empty_answer")
        : (upErr.startsWith("truncated_tool_call") ? "truncated_tool_call" : "upstream_error");
      const msg = code === "empty_answer" ? "upstream returned no content"
        : (code === "truncated_tool_call" ? "upstream tool call was truncated; not executed" : "upstream error");
      sink.write(openaiErrorFrame(code, msg));
      sink.flush();
    } else {
      // ⛔ 2026-12-07 真事故：这里原来传的是 deps.now()（一个数字）当 Clock 用
      //    ⇒ openaiFinish 内部 now() 抛 TypeError ⇒ 被下面的 catch 静默吞掉
      //    ⇒ 每个流式答复都没有 finish / usage / [DONE]，日志却记 200/ok=1。
      sink.write(openaiFinish(finishReason, deps.now));
      // ⭐⭐ usage 帧（finish 之后、[DONE] 之前 ⇒ 照 OpenAI 规范）
      try {
        sink.write(openaiUsageChunk(usageFor(p.question, emitted.join("")), deps.now));
        sink.flush();
      } catch { /* pass */ }
      sink.write(encodeUtf8Strict("data: [DONE]\n\n"));
      sink.flush();
    }
  } catch (e) {
    // ⛔ 纪律③：收尾帧写失败**不许静默**（就是它把上面那个 TypeError 藏了这么久）
    tailErr = "tail_write_failed: " + pyErrName(e) + ": " + pySlice(errStr(e), 0, 160);
  }

  try {
    const vis = emitted.join("");
    deps.logRequest({
      model: p.model, course: p.course, upstream: p.up,
      agent: p.agentMode ? 1 : 0, stream: 1, auto: p.autoFlag,
      ct: p.cleanTime ? 1 : 0,
      idle_reset: p.idleReset ? 1 : 0,
      idle_gap_s: p.idleGapSec,
      oldproto_stripped: p.oldProtoStripped,
      native_stripped: p.nativeStripped,
      // ⭐ 2026-12-13：上游退化输出被塌陷 / 熔断的留痕（纪律③；没发生就是 null）
      native_loop_closers: loopClosers > 0 ? loopClosers : null,
      native_loop_cut: loopCut ? 1 : null,
      proto_family: p.family || null,
      kimi_hist: p.kimiHist,
      kimi_hist_fallback: p.kimiHistDiag["kimi_hist_fallback"] ?? null,
      kimi_hist_converted: p.kimiHistDiag["kimi_hist_converted"] ?? 0,
      kimi_hist_broken: p.kimiHistDiag["kimi_hist_broken"] ?? 0,
      ms: Math.trunc((deps.now() - tS) * 1000),
      // ⭐⭐⭐ 上游异常 ⇒ 502；客户端断开 ⇒ 499（别再记成成功）
      // ⭐ 收尾帧写失败（客户端拿不到 finish/[DONE]）同样算失败，不许记成 200
      status: upErr ? 502 : (clientGone ? 499 : (tailErr ? 502 : 200)),
      ok: (upErr || clientGone || tailErr) ? 0 : 1,
      error: (upErr || clientGone || tailErr || null),
      prompt_chars: pyLen(p.question), answer_chars: sAnsChars,
      reasoning_chars: pyLen(rawReasoning.join("")),
      tokens_in: estimateTokens(p.question),
      tokens_out: estimateTokens(vis),
      finish: finishReason, kind: sKind,
      tool_calls: sToolCalls,
      proto_broken: sDiag["proto_broken"] ? 1 : 0,
      truncated: sDiag["truncated"] ? 1 : 0,
      stripped: sDiag["stripped"] ? 1 : 0,
      // ⭐ 裸参数块重建 / 降级留痕（纪律③）：degraded 照样下发了正文，日志里必须看得见
      proto_recovered: sDiag["proto_recovered"] ?? null,
      proto_rescue: sDiag["proto_rescue"] ?? null,
      proto_degraded: sDiag["proto_degraded"] ? 1 : 0,
      bare_keys: sDiag["bare_keys"] ?? null,
      proto_shape: sDiag["proto_shape"] ?? null,
      native_family: sDiag["native_family"] ?? null,
      // ⭐ 2026-12-08：上游不写 </invoke>、只靠外层 </calls> 收口 ⇒ 留痕（否则「救回来了」看不见）
      native_outer_closed: sDiag["native_outer_closed"] ?? null,
      // ⭐ 纪律③：有调用可派发、但尾部还有块没闭合（被剥掉）⇒ 必须留痕
      native_tail_truncated: sDiag["native_tail_truncated"] ?? null,
      // ⭐ 2026-12-08：分隔符漏写一侧竖线（`</DSML｜ calls>` / `<｜DSML>`）⇒ 留痕
      native_tag_onesided: sDiag["native_tag_onesided"] ?? null,
      // ⭐ 「丢了 <invoke> 行」按 schema 反推出工具名 ⇒ 必须看得见（猜对了也是猜）
      native_name_inferred: sDiag["native_name_inferred"] ?? null,
      native_name_ambiguous: sDiag["native_name_ambiguous"] ?? null,
      tool_names: sDiag["tool_names"] ?? null,
      json_keys: sDiag["json_keys"] ?? null,
      loose_json: sDiag["loose_json"] ? 1 : 0,
      // ⭐ 协议自我修复留痕（纪律③）：没修就是 null
      proto_repair: p.protoRepair,
      proto_normalized: sDiag["proto_normalized"] ?? null,
      proto_repaired: sDiag["proto_repaired"] ?? null,
      // ⭐ 重试留痕（纪律③）：没重试就是 0 / null，不许靠猜
      retry: retried,
      retry_arm: retryArm,
      retry_reason: retryReason,
      retry_first_ms: retryFirstMs,
      retry_ok: retryOk,
      // ⭐ 阶段计时（Python 用真值判定：0.0 也算 falsy）
      think_ms: (tFirstR && tLastR) ? Math.trunc((tLastR - tFirstR) * 1000) : null,
      gap_ms: (tAns && tLastR) ? Math.trunc((tAns - tLastR) * 1000) : null,
      first_r_ms: tFirstR ? Math.trunc((tFirstR - tS) * 1000) : null,
    });
  } catch (e) {
    // ⛔ 纪律③：这里原来是 `catch { /* pass */ }` —— 正是它把上面那个 ReferenceError 藏了 20 分钟。
    //    记日志失败**必须喊**，否则又是「看起来有、实际没有」。
    try {
      process.stderr.write(
        "[polymas-ts] ❌ 请求日志写入失败（该请求未留痕）："
        + pyErrName(e) + ": " + pySlice(errStr(e), 0, 200) + "\n",
      );
    } catch { /* 连喊都失败就算了，但不能影响关连接 */ }
  }
  sink.closeConnection();
  return null;
}

// 让未使用的导入不触发 lint（pyInt / PyVal 在类型位置用得到）
export const _streamUnused = pyInt;
