// speed.ts —— 用真实流量学出来的模型选择（auto 路由的自适应层）
//
// ─────────────────────────────────────────────────────────────────────
// ⛔⛔ **2026-12-06 用户拍板：TS 侧不做 auto（自动选择）** ⛔⛔
//
// 本模块是 auto 选路的**自适应层**（Python: polymas_speed.py，配合
// Gateway.resolve_auto 里的 pick_with_speed / rank）。既然 TS 网关不做 auto
// ⇒ **本文件目前没有任何生产消费方**，只有判据在用它：
//   tools/diff_speed_ts_py.py（138 条对拍）/ tools/mut_speed.py（123 条变异）
//
// ⭐ 为什么**不删**：它是逐字照搬 + 已对拍 + 已变异全红的代码，
//   留着比删掉将来再重写便宜；哪天要开 auto，接回 Handler 就能用。
//
// ⚠️ 如果**真的**要在 TS 侧开 auto，缺的不只是这个模块。还要搬 Python 的
//   resolve_auto / _lane_candidates / _default_agent_course / auto_tier_mode /
//   is_auto / agent 泳道接管 —— 那些**一行都没搬**，而且 5c 的判据把 auto
//   登记成了 allowlist（见 docs/TS侧待修清单 第八节）。
// ─────────────────────────────────────────────────────────────────────
//
// 逐字照搬 polymas_speed.py（423 行）。⭐ 五个必须记住的语义：
//   ① **ok = 上游是否成功返回内容**（不是「有没有调工具」）⇒ tool_ok 另记
//   ② **按 prompt 规模分桶**：record 同时更新「全局 + 该桶」，rank/pick 只看该桶；
//      该桶没人测过 ⇒ **退回静态先验**（⚠️ 关键修复：否则别的档位唯一样本够的模型会独占第一）
//   ③ **冷启动不探索**：没有任何实测时不随机换模型（没有排序依据 ⇒ 纯浪费）
//   ④ **探索优先挑「没测过的」**；没有未实测的就**不探索**（不挑已知慢 10 倍的）
//   ⑤ **save 先读盘再按 (n, ts) 合并**（逐桶也合并）⇒ 多进程计数只增不减
//
// ⚠️ 与 Python 的**两处刻意差异**（都不影响行为）：
//   · 没有进程级单例 REGISTRY（TS 侧由网关显式构造）⇒ 模块级 pick 改成 pickWith(reg, env, ...)
//   · Python 的 `set(a) | set(b)` 迭代序**随哈希随机化**⇒ speed.json 顶层键序不可复现，
//     TS 侧用「a 的键 + b 独有的键」的确定性顺序（判据按语义比对，不比字节）
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { homedir } from "node:os";
import { PyDict, PyNum, pyCmp, pyLoads, type PyVal } from "../protocol/pyjson.ts";
import { pyDumpIndent, pyFloatRepr } from "../openai/pydump.ts";
import { pyIntStrict, pyFloatStrict, pyStr, pyStrip, pyTruthy } from "../prompt/pystr.ts";

export const PATH_ENV = "POLYMAS_SPEED_FILE";
/** 至少要几条实测才让实测数据说了算（低于此 ⇒ 用静态表） */
export const DEFAULT_MIN_SAMPLES = 3;
/** 成功率门槛：低于它的模型先降级（哪怕它更快） */
export const DEFAULT_SUCCESS_FLOOR = 0.8;
/** 探索率：这么多次里挑一次「非最快」⇒ 持续学到别的模型 */
export const DEFAULT_EXPLORE = 0.15;
/** 延迟的指数移动平均系数（新样本权重） */
export const EMA_ALPHA = 0.3;
/** prompt 规模分桶的边界（字符数）：0:<1万 / 1:1~6万 / 2:6~15万 / 3:≥15万 */
export const BUCKET_EDGES: number[] = [10000, 60000, 150000];
export const BUCKET_NAMES: string[] = ["<1万字", "1-6万字", "6-15万字", "≥15万字"];

