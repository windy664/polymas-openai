// ── 阶段 5d-1：Gateway 运行时层（熔断 / 超时分档 / trace / 流事件 / cleanTime）──────
//
// ⚠️ 范围：只搬**能离线对拍**的部分 —— 时钟与 io 全部注入。
// ⛔ 不搬（5d-2 / 阶段 6）：锁 / stale-while-revalidate / 后台刷新 /
//    真打上游的 ask · ask_stream 装配 / HTTP 入口 / systemd。
//
// ⚠️ 逐字照搬 Python（polymas_openai.py 的 Gateway），**包括它的 bug 与吞异常**：
//    · _breaker_open / _breaker_fail / _breaker_ok / _breaker_error
//    · _timeout_for（int(cfg.timeout_for(x))；任何异常 ⇒ 120）
//    · _long_ctx（len(q or "") >= int(cfg.timeout_long_chars)；任何异常 ⇒ False）
//    · _trace（记录构造 + 轮转 + 落盘；**任何失败都静默吞掉**）
//    · _reset_stream_events / _note_stream_event / take_stream_events（**读走即清**）
//    · set_clean_time / _take_clean_time（**读走即清**）/ _forward_clean_time（即使空串也转）
//
// ⭐ Python 的 thread-local 在 TS 里建模成「一个盒子 + 可能还不存在的 tls」
//    （Python: getattr(self, "_tls", None) ⇒ 半构造的 Gateway 会懒建）。
//    真正的「每请求一份」装配留给阶段 6。

import { PyDict, PyNum, pyDumps, pyLen, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pyFloatRepr } from "../openai/pydump.ts";
import { pyRepr, pySlice, pySplitWs, pyStr } from "../prompt/pystr.ts";
// ⚠️ 用 catalog 的 truthy，**不是** pystr 的 pyTruthy：后者对 NaN 返回 false，
//    而 Python bool(float("nan")) 是 True（2026-12-06 变异测试 int_nan_no_throw 逃逸时抓到）。
//    pystr.ts 属阶段 2 已验证代码 ⇒ 这里在消费方换用已覆盖 NaN 的那份。
import { CatalogPyError, truthy } from "../catalog/catalog.ts";

// ── Python 语义小助手 ────────────────────────────────────────────────

/** Python type(v).__name__ */
export function pyTypeName(v: PyVal): string {
  if (v === null) return "NoneType";
  if (typeof v === "string") return "str";
  if (typeof v === "boolean") return "bool";
  if (v instanceof PyNum) return v.isFloat ? "float" : "int";
  if (Array.isArray(v)) return "list";
  if (v instanceof PyDict) return "dict";
  return "object";
}

/** Python len(v)：str 数**码点**；list / dict 数元素；其余抛 TypeError */
export function pyLenOf(v: PyVal): number {
  if (typeof v === "string") return pyLen(v);
  if (Array.isArray(v)) return v.length;
  if (v instanceof PyDict) return v.keys.length;
  throw new CatalogPyError(
    "TypeError",
    "object of type '" + pyTypeName(v) + "' has no len()",
  );
}

/**
 * Python int(str)：**非法即抛 ValueError**（文案照搬）。
 * ⚠️ 不用 pystr.pyIntStrict（阶段 2 已验证代码）：它把下划线**无条件**删掉，
 *    于是 "1__2" / "1_" / "_1" 都被当成合法 —— Python 只允许**单个**下划线
 *    夹在两个数字之间。2026-12-06 冒烟抓到 ⇒ 这里本地覆盖（已记入 docs）。
 * ⚠️ 只覆盖 base-10 ASCII 数字；Python 还认 Unicode 数字（如全角）⇒ 已知缺口。
 */
function pyIntFromStr(s: string): number {
  const t = pyStrip(s);
  if (!/^[+-]?\d+(?:_\d+)*$/.test(t)) {
    throw new CatalogPyError(
      "ValueError",
      "invalid literal for int() with base 10: " + pyRepr(s),
    );
  }
  return Number(t.replace(/_/g, ""));
}

/**
 * Python int(v)（**非法即抛**，类名照搬）。
 * ⚠️ 只覆盖 base-10 ASCII 数字（带符号 / 首尾空白 / 夹在数字间的下划线）；
 *    Python 还认 Unicode 数字（如全角）⇒ 已知缺口（见 docs）。
 */
export function pyIntOf(v: PyVal): number {
  if (typeof v === "boolean") return v ? 1 : 0;
  if (v instanceof PyNum) {
    if (!v.isFloat) return Number(v.raw);
    const f = Number(v.raw);
    if (Number.isNaN(f)) {
      throw new CatalogPyError("ValueError", "cannot convert float NaN to integer");
    }
    if (!Number.isFinite(f)) {
      throw new CatalogPyError("OverflowError", "cannot convert float infinity to integer");
    }
    return Math.trunc(f);
  }
  if (typeof v === "string") return pyIntFromStr(v);
  throw new CatalogPyError(
    "TypeError",
    "int() argument must be a string, a bytes-like object or a real number, not '"
      + pyTypeName(v) + "'",
  );
}

