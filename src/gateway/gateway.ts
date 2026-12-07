// gateway.ts —— 真 Gateway 装配（阶段 6 · 最小可起网关）
//
// ⭐ 把已搬的纯函数层（select / runtime / badanswer / upstream body+sse）接成
//    ChatGateway + StreamGateway 两个接口的实现，供 handler.ts / chat.ts / stream.ts 消费。
//
// ⚠️⚠️ **与 Python 的结构性差异（必须知道）**：
//    prepareChat 是**同步**的（它同步调 gw.courses() / gw.resolve() / gw.splitModel()），
//    而 Node 没有同步 HTTP ⇒ 这里用「**启动预热**」把课程 / 学伴 / 模型清单 / 别名表
//    一次拉进内存，请求路径全同步读缓存。
//    ⇒ 5d-2b 的 **TTL / 后台刷新 / 锁 / stale-while-revalidate 一律没做**：
//      预热失败 ⇒ resolve() 抛明确错误（不静默用空目录）。
//
// ⚠️ 显式不做（登记在 docs/TS侧待修清单）：
//    · 图谱课 mapCourse（MapCourse 客户端没搬 ⇒ 抛 NotImplementedUpstreamError）
//    · 凭证过期自动续期（sidecar）
import { PyDict, PyNum, type PyVal } from "../protocol/pyjson.ts";
import { pyLen, pyStr, pyTruthy } from "../prompt/pystr.ts";
import { buildChatBody } from "../upstream/body.ts";
import { timeoutFor, type UpstreamConfig } from "../upstream/config.ts";
import { DEFAULT_MODEL } from "../upstream/consts.ts";
import {
  buildStaticAliases, aliasTable, matchModelCode, splitModel,
  resolveTarget, catalogAssemble, upstreamModelCodes, upstreamModels,
  type SelectIo,
} from "./select.ts";
import {
  newBreaker, breakerOpen, breakerFail, breakerOk, breakerErrorMsg,
  newTlsBox, setCleanTime, takeCleanTime, forwardCleanTime,
  resetStreamEvents, noteStreamEvent, takeStreamEvents,
  traceWrite, traceMaxBytes, longCtx, gatewayTimeoutFor,
  type TraceIo, type BreakerState, type TlsBox, type GatewayCfg,
} from "./runtime.ts";
import { isBadAnswer } from "./badanswer.ts";
import {
  createUpstreamClient, NotImplementedUpstreamError, UpstreamTimeoutError,
  type UpstreamClient, type UpstreamClientOptions,
} from "./upstreamclient.ts";
import { fmtStreamEvents } from "../server/handler.ts";
import type { ChatGateway } from "../server/chat.ts";
import type { StreamGateway, StreamEvent } from "../server/stream.ts";
import { appendFileSync, existsSync, mkdirSync, renameSync, statSync } from "node:fs";
import { randomUUID } from "node:crypto";

export interface TsGatewayOptions {
  env?: Record<string, string | undefined>;
  now?: () => number;
  rand?: () => string;
  upstream?: UpstreamClient;
  upstreamOpts?: UpstreamClientOptions;
  traceIo?: TraceIo;
}

/** 真实文件系统的 trace io（Python: os.makedirs / os.path.* / open(path, "a")） */
export const fsTraceIo: TraceIo = {
  makedirs: (d) => { mkdirSync(d, { recursive: true }); },
  exists: (p) => existsSync(p),
  getsize: (p) => statSync(p).size,
  replace: (a, b) => { renameSync(a, b); },
  appendUtf8: (p, t) => { appendFileSync(p, t, "utf8"); },
};

/** Python: str(uuid.uuid4().int)[:10] */
export function defaultRand(): string {
  const hex = randomUUID().replace(/-/g, "");
  return BigInt("0x" + hex).toString().slice(0, 10);
}

export class TsGateway implements StreamGateway {
  readonly cfg: UpstreamConfig;
  readonly up: UpstreamClient;
  private readonly env: Record<string, string | undefined>;
  private readonly now: () => number;
  private readonly rand: () => string;
  private readonly traceIo: TraceIo;
  private readonly breaker: BreakerState = newBreaker();
  private readonly tls: TlsBox = newTlsBox();
  private readonly gwCfg: GatewayCfg;
  private readonly io: SelectIo;

  private courseList: PyVal[] = [];
  private readonly agentRaw = new Map<string, PyDict>();
  private readonly agents = new Map<string, PyDict>();
  private readonly modelsByApp = new Map<string, PyVal[]>();
  private codes: Set<string> | null = null;
  private perCourse = new Map<string, string[]>();
  private aliasTbl: PyDict = buildStaticAliases();
  /** /v1/models 用：运行时探测出来的别名（warmup 时算一次） */
  private catAliases: PyVal = new PyDict();
  private warmed = false;