/** 时钟 / 随机源 / env（判据注入 ⇒ 零副作用、可复现） */
export interface SpeedIo {
  now(): number;
  random(): number;
  /** Python random.randint(lo, hi)：**两端都含** */
  randint(lo: number, hi: number): number;
  env: Record<string, string | undefined>;
}

// ── PyVal 侧的数值辅助（Python int()/float() 的语义）──────────────────────

function numInt(n: number): PyNum {
  return new PyNum(String(Math.trunc(n)));
}

function numFloat(n: number): PyNum {
  return new PyNum(pyFloatRepr(n));
}

/** 带 Python 异常类名的错误（判据要逐字比「抛不抛 + 类名」） */
export class PyNamedError extends Error {
  readonly pyName: string;
  constructor(pyName: string, message: string) {
    super(message);
    this.pyName = pyName;
  }
}

/** Python type(x).__name__ */
function pyTypeName(v: SV): string {
  if (v === null || v === undefined) return "NoneType";
  if (typeof v === "boolean") return "bool";
  if (typeof v === "number") return Number.isInteger(v) ? "int" : "float";
  if (typeof v === "string") return "str";
  if (v instanceof PyNum) return v.isFloat ? "float" : "int";
  if (Array.isArray(v)) return "list";
  if (v instanceof PyDict) return "dict";
  return "object";
}

/**
 * Python str(v)。
 * ⚠️ pystr.pyStr 对 None 会返回 "null"（String(null)），而 Python 是 "None"；
 *    JS number 也要先包成 PyNum 才走 Python 的 int/float repr。
 */
function strOf(v: SV): string {
  if (v === null || v === undefined) return "None";
  if (typeof v === "number") {
    return pyStr(new PyNum(Number.isInteger(v) && Math.abs(v) <= Number.MAX_SAFE_INTEGER
      ? String(v) : pyFloatRepr(v)));
  }
  return pyStr(v);
}

/** speed 模块的入参：PyVal 或 JS number（判据 / 网关两边都会传） */
export type SV = PyVal | number | undefined;

/**
 * Python bool(v)。
 *
 * ⚠️ 不直接用 `pystr.pyTruthy`：它对 **NaN 返回 false**（`f !== 0 && !Number.isNaN(f)`），
 *    而 Python `bool(float("nan"))` 是 **True**。2026-12-06 变异测试抓到的分歧。
 *    `pystr.pyTruthy` 属阶段 2 已验证代码、其自身判据不覆盖 NaN ⇒ 这里**本地覆盖**，
 *    不动 pystr.ts（已记入 docs/TS侧待修清单）。
 *
 * ⚠️ 另：pyTruthy 只吃 PyVal（**JS number 会落到 return false**）⇒ 这里补上 number 分支，
 *    否则 `bucket_of(10000)` 会静默变成 0（2026-12-06 冒烟抓到的真 bug）。
 */
function truthy(v: SV): boolean {
  if (typeof v === "number") return v !== 0;
  if (v instanceof PyNum) {
    if (!v.isFloat) return v.raw !== "0" && v.raw !== "-0";
    // ⚠️ NaN / ±Infinity 都是 **truthy**（Python）；只有 0.0 / -0.0 是 falsy
    return Number(v.raw) !== 0;
  }
  return pyTruthy(v as PyVal);
}

/**
 * Python `int(float)`：NaN ⇒ **ValueError**；±Infinity ⇒ **OverflowError**；其余向零截断。
 * ⚠️ `Math.trunc(NaN)` 会静默给 NaN（2026-12-06 对拍抓到的真 bug：rank_n_nan）。
 */
function pyTruncInt(x: number): number {
  if (Number.isNaN(x)) {
    throw new PyNamedError("ValueError", "cannot convert float NaN to integer");
  }
  if (!Number.isFinite(x)) {
    throw new PyNamedError("OverflowError", "cannot convert float infinity to integer");
  }
  return Math.trunc(x);
}