/** Python n >= b（n 是 int）：b 不是数字 ⇒ TypeError */
export function pyGeInt(n: number, b: PyVal): boolean {
  if (b === true) return n >= 1;
  if (b === false) return n >= 0;
  if (b instanceof PyNum) return n >= Number(b.raw);
  throw new CatalogPyError(
    "TypeError",
    "'>=' not supported between instances of 'int' and '" + pyTypeName(b) + "'",
  );
}

/** Python list(v)：list / str / dict（取键）；其余抛 TypeError */
function pyListOf(v: PyVal): PyVal[] {
  if (Array.isArray(v)) return v.slice();
  if (typeof v === "string") return Array.from(v);
  if (v instanceof PyDict) return v.keys.slice();
  throw new CatalogPyError(
    "TypeError",
    "'" + pyTypeName(v) + "' object is not iterable",
  );
}

/** Python os.path.join(dir, name)（name 是常量、不以 / 开头） */
function pyJoinDir(dir: string, name: string): string {
  if (dir === "") return name;
  if (dir.endsWith("/")) return dir + name;
  return dir + "/" + name;
}

// ── 超时分档（Gateway 侧；Config.timeout_for 已在 src/upstream/config.ts）──────

/**
 * 网关眼里的 cfg：**只需要这两个成员**（Python 侧也是只用到这两个）。
 * ⭐ 之所以做成接口而不是直接吃 UpstreamConfig：半构造 / 桩网关的
 *    cfg.timeout_for 可能返回非 int 甚至抛异常 ⇒ 网关层必须照搬那层 try/except。
 */
export interface GatewayCfg {
  timeoutFor(promptChars: PyVal): PyVal;
  timeoutLongChars: PyVal;
}

/** Python: Gateway._timeout_for ⇒ int(cfg.timeout_for(x))；**任何异常 ⇒ 120** */
export function gatewayTimeoutFor(cfg: GatewayCfg, promptChars: PyVal): PyVal {
  try {
    return new PyNum(String(pyIntOf(cfg.timeoutFor(promptChars))));
  } catch {
    return new PyNum("120");
  }
}

/**
 * Python: Gateway._long_ctx ⇒ len(question or "") >= int(cfg.timeout_long_chars)
 * ⚠️ **任何异常 ⇒ False**（question 是数字 / cfg 字段非法都走这里）
 */
export function longCtx(cfg: GatewayCfg, question: PyVal): boolean {
  try {
    const n = pyLenOf(truthy(question) ? question : "");
    return pyGeInt(n, new PyNum(String(pyIntOf(cfg.timeoutLongChars))));
  } catch {
    return false;
  }
}

/** Python Config 里超时相关的三个字段（PyVal：桩 / 半构造的 cfg 可以是任意值） */
export interface ConfigLike {
  timeout: PyVal;
  timeoutLong: PyVal;
  timeoutLongChars: PyVal;
}

/**
 * Python: Config.timeout_for(prompt_chars)
 *   try: n = int(prompt_chars or 0)  except: n = 0
 *   return timeout_long if n >= timeout_long_chars else timeout
 * ⚠️ try **只**包住 int()：n >= timeout_long_chars 若是「int vs 非数字」会**抛出去**
 *    （网关层的 _timeout_for 才会把它兜成 120）。
 * ⚠️ 与 src/upstream/config.ts 的 timeoutFor 是同一段 Python 的两份实现
 *    （那份吃 number 类型的 UpstreamConfig，这份吃 PyVal）—— 都对 Python 对拍过。
 */
export function cfgTimeoutFor(cfg: ConfigLike, promptChars: PyVal): PyVal {
  let n = 0;
  try {
    n = pyIntOf(truthy(promptChars) ? promptChars : new PyNum("0"));
  } catch {
    n = 0;
  }
  return pyGeInt(n, cfg.timeoutLongChars) ? cfg.timeoutLong : cfg.timeout;
}

/** Python: TRACE_MAX_BYTES = int(os.environ.get(K) or 256 * 1024 * 1024) */
export function traceMaxBytes(raw: string | null): number {
  const s = raw === null || raw === "" ? "268435456" : raw;
  return pyIntOf(s);
}

// ── 熔断 ────────────────────────────────────────────────────────────

export const BREAKER_FAILS = 3;
export const BREAKER_TIMEOUT_FAILS = 6;
export const BREAKER_COOLDOWN = 60;

export interface BreakerState {
  upFails: number;
  upTimeouts: number;
  upFailAt: number;
}