  constructor(cfg: UpstreamConfig, opts: TsGatewayOptions = {}) {
    this.cfg = cfg;
    this.env = opts.env ?? (process.env as Record<string, string | undefined>);
    this.now = opts.now ?? (() => Date.now() / 1000);
    this.rand = opts.rand ?? defaultRand;
    this.traceIo = opts.traceIo ?? fsTraceIo;
    this.up = opts.upstream ?? createUpstreamClient(cfg, opts.upstreamOpts);
    this.gwCfg = {
      timeoutFor: (n: PyVal) => new PyNum(String(timeoutFor(this.cfg, n))),
      timeoutLongChars: new PyNum(String(this.cfg.timeoutLongChars)),
    };
    this.io = {
      agentOfCourse: (cid: string) => this.agentRaw.get(cid) ?? null,
      mapInfo: (_cid: string): PyVal => {
        throw new NotImplementedUpstreamError("图谱课 MapCourse 客户端");
      },
      models: (appCode: PyVal) => this.modelsByApp.get(pyStr(appCode)) ?? [],
    };
  }

  /** ⭐ 诊断：warmup 的每个上游调用单独标注，失败时说出「哪一步 + 耗时 + 错误名 + 栈」 */
  private async stage<T>(label: string, fn: () => Promise<T>): Promise<T> {
    const t0 = Date.now();
    try {
      return await fn();
    } catch (e) {
      const err = e as Error;
      const name = err && err.name ? err.name : "Error";
      const msg = err && err.message ? err.message : String(e);
      process.stderr.write(
        "[polymas-ts] warmup 阶段「" + label + "」失败（耗时 " + (Date.now() - t0) + "ms）："
        + name + ": " + msg + "\n",
      );
      if (err && err.stack) process.stderr.write(err.stack + "\n");
      throw e;
    }
  }

  /** ⭐ 启动预热：课程 → 学伴 → 模型清单 → 别名表（**只做一次**，无 TTL / 无后台刷新） */
  async warmup(): Promise<void> {
    const courses = await this.stage("listCourses", () => this.up.listCourses());
    this.courseList = courses;
    for (const c of courses) {
      if (!(c instanceof PyDict)) continue;
      if (pyStr(c.get("courseType")) === "mapCourse") continue;
      const cid = pyStr(c.get("courseId"));
      const agent = await this.stage("agentOfCourse:" + cid, () => this.up.agentOfCourse(cid));
      if (!(agent instanceof PyDict)) continue;
      this.agentRaw.set(cid, agent);
      const appCode = pyStr(agent.get("appCode"));
      if (!this.modelsByApp.has(appCode)) {
        const ms = await this.stage("models:" + appCode, () => this.up.models(agent.get("appCode")));
        this.modelsByApp.set(appCode, Array.isArray(ms) ? (ms as PyVal[]) : []);
      }
    }
    const r = upstreamModelCodes(this.courseList, this.io);
    this.codes = r.out;
    this.perCourse = r.per;
    const cat = catalogAssemble(this.courseList, this.codes, this.now());
    this.catAliases = cat.get("aliases") as PyVal;
    this.aliasTbl = aliasTable(buildStaticAliases(), this.catAliases);
    this.warmed = true;
  }

  // ── Gateway 接口 ────────────────────────────────────────────────────

  apiKey(): string {
    return this.cfg.apiKey || "";
  }

  upstreamModels(course: string): unknown[] {
    return upstreamModels(course, this.courseList, this.agents, this.io) as unknown[];
  }

  splitModel(model: string): [string, string] {
    return splitModel(model, this.aliasTbl, this.codes);
  }

  // 接口要求有这两个方法；恒不启用（不会被 prepareChat 调到 resolveAuto）
  isAuto(_model: string): boolean {
    return false;
  }

  resolveAuto(_model: string, _agentMode: boolean, _promptChars: number, _forceLane?: boolean): [string, string] {
    throw new Error("resolveAuto 未实现");
  }

  courseModelCodes(course: string): string[] {
    return this.perCourse.get(course) ?? [];
  }