/** Python int(x)：bool / int / float(截断) / str；其它类型抛（照搬） */
function intOf(v: SV): number {
  if (typeof v === "number") return pyTruncInt(v);
  if (v === true) return 1;
  if (v === false) return 0;
  if (v instanceof PyNum) return pyTruncInt(Number(v.raw));
  if (typeof v === "string") {
    try {
      return pyIntStrict(v);
    } catch (e) {
      throw new PyNamedError("ValueError", (e as Error).message);
    }
  }
  throw new PyNamedError("TypeError",
    "int() argument must be a string, a bytes-like object or a real number, not '" + pyTypeName(v) + "'");
}

/** Python float(x)：bool / int / float / str；其它类型抛（照搬） */
function floatOf(v: SV): number {
  if (typeof v === "number") return v;
  if (v === true) return 1;
  if (v === false) return 0;
  if (v instanceof PyNum) return Number(v.raw);
  if (typeof v === "string") {
    try {
      return pyFloatStrict(v);
    } catch (e) {
      throw new PyNamedError("ValueError", (e as Error).message);
    }
  }
  throw new PyNamedError("TypeError",
    "float() argument must be a string or a real number, not '" + pyTypeName(v) + "'");
}

/** Python `int(x or 0)` */
function intOr0(v: SV): number {
  return truthy(v) ? intOf(v) : 0;
}

/**
 * Python `float(d.get(k, 0.0))`。
 *
 * ⚠️⚠️ **没有 `or 0` 短路**——Python 源码写的是 `float(ra.get("ts", 0. or 0))`：
 *   · 键**不存在** ⇒ 用缺省 0.0
 *   · 键**存在但值是 null** ⇒ `float(None)` ⇒ **TypeError**
 *
 * 2026-12-06 对拍抓到的真 bug：TS 侧原来按 `x or 0.0` 短路 ⇒ 不抛 ⇒
 * 会把 Python 根本不写的 speed.json 写出来（计数被凭空改掉）。
 * 逐字照搬 Python 现状（含这个坑），切流后才修。
 */
function floatGet0(d: PyDict, k: string): number {
  return floatOf(d.has(k) ? (d.get(k) as SV) : 0.0);
}

/** v 是 int / float / bool ⇒ 数值；其它（None / str / list / dict）⇒ null（Python 算术会 TypeError） */
function pyNumOrNull(v: SV): number | null {
  if (typeof v === "number") return v;
  if (v === true) return 1;
  if (v === false) return 0;
  if (v instanceof PyNum) return Number(v.raw);
  return null;
}

/** Python `x * v`（x 是 float）⇒ v 不是数字就 TypeError */
function pyMulFloat(x: number, v: SV): number {
  const n = pyNumOrNull(v);
  if (n === null) {
    throw new PyNamedError("TypeError",
      "unsupported operand type(s) for *: 'float' and '" + pyTypeName(v) + "'");
  }
  return x * n;
}

/** Python `v / n`（n 是数字）⇒ v 不是数字就 TypeError */
function pyDiv(v: SV, n: number): number {
  const x = pyNumOrNull(v);
  if (x === null) {
    throw new PyNamedError("TypeError",
      "unsupported operand type(s) for /: '" + pyTypeName(v) + "' and 'int'");
  }
  return x / n;
}

/**
 * Python `max(1, v)`。
 * ⚠️ 不是 `Math.max`：Python 是 `v > 1 ? v : 1` ⇒ NaN 时 `nan > 1` 为假 ⇒ 返回 **1**
 *    （`Math.max(1, NaN)` 会给 NaN）。v 不是数字 ⇒ TypeError。
 */
function pyMax1(v: SV): number {
  const x = pyNumOrNull(v);
  if (x === null) {
    throw new PyNamedError("TypeError",
      "'>' not supported between instances of '" + pyTypeName(v) + "' and 'int'");
  }
  return x > 1 ? x : 1;
}

/** Python `a == b`（**不抛**：不同类型直接 False；NaN != NaN） */
function pyEq(a: SV, b: SV): boolean {
  const x = pyNumOrNull(a), y = pyNumOrNull(b);
  if (x !== null && y !== null) return x === y;
  if (typeof a === "string" && typeof b === "string") return a === b;
  return a === b;
}