/** Python: Gateway.__init__ 里的 _up_fails = 0 / _up_timeouts = 0 / _up_fail_at = 0.0 */
export function newBreaker(): BreakerState {
  return { upFails: 0, upTimeouts: 0, upFailAt: 0 };
}

/**
 * Python: Gateway._breaker_open
 * ⚠️ 两个门槛是 **or** 关系：失败数没到 3 **且** 超时数没到 6 ⇒ 不开闸。
 * ⚠️ 开闸后看「距上次失败是否 < 60s」—— **_breaker_ok 不重置 _up_fail_at**。
 */
export function breakerOpen(s: BreakerState, now: number): boolean {
  if (s.upFails < BREAKER_FAILS && s.upTimeouts < BREAKER_TIMEOUT_FAILS) return false;
  return (now - s.upFailAt) < BREAKER_COOLDOWN;
}

/**
 * Python: Gateway._breaker_fail(timeout, soft)
 * ⭐ 只有「超时 **且** 长上下文」才记超时；其余（短上下文超时 / 连不上 / 报错）记硬失败。
 */
export function breakerFail(
  s: BreakerState, now: number, timeout: PyVal, soft: PyVal,
): void {
  if (truthy(timeout) && truthy(soft)) s.upTimeouts += 1;
  else s.upFails += 1;
  s.upFailAt = now;
}

/** Python: Gateway._breaker_ok（⚠️ 只清两个计数，**不重置** _up_fail_at） */
export function breakerOk(s: BreakerState): void {
  s.upFails = 0;
  s.upTimeouts = 0;
}

/** Python: Gateway._breaker_error 的文案（返回的是 RuntimeError 实例，不抛） */
export function breakerErrorMsg(s: BreakerState): string {
  return "上游暂时不可用（连续失败 " + String(s.upFails) + " 次 / 超时 "
    + String(s.upTimeouts) + " 次，" + String(BREAKER_COOLDOWN) + "s 内不再重试）。"
    + "这是 polymas 侧的网络/服务问题，不是请求本身的问题；"
    + "稍等一会儿再试，或先用 aixueban 那个网关。";
}

// ── thread-local 盒子（cleanTime + 流事件）────────────────────────────

export interface Tls {
  /** Python: tls.clean_time（**属性不存在** = undefined） */
  cleanTime?: PyVal;
  /** Python: tls.stream_events（**属性不存在** = undefined） */
  streamEvents?: PyVal;
}

export interface TlsBox {
  /** null = Python 的 getattr(self, "_tls", None) 拿到 None（半构造网关） */
  tls: Tls | null;
}

export function newTlsBox(): TlsBox {
  return { tls: null };
}

/** Python: Gateway.set_clean_time ⇒ tls.clean_time = clean_time or "" */
export function setCleanTime(box: TlsBox, cleanTime: PyVal): void {
  if (box.tls === null) box.tls = {};
  box.tls.cleanTime = truthy(cleanTime) ? cleanTime : "";
}

/**
 * Python: Gateway._take_clean_time
 * ⚠️ **读走即清**（del 缺属性会被 except 吞掉）⇒ 同一线程的下一轮拿不到上一轮的游标。
 */
export function takeCleanTime(box: TlsBox): PyVal {
  const tls = box.tls;
  if (tls === null) return "";
  const ct = tls.cleanTime === undefined ? "" : tls.cleanTime;
  try {
    delete tls.cleanTime;
  } catch {
    // Python: del tls.clean_time 缺属性 ⇒ AttributeError ⇒ 被 except 吞掉
  }
  return truthy(ct) ? ct : "";
}

/** Python 侧上游客户端的形状（只有 set_clean_time 是可选的） */
export interface UpstreamLike {
  set_clean_time?: unknown;
}

/**
 * Python: Gateway._forward_clean_time
 * ⚠️ 用 getattr 容错（up 没有 / 没有 setter / setter 不可调用 / setter 抛异常 ⇒ 全部静默）
 * ⚠️ **即使是空串也要转**（set("") ⇒ 顺手清掉上游那边可能残留的旧游标）
 */
export function forwardCleanTime(up: UpstreamLike | null, cleanTime: PyVal): void {
  const setter = up === null || up === undefined ? null : up.set_clean_time;
  if (setter === null || setter === undefined) return;
  if (typeof setter !== "function") return; // Python: TypeError: '...' object is not callable ⇒ 被吞
  try {
    (setter as (v: PyVal) => void)(truthy(cleanTime) ? cleanTime : "");
  } catch {
    // Python: except Exception: pass
  }
}

// ── 上游「非答复」事件 ───────────────────────────────────────────────

/** Python: Gateway._reset_stream_events（每轮流式开始时调 ⇒ 不串到下一轮） */
export function resetStreamEvents(box: TlsBox): void {
  if (box.tls === null) box.tls = {};
  box.tls.streamEvents = [];
}