  /** Python Gateway._split_course_only（只取课程段） */
  splitCourseOnly(modelStr: string): string {
    let parts = String(modelStr || "").split("/").filter((p) => p !== "");
    if (parts.length > 0) {
      const h = parts[0].toLowerCase();
      if (h === "polymas" || h === "polymas-openai") parts = parts.slice(1);
    }
    if (parts.length === 0) return "";
    if (parts.length === 1) {
      const key = parts[0].toLowerCase();
      if (this.aliasTbl.has(key)) {
        const t = this.aliasTbl.get(key);
        if (typeof t === "string") parts = t.split("/").filter((p) => p !== "");
      }
    }
    if (parts.length >= 2 && matchModelCode(parts[parts.length - 1], this.codes) !== "") {
      parts = parts.slice(0, parts.length - 1);
    }
    if (parts.length === 1 && matchModelCode(parts[0], this.codes) !== "") return "";
    return parts.join("/");
  }

  courses(): PyVal[] {
    return this.courseList;
  }

  /** /polymas/courses：Python gw.up.agent_of_course(cid)（TS 读预热缓存，同步） */
  agentOfCourse(cid: string): PyVal {
    return this.agentRaw.get(cid) ?? null;
  }

  /** /polymas/courses：Python gw.mapc.map_info(cid) —— 图谱课客户端未搬 ⇒ 响亮失败 */
  mapInfo(_cid: string): PyVal {
    throw new NotImplementedUpstreamError("图谱课 MapCourse 客户端");
  }

  /** /v1/models：静态别名基线（Python MODEL_ALIASES） */
  staticAliases(): PyVal {
    return buildStaticAliases();
  }

  /** /v1/models：运行时探测出来的别名 + 上游模型码集合 */
  probedAliases(): { aliases: PyVal; codes: Iterable<string> } {
    return { aliases: this.catAliases, codes: this.codes ?? [] };
  }

  resolve(course: string): PyVal {
    if (!this.warmed) {
      throw new Error("网关尚未预热课程目录（warmup 未完成或失败）⇒ 无法解析课程：" + course);
    }
    return resolveTarget(course, this.courseList, this.agents, this.io);
  }

  setCleanTime(ct: string): void {
    setCleanTime(this.tls, ct);
  }

  trace(kind: string, text: string, extra: PyDict | null): void {
    traceWrite(this.traceIo, {
      traceDir: this.cfg.traceDir,
      now: this.now(),
      kind,
      text,
      extra: extra === null ? null : (extra as PyVal),
      maxBytes: traceMaxBytes(this.env["POLYMAS_TRACE_MAX_BYTES"] ?? null),
    });
  }

  // ── 内部 ────────────────────────────────────────────────────────────

  private chatBody(target: PyDict, question: string, model: string, cleanTime: string): PyDict {
    return buildChatBody({
      appCode: pyStr(target.get("appCode")),
      question,
      model: model || DEFAULT_MODEL,
      userNid: this.cfg.userNid,
      cleanTime,
      now: this.now(),
      rand: this.rand(),
      env: this.env,
    }).body;
  }

  private timeoutSec(question: string): number {
    return Number(gatewayTimeoutFor(this.gwCfg, pyLen(question)).raw);
  }

  private guardKind(target: PyDict, course: string): void {
    const kind = pyStr(target.get("kind"));
    if (kind === "spocCourse") {
      throw new Error(pyStr(target.get("note")) || ("翻转课没有可用的 AI 学伴：" + course));
    }
    if (kind === "mapCourse") {
      throw new NotImplementedUpstreamError("图谱课（mapCourse）问答");
    }
  }

  private breakerGuard(): void {
    if (breakerOpen(this.breaker, this.now())) {
      throw new Error(breakerErrorMsg(this.breaker));
    }
  }

  private noteFailure(e: unknown, question: string): void {
    const isTo = e instanceof UpstreamTimeoutError;
    breakerFail(this.breaker, this.now(), isTo, isTo && longCtx(this.gwCfg, question));
  }

  private forwardCt(ct: PyVal): void {
    forwardCleanTime(
      { set_clean_time: (v: PyVal) => { this.up.setCleanTime(pyStr(v)); } },
      ct,
    );
  }

  // ── ask / askStream（照搬 Python Gateway）──────────────────────────