/** Python `a < b`（不可比 ⇒ TypeError） */
function pyLt(a: SV, b: SV): boolean {
  const x = pyNumOrNull(a), y = pyNumOrNull(b);
  if (x !== null && y !== null) return x < y;
  if (typeof a === "string" && typeof b === "string") return a < b;
  throw new PyNamedError("TypeError",
    "'<' not supported between instances of '" + pyTypeName(a) + "' and '" + pyTypeName(b) + "'");
}

/** Python `x or {}`：falsy ⇒ 空 dict；truthy 但不是 dict ⇒ 后面 .get 会 AttributeError（照搬抛） */
function dictOrEmpty(v: PyVal): PyDict {
  if (!truthy(v)) return new PyDict();
  if (v instanceof PyDict) return v;
  throw new PyNamedError("AttributeError", "object has no attribute 'get'");
}

function shallowCopy(d: PyDict): PyDict {
  const o = new PyDict();
  for (const k of d.keys) o.set(k, d.map.get(k) as PyVal);
  return o;
}

// ── NaN / Infinity ───────────────────────────────────────────────────────
//
// ⚠️ Python 的 json.dump 默认 allow_nan=True ⇒ speed.json 里**可以**出现裸 NaN /
//    Infinity / -Infinity，而 json.load 读得回来。
//    ✅ `pyLoads`（src/protocol/pyjson.ts）**本来就认这三个字面量**（Parser 在
//       `c === "N"` / `c === "I"` / `-Infinity` 分支直接返回 PyNum）⇒ 不需要任何掩码。
//
// ⛔ 2026-12-06 变异测试抓到的**死代码**：这里原本有一层「把三个字面量换成占位串
//    再 pyLoads、解析完换回」的掩码（maskNonFinite / unmask / 加盐防撞车），
//    前提写的是「pyLoads 不认这三个字面量」——**与事实不符**。
//    证据：把 `pyLoads(maskNonFinite(raw, tok))` 换成 `pyLoads(raw)`，
//    126 条对拍**仍然 TS≠PY 0**。⇒ 那 ~50 行纯属风险（占位串撞车、字符串跳过的
//    边界），已删除。


// ── 公共函数 ─────────────────────────────────────────────────────────────

/** Python default_path() */
export function defaultPath(env: Record<string, string | undefined>): string {
  const v = env[PATH_ENV];
  const s = pyStrip(v === undefined || v === null ? "" : String(v));
  if (s !== "") return s;
  return join(homedir(), ".local", "share", "polymas-openai", "speed.json");
}

/** Python bucket_of(prompt_chars) ⇒ 0..3 */
export function bucketOf(promptChars: SV): number {
  let n = 0;
  try {
    n = intOf(truthy(promptChars) ? promptChars : 0);
  } catch {
    n = 0;
  }
  for (let i = 0; i < BUCKET_EDGES.length; i++) {
    if (n < BUCKET_EDGES[i]) return i;
  }
  return BUCKET_EDGES.length;
}

/** Python bucket_label(idx)：越界 / 非法 ⇒ str(idx)；负数按 Python 负索引 */
export function bucketLabel(idx: SV): string {
  try {
    let i = intOf(idx);
    if (i < 0) i += BUCKET_NAMES.length;
    if (i < 0 || i >= BUCKET_NAMES.length) {
      throw new PyNamedError("IndexError", "tuple index out of range");
    }
    return BUCKET_NAMES[i];
  } catch {
    return strOf(idx);
  }
}

/** Python _new_stats()（键序逐字照搬） */
export function newStats(): PyDict {
  const d = new PyDict();
  d.set("n", numInt(0));
  d.set("ok", numInt(0));
  d.set("tool_ok", numInt(0));
  d.set("ema", numFloat(0));
  d.set("last", numFloat(0));
  d.set("last_ok", true);
  d.set("last_tool_ok", false);
  d.set("ts", numFloat(0));
  d.set("buckets", new PyDict());
  return d;
}