/**
 * Python: Gateway._note_stream_event
 * ⭐ 记一条上游的**非答复**事件（error / OUT_COMPLETE / …），原先被静默丢弃。
 * ⚠️ text 不是字符串时 **不吞**：(text or "").split() 抛 AttributeError。
 * ⚠️ 空白折叠用 Python 的 str.split() 集合（**不是** JS 的 \s），[:80] 按**码点**切。
 */
export function noteStreamEvent(box: TlsBox, kind: PyVal, text: PyVal): void {
  if (box.tls === null) box.tls = {};
  const tls = box.tls;
  const raw = tls.streamEvents === undefined ? null : tls.streamEvents;
  let ev: PyVal[];
  if (raw === null) {
    ev = [];
    tls.streamEvents = ev;
  } else if (Array.isArray(raw)) {
    ev = raw;
  } else {
    throw new CatalogPyError(
      "AttributeError",
      "'" + pyTypeName(raw) + "' object has no attribute 'append'",
    );
  }
  const t = truthy(text) ? text : "";
  if (typeof t !== "string") {
    throw new CatalogPyError(
      "AttributeError",
      "'" + pyTypeName(t) + "' object has no attribute 'split'",
    );
  }
  ev.push([pyStr(kind), pySlice(pySplitWs(t).join(" "), 0, 80)]);
}

/** Python: Gateway.take_stream_events（**读走即清**） */
export function takeStreamEvents(box: TlsBox): PyVal[] {
  const tls = box.tls;
  if (tls === null) return [];
  const raw = tls.streamEvents === undefined ? null : tls.streamEvents;
  const ev = truthy(raw) ? pyListOf(raw) : [];
  tls.streamEvents = [];
  return ev;
}

// ── trace（默认关）──────────────────────────────────────────────────

export interface TraceIo {
  /** Python: os.makedirs(d, exist_ok=True) */
  makedirs(dir: string): void;
  /** Python: os.path.exists(path) */
  exists(path: string): boolean;
  /** Python: os.path.getsize(path)（**可能抛**） */
  getsize(path: string): number;
  /** Python: os.replace(src, dst) */
  replace(src: string, dst: string): void;
  /**
   * Python: with open(path, "a", encoding="utf-8") as f: f.write(line)
   * ⚠️ 必须**先建文件再编码**（编码失败时文件已经存在且为空）
   */
  appendUtf8(path: string, text: string): void;
}

export interface TraceOpts {
  /** Python: self.cfg.trace_dir（假值 ⇒ 直接 return，什么都不写） */
  traceDir: PyVal;
  /** Python: time.time() */
  now: number;
  kind: PyVal;
  text: PyVal;
  /** Python: extra（dict / None / 其它；**非 dict 的真值 ⇒ .items() AttributeError**） */
  extra: PyVal;
  /** Python: TRACE_MAX_BYTES */
  maxBytes: number;
}

/**
 * Python: Gateway._trace
 * ⭐ 落盘**上游原文** ⇒ 判定「网关有没有改写/截断上游产物」时能对同一个响应逐字节比对。
 * ⚠️ **任何失败都静默吞掉**（trace 失败绝不能影响正常服务）⇒ 返回 void，
 *    判据只能靠「目录里最后留下了什么」来观察。
 */
export function traceWrite(io: TraceIo, o: TraceOpts): void {
  if (!truthy(o.traceDir)) return;
  try {
    const dir = pyStr(o.traceDir);
    io.makedirs(dir);
    const rec = new PyDict();
    rec.set("ts", new PyNum(pyFloatRepr(o.now)));
    rec.set("kind", o.kind);
    rec.set("len", new PyNum(String(pyLenOf(o.text))));
    rec.set("text", o.text);
    if (truthy(o.extra)) {
      // ⚠️ Python: rec.update({k: v for k, v in extra.items()})
      //    非 dict 的真值 ⇒ AttributeError ⇒ 被外层 except 吞掉 ⇒ **什么都不写**
      if (!(o.extra instanceof PyDict)) {
        throw new CatalogPyError(
          "AttributeError",
          "'" + pyTypeName(o.extra) + "' object has no attribute 'items'",
        );
      }
      // ⚠️ dict.update：**已存在的键覆盖值但保持原位置**（PyDict.set 正是这个语义）
      for (const k of o.extra.keys) rec.set(k, o.extra.get(k));
    }
    const line = pyDumps(rec) + "\n";
    const path = pyJoinDir(dir, "upstream.jsonl");
    try {
      if (io.exists(path) && io.getsize(path) > o.maxBytes) {
        io.replace(path, path + ".1");
      }
    } catch {
      // Python: 轮转失败不影响写
    }
    io.appendUtf8(path, line);
  } catch {
    // Python: except Exception: pass —— trace 失败绝不能影响正常服务
  }
}