  async ask(course: string, question: string, model: string): Promise<[string, string]> {
    const ct = takeCleanTime(this.tls);
    this.forwardCt(ct);
    const target = this.resolve(course);
    if (!(target instanceof PyDict)) throw new Error("resolve 返回的不是 dict");
    this.guardKind(target, course);
    this.breakerGuard();
    const cleanStr = pyStr(ct);
    let last = "";
    // Python: for _ in range(max(1, retries + 1))，retries 默认 1 ⇒ 最多两次
    for (let i = 0; i < 2; i++) {
      let answer = "";
      let reasoning = "";
      let events: string[] = [];
      try {
        const body = this.chatBody(target, question, model, cleanStr);
        const r = await this.up.chatOnce(body, this.timeoutSec(question));
        answer = r.answer;
        reasoning = r.reasoning;
        events = r.events;
      } catch (e) {
        this.noteFailure(e, question);
        throw e;
      }
      breakerOk(this.breaker);
      // ⚠️ Python: `"ERROR" in events` 是**元素相等**（events 是 list[str]）
      if (events.indexOf("ERROR") >= 0 && !answer) { last = answer; continue; }
      if (isBadAnswer(answer, question)) { last = answer; continue; }
      const ex = new PyDict();
      ex.set("reasoning", reasoning);
      ex.set("course", course);
      ex.set("model", model);
      this.trace("answer", answer, ex);
      return [answer, reasoning];
    }
    return [last, ""];
  }

  async *askStream(course: string, question: string, model: string): AsyncGenerator<StreamEvent> {
    const ct = takeCleanTime(this.tls);
    this.forwardCt(ct);
    const target = this.resolve(course);
    if (!(target instanceof PyDict)) throw new Error("resolve 返回的不是 dict");
    this.guardKind(target, course);
    this.breakerGuard();
    const body = this.chatBody(target, question, model, pyStr(ct));
    const ans: string[] = [];
    const rsn: string[] = [];
    resetStreamEvents(this.tls);
    try {
      for await (const [kind, text] of this.up.chatEvents(body, this.timeoutSec(question))) {
        if (kind === "answer") {
          ans.push(text);
          yield ["answer", text];
        } else if (kind === "reasoning") {
          rsn.push(text);
          yield ["reasoning", text];
        } else {
          // ⭐⭐ 2026-12-07 生产实证（kimi-k3.1-pro，17:xx 那条 empty_answer 502）：
          //    上游**只发 out_complete、不发增量 ANSWER** 时，out_complete 里带着**全量**文本
          //    （含完整的 <tool name="read"> 调用）⇒ 非流式 chatOnce 有兜底
          //    （src/upstream/sse.ts 的 chatOnce：if (!answer) answer = text），
          //    但**流式 askStream 没有** ⇒ 流式侧拿到空正文 ⇒ 502 empty_answer
          //    ⇒ 上游明明给了工具调用，用户却只看到「上游未返回任何内容」。
          //    ⇒ 这里补上同样的兜底：还没收到任何增量时，把 out_complete 当答案。
          //    ⚠️ 只在「一个增量都没收到」时用（out_complete 是全量 ⇒ 不能和增量拼）。
          if (kind === "out_complete" && ans.length === 0 && pyTruthy(text as PyVal)) {
            ans.push(text as string);
            yield ["answer", text];
            continue;
          }
          // ⭐ 上游的**非答复**事件不许静默丢
          noteStreamEvent(this.tls, kind, text);
        }
      }
    } catch (e) {
      this.noteFailure(e, question);
      throw e;
    }
    breakerOk(this.breaker);
    const evs = takeStreamEvents(this.tls);
    const ex = new PyDict();
    ex.set("reasoning", rsn.join(""));
    ex.set("course", course);
    ex.set("model", model);
    ex.set("stream", true);
    const evList: PyVal[] = [];
    for (const ev of evs) {
      if (Array.isArray(ev)) {
        const d = new PyDict();
        d.set("kind", pyStr(ev[0]));
        d.set("text", pyStr(ev[1]));
        evList.push(d);
      }
    }
    ex.set("events", evList);
    this.trace("answer", ans.join(""), ex);
    const joined = ans.join("");
    const hasErr = evs.some((ev) => Array.isArray(ev)
      && String(ev[0]).toLowerCase().indexOf("error") >= 0);
    if (evs.length > 0 && (joined.trim() === "" || hasErr)) {
      const pairs: [string, unknown][] = evList.map((d) => [
        pyStr((d as PyDict).get("kind")), pyStr((d as PyDict).get("text")),
      ]);
      process.stderr.write("[polymas-openai] ⚠ 上游非答复事件：" + fmtStreamEvents(pairs) + "\n");
    }
    // ⭐ 哨兵帧：把事件交给 handler（心跳会把生成器放到工作线程跑）
    yield ["__events__", evList.map((d) => [
      pyStr((d as PyDict).get("kind")), pyStr((d as PyDict).get("text")),
    ])];
  }
}

/** ⭐ 类型自检：TsGateway 必须同时满足两个接口（编译期会报错，这里留个显式断言） */
export const _gwTypeCheck: ChatGateway | null = null;