/** Python _apply(st, seconds, ok, tool_ok) */
function apply(st: PyDict, seconds: number, ok: boolean, toolOk: boolean, now: () => number): void {
  const n = intOr0(st.get("n")) + 1;
  st.set("n", numInt(n));
  st.set("ts", numFloat(now()));
  if (ok) st.set("ok", numInt(intOr0(st.get("ok")) + 1));
  if (toolOk) st.set("tool_ok", numInt(intOr0(st.get("tool_ok")) + 1));
  if (n === 1) {
    st.set("ema", numFloat(EMA_ALPHA * seconds));
  } else {
    // ⚠️⚠️ Python 用 st["ema"]（不是 .get）+ **算术**：
    //   · 键不存在            ⇒ KeyError
    //   · 键存在但不是数字    ⇒ `(1-EMA_ALPHA) * st["ema"]` ⇒ **TypeError**（不是 KeyError！）
    //   2026-12-06 对拍抓到的真 bug：TS 原来对「ema 是 null」抛 KeyError。
    if (!st.has("ema")) throw new PyNamedError("KeyError", "'ema'");
    const prev = st.get("ema") as SV;
    st.set("ema", numFloat(pyMulFloat(1 - EMA_ALPHA, prev) + EMA_ALPHA * seconds));
  }
  st.set("last", numFloat(seconds));
  st.set("last_ok", ok);
  st.set("last_tool_ok", toolOk);
}

/** Python _read_disk(path)：坏文件 / 不存在 ⇒ {} */
function readDisk(path: string): PyDict {
  const out = new PyDict();
  try {
    if (!existsSync(path)) return out;
    // ⚠️ 必须走 pyLoads（不是 JSON.parse）：① 保 dict 插入序 ② 认裸 NaN / Infinity
    const lr = pyLoads(readFileSync(path, "utf8"));
    if (!lr.ok || !(lr.value instanceof PyDict)) return out;
    const st = lr.value.get("stats");
    if (st instanceof PyDict) {
      for (const k of st.keys) {
        const v = st.get(k);
        if (v instanceof PyDict) out.set(k, shallowCopy(v));
      }
    }
  } catch {
    /* Python: except Exception: pass */
  }
  return out;
}

/** Python _merge(a, b)：按 (n, ts) 取样本更多/更新的那份；**逐桶也合并** */
function merge(a: PyDict, b: PyDict): PyDict {
  const out = new PyDict();
  const keys: string[] = [];
  for (const k of a.keys) keys.push(k);
  for (const k of b.keys) if (!a.has(k)) keys.push(k);
  for (const m of keys) {
    const ra = dictOrEmpty(a.get(m));
    const rb = dictOrEmpty(b.get(m));
    if (!truthy(a.get(m))) {
      out.set(m, shallowCopy(rb));
      continue;
    }
    if (!truthy(b.get(m))) {
      out.set(m, shallowCopy(ra));
      continue;
    }
    const ka: [number, number] = [intOr0(ra.get("n")), floatGet0(ra, "ts")];
    const kb: [number, number] = [intOr0(rb.get("n")), floatGet0(rb, "ts")];
    const merged = shallowCopy(tupleGe(kb, ka) ? rb : ra);
    const ba = dictOrEmpty(ra.get("buckets"));
    const bb = dictOrEmpty(rb.get("buckets"));
    const buckets = new PyDict();
    const bks: string[] = [];
    for (const k of ba.keys) bks.push(k);
    for (const k of bb.keys) if (!ba.has(k)) bks.push(k);
    for (const bk of bks) {
      const x = dictOrEmpty(ba.get(bk));
      const y = dictOrEmpty(bb.get(bk));
      if (!truthy(ba.get(bk))) {
        buckets.set(bk, shallowCopy(y));
        continue;
      }
      if (!truthy(bb.get(bk))) {
        buckets.set(bk, shallowCopy(x));
        continue;
      }
      const kx: [number, number] = [intOr0(x.get("n")), floatGet0(x, "ts")];
      const ky: [number, number] = [intOr0(y.get("n")), floatGet0(y, "ts")];
      buckets.set(bk, shallowCopy(tupleGe(ky, kx) ? y : x));
    }
    merged.set("buckets", buckets);
    out.set(m, merged);
  }
  return out;
}

/** Python 元组比较 `y >= x`（逐元素；元素相等才看下一项） */
function tupleGe(y: [number, number], x: [number, number]): boolean {
  for (let i = 0; i < 2; i++) {
    if (y[i] !== x[i]) return y[i] > x[i];
  }
  return true;
}

/** Python _view_from(stats, model, bucket) */
function viewFrom(stats: PyDict, model: string, bucket: number | null): PyDict {
  const st = dictOrEmpty(stats.get(model));
  if (bucket === null) return st;
  const bk = dictOrEmpty(st.get("buckets"));
  return dictOrEmpty(bk.get(String(bucket)));
}

// ── SpeedRegistry ────────────────────────────────────────────────────────

export class SpeedRegistry {
  readonly path: string;
  minSamples: number;
  explore: number;
  successFloor: number;
  /** ⭐ 工具调用率门槛（默认 0 = 关闭 ⇒ 行为不变） */
  toolFloor: number;
  stats: PyDict;
  private readonly io: SpeedIo;

  constructor(
    io: SpeedIo,
    path: string | null = null,
    minSamples: number = DEFAULT_MIN_SAMPLES,
    explore: number = DEFAULT_EXPLORE,
    successFloor: number = DEFAULT_SUCCESS_FLOOR,
    toolFloor: number = 0.0,
  ) {
    this.io = io;
    // ⚠️ Python `path or default_path()` ⇒ 空串也走缺省
    this.path = truthy(path as unknown as PyVal) ? (path as string) : defaultPath(io.env);
    this.minSamples = Math.trunc(minSamples);
    this.explore = explore;
    this.successFloor = successFloor;
    this.toolFloor = toolFloor;
    this.stats = readDisk(this.path);
  }

  /** Python record(model, seconds, ok=True, tool_ok=None, prompt_chars=0) */
  record(
    model: SV,
    seconds: SV,
    ok: SV = true,
    toolOk: SV = null,
    promptChars: SV = 0,
  ): void {
    const m = pyStrip(strOf(truthy(model) ? model : ""));
    if (m === "") return;
    let s: number;
    try {
      s = floatOf(seconds);
    } catch {
      return;
    }
    let tk: boolean;
    if (toolOk === null || toolOk === undefined) tk = truthy(ok);
    else tk = truthy(toolOk);
    const b = bucketOf(promptChars);

    // ⚠️⚠️ Python 用的是 setdefault / st["buckets"]（**直接取原对象就地改**），
    //    不是 `x or {}` ⇒ 空 dict 也必须拿原对象，否则桶统计会写到一个临时 dict 上丢掉
    //    （2026-12-06 冒烟抓到的真 bug）
    let st: PyDict;
    if (this.stats.has(m)) {
      const v0 = this.stats.get(m);
      if (!(v0 instanceof PyDict)) throw new PyNamedError("AttributeError", "object has no attribute 'get'");
      st = v0;
    } else {
      st = newStats();
      this.stats.set(m, st);
    }
    // ⚠️⚠️ 顺序必须逐字照搬 Python（2026-12-06 对拍抓到的真 bug）：
    //   ① setdefault("buckets", {})  ② _apply(st)  ③ st["buckets"].setdefault(...)  ④ _apply(bk)
    //   ⇒ buckets 不是 dict 时，**全局统计已经被改过**才抛；先校验再 apply 就错了
    if (!st.has("buckets")) st.set("buckets", new PyDict());
    apply(st, s, truthy(ok), tk, this.io.now);
    const v1 = st.get("buckets");
    if (!(v1 instanceof PyDict)) {
      throw new PyNamedError("AttributeError", "object has no attribute 'setdefault'");
    }
    const bkRoot = v1;
    let bk: PyDict;
    if (bkRoot.has(String(b))) {
      const v2 = bkRoot.get(String(b));
      if (!(v2 instanceof PyDict)) throw new PyNamedError("AttributeError", "object has no attribute 'get'");
      bk = v2;
    } else {
      bk = newStats();
      bkRoot.set(String(b), bk);
    }
    apply(bk, s, truthy(ok), tk, this.io.now);
    this.save();
  }

  /** Python snapshot()：**浅**拷贝（buckets 共享引用） */
  snapshot(): PyDict {
    const out = new PyDict();
    for (const k of this.stats.keys) {
      const v = this.stats.get(k);
      out.set(k, v instanceof PyDict ? shallowCopy(v) : v);
    }
    return out;
  }

  /** Python bucket_stats()（诊断用） */
  bucketStats(): PyDict {
    const out = new PyDict();
    for (const m of this.stats.keys) {
      const st = dictOrEmpty(this.stats.get(m));
      const bk = dictOrEmpty(st.get("buckets"));
      const o = new PyDict();
      for (const k of bk.keys) {
        const v = bk.get(k);
        o.set(String(k), v instanceof PyDict ? shallowCopy(v) : v);
      }
      out.set(m, o);
    }
    return out;
  }

  /** Python rank(codes, static_order, prompt_chars=None) ⇒ 排好序的候选 */
  rank(codes: SV[], staticOrder: SV[], promptChars: SV = null): string[] {
    const cands: string[] = [];
    for (const m0 of [...staticOrder, ...codes]) {
      const m = pyStrip(pyStr(truthy(m0) ? m0 : ""));
      if (m !== "" && codes.includes(m as PyVal) && !cands.includes(m)) cands.push(m);
    }
    if (cands.length === 0) return cands;
    const bucket = promptChars === null || promptChars === undefined ? null : bucketOf(promptChars);
    const stats = this.snapshot();
    const measured: string[] = [];
    for (const m of cands) {
      const st = dictOrEmpty(stats.get(m));
      let n: number;
      if (bucket === null) {
        n = intOr0(st.get("n"));
      } else {
        const bk = dictOrEmpty(st.get("buckets"));
        n = intOr0(dictOrEmpty(bk.get(String(bucket))).get("n"));
      }
      if (n >= this.minSamples) measured.push(m);
    }
    // ⭐ 该档没实测 ⇒ 静态先验
    if (measured.length === 0) return cands;

    const score = (m: string): [number, number, SV, string] => {
      const st = viewFrom(stats, m, bucket);
      // ⚠️⚠️ Python 全是**算术**，不是 int()/float()：
      //   `max(1, st.get("n", 0))` / `st.get("ok", 0) / n` / `st.get("tool_ok", 0) / n`
      //   ⇒ 字段是 null / 数字串 / 其它类型时 Python 抛 **TypeError**。
      //   2026-12-06 对拍抓到的 4 处分歧：TS 原来把 null 当 0、把数字串 float() 掉。
      //   ⚠️ `.get(k)` 分不出「键不存在」与「键是 null」⇒ 必须用 `has(k)`。
      const n = pyMax1((st.has("n") ? st.get("n") : 0) as SV);
      const rate = pyDiv((st.has("ok") ? st.get("ok") : 0) as SV, n);
      const good = rate >= this.successFloor;
      const trate = pyDiv((st.has("tool_ok") ? st.get("tool_ok") : 0) as SV, n);
      const tbad = (this.toolFloor > 0 && trate < this.toolFloor) ? 1 : 0;
      // ⚠️ 第三项是**原始值**（不转换）⇒ 只有元组比较走到这一项时才会抛；
      //    单候选 sort 不比较 ⇒ 不抛（rank_ema_null_single 钉住这一点）
      return [good ? 0 : 1, tbad, (st.has("ema") ? st.get("ema") : 0.0) as SV, m];
    };

    const scored = measured.map((m, i) => ({ m, i, s: score(m) }));
    scored.sort((x, y) => {
      // ⚠️⚠️ Python 元组 `<`：**先用 `==` 找第一个不等的下标，再对那一对做 `<`**。
      //   · NaN：`nan == 1.0` 为假 ⇒ 落到 `<`，而 `nan < 1.0` 也为假 ⇒ 双向都「不小于」
      //     ⇒ 稳定排序下保持原序（⚠️ 不是「落到下一项」——旧注释是错的）
      //   · 不可比类型（None vs float、str vs int）⇒ **TypeError**
      for (let k = 0; k < 3; k++) {
        const a = x.s[k] as SV, b = y.s[k] as SV;
        if (pyEq(a, b)) continue;
        return pyLt(a, b) ? -1 : 1;
      }
      const c = pyCmp(x.s[3], y.s[3]);
      return c !== 0 ? c : x.i - y.i;
    });
    const sorted = scored.map((x) => x.m);
    const rest = cands.filter((m) => !sorted.includes(m));
    return [...sorted, ...rest];
  }

  /** Python pick(codes, static_order, prompt_chars=None, tool_floor=None) */
  pick(
    codes: SV[],
    staticOrder: SV[],
    promptChars: SV = null,
    toolFloor: SV = null,
  ): string {
    if (toolFloor !== null && toolFloor !== undefined) this.toolFloor = floatOf(toolFloor);
    const ranked = this.rank(codes, staticOrder, promptChars);
    if (ranked.length === 0) return "";
    if (ranked.length === 1 || this.explore <= 0) return ranked[0];
    const bucket = promptChars === null || promptChars === undefined ? null : bucketOf(promptChars);
    const stats = this.snapshot();
    const measured: string[] = [];
    for (const m of ranked) {
      const st = viewFrom(stats, m, bucket);
      if (intOr0(st.get("n")) >= this.minSamples) measured.push(m);
    }
    // ⭐ 冷启动：确定、不探索
    if (measured.length === 0) return ranked[0];
    if (this.io.random() < this.explore) {
      // ⭐⭐ 探索优先挑「没测过的」；没有未实测的就**不探索**
      const mset = new Set(measured);
      const unknown = ranked.filter((m) => !mset.has(m));
      if (unknown.length > 0) {
        const idx = this.io.randint(0, Math.min(2, unknown.length - 1));
        return unknown[idx];
      }
      return ranked[0];
    }
    return ranked[0];
  }

  /** Python save()：先读盘再按 (n, ts) 合并 ⇒ 计数只增不减 */
  save(): void {
    try {
      const dir = dirname(this.path);
      mkdirSync(dir === "" ? "." : dir, { recursive: true });
      const disk = readDisk(this.path);
      const merged = merge(disk, this.snapshot());
      const tmp = this.path + ".tmp";
      const out = new PyDict();
      out.set("saved_at", numFloat(this.io.now()));
      out.set("stats", merged);
      writeFileSync(tmp, pyDumpIndent(out, 2), "utf8");
      renameSync(tmp, this.path);
      this.stats = merged;
    } catch {
      /* Python: except Exception: pass */
    }
  }
}

/** Python enabled()：开关（默认**关** ⇒ 未经 A/B 不上生产） */
export function enabled(env: Record<string, string | undefined>): boolean {
  const v = env["POLYMAS_AUTO_SPEED"];
  const s = pyStrip(v === undefined || v === null ? "" : String(v));
  return s !== "" && s !== "0";
}

/**
 * Python 模块级 pick(...)：开关关 ⇒ 纯静态表 = 旧行为。
 *
 * ⚠️ Python 用进程级单例 REGISTRY；TS 侧由调用方显式传进来（构造需要 io）。
 */
export function pickWith(
  reg: SpeedRegistry,
  env: Record<string, string | undefined>,
  codes: SV[],
  staticOrder: SV[],
  promptChars: SV = null,
  toolFloor: SV = null,
): string {
  if (!enabled(env)) {
    for (const m of staticOrder) {
      if (codes.includes(m)) return pyStr(m);
    }
    return codes.length > 0 ? pyStr(codes[0]) : "";
  }
  return reg.pick(codes, staticOrder, promptChars, toolFloor);
}
