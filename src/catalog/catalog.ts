// catalog.ts —— 自动探测课程与上游模型，生成**跨学期稳定**的别名
//
// 逐字照搬 polymas_catalog.py（564 行）。⭐ 三个设计要点（照搬自 Python 源注释）：
//   ① 课程 id 必须跨学期稳定 ⇒ 先剥学期前后缀，再派生 id
//   ② 别名要可读 ⇒ 拼音首字母（GB2312 区位码二分，零第三方依赖）
//   ③ 模型短名要先保旧名 ⇒ PREFERRED_MODEL_SHORT 锁定 glm / qwen / doubao
//
// ⚠️ 与 Python 语义的**已知差异**（都在本模块内本地处理，不动已验证的 pyjson/pystr）：
//   · 正则：Python \s 含 \x1c-\x1f / \x85（用 PY_S_CLASS）；\d 是 Unicode Nd（用 \p{Nd}）；
//     `.` 只排除 \n（用 [^\n]）；`$` 还匹配结尾换行之前（用 (?=\n?$)）
//   · str.strip(chars) / lstrip(chars) 按**字符集合**剥，不是 trim()
//   · str.isdigit() ⊃ isdecimal()（多 128 个非 Nd 码点，见 DIGIT_EXTRA）
//   · 布尔：NaN / ±Infinity 都是 truthy（pystr.pyTruthy 对 NaN 返回 false ⇒ 本地覆盖）
//
// ⚠️ 2026-12-06 复核：Python `str.lower()` **也**走 Final_Sigma 上下文规则
//    （"ΑΣ".lower() == "ας"），与 JS toLowerCase() 一致 ⇒ 直接用 pyjson.pyLower，
//    **不需要**「逐码点小写」的本地覆盖（那条前提是错的）。
import { createHash } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { homedir } from "node:os";
import {
  PyDict, PyNum, PY_S_CLASS, pyCmp, pyLoads, pyLower, pyStrip, type PyVal,
} from "../protocol/pyjson.ts";
import { encodeUtf8Strict, pyFloatRepr } from "../openai/pydump.ts";
import { pyStr } from "../prompt/pystr.ts";
import { gbCode } from "./gb2312.ts";

// ── 入参类型与 Python 语义辅助 ──────────────────────────────────────

/** catalog 模块的入参：PyVal 或 JS number（判据 / 网关两边都会传） */
export type SV = PyVal | number | undefined;

/** 带 Python 异常类名的错误（判据要逐字比「抛不抛 + 类名」） */
export class CatalogPyError extends Error {
  readonly pyName: string;
  constructor(pyName: string, message: string) {
    super(message);
    this.pyName = pyName;
  }
}

/**
 * Python bool(v)。
 * ⚠️ 不直接用 pystr.pyTruthy：它对 **NaN 返回 false**，而 Python bool(float("nan")) 是 True。
 *    pystr.ts 属阶段 2 已验证代码 ⇒ 这里本地覆盖（已记入 docs/TS侧待修清单）。
 */
export function truthy(v: SV): boolean {
  if (v === null || v === undefined) return false;
  if (v === true) return true;
  if (v === false) return false;
  if (typeof v === "number") return v !== 0;
  if (typeof v === "string") return v.length > 0;
  if (v instanceof PyNum) {
    if (!v.isFloat) return v.raw !== "0" && v.raw !== "-0";
    // ⚠️ NaN / ±Infinity 都是 truthy（Python）；只有 0.0 / -0.0 是 falsy
    return Number(v.raw) !== 0;
  }
  if (Array.isArray(v)) return v.length > 0;
  if (v instanceof PyDict) return v.keys.length > 0;
  return false;
}

/** Python str(v) */
export function strOf(v: SV): string {
  if (v === null || v === undefined) return "None";
  let p: PyNum | null = null;
  if (typeof v === "number") {
    p = Number.isInteger(v) && Math.abs(v) <= Number.MAX_SAFE_INTEGER
      ? new PyNum(String(v))
      : new PyNum(pyFloatRepr(v));
  } else if (v instanceof PyNum) {
    p = v;
  }
  if (p !== null) {
    if (p.isFloat) {
      // ⚠️ Python str(float) 对 NaN / ±Infinity 是**小写** nan / inf / -inf，
      //    而 pyNumRepr / pyFloatRepr 给的是 NaN / Infinity（2026-12-06 对拍抓到）。
      //    pystr/pyjson 属已验证代码 ⇒ 这里本地覆盖（已记入 docs/TS侧待修清单）。
      const f = Number(p.raw);
      if (Number.isNaN(f)) return "nan";
      if (f === Infinity) return "inf";
      if (f === -Infinity) return "-inf";
    }
    return pyStr(p);
  }
  return pyStr(v as PyVal);
}

/** Python `str(v or "")` */
export function strOr(v: SV): string {
  return truthy(v) ? strOf(v) : "";
}

/**
 * Python `x[0]`（x 已确认为真值）。
 * ⚠️ dict ⇒ `d[0]` 抛 **KeyError**（PyDict 的键都是字符串，int 0 永远取不到）；
 *    数字 / 布尔 ⇒ **TypeError**。TS 侧不能一律当「第一个元素」。
 */
function pyIndex0(v: SV): PyVal {
  if (Array.isArray(v)) return v[0] as PyVal;
  if (typeof v === "string") return Array.from(v)[0];
  if (v instanceof PyDict) throw new CatalogPyError("KeyError", "0");
  if (v === true || v === false) {
    throw new CatalogPyError("TypeError", "'bool' object is not subscriptable");
  }
  if (typeof v === "number" || v instanceof PyNum) {
    const isF = typeof v === "number" ? !Number.isInteger(v) : (v as PyNum).isFloat;
    throw new CatalogPyError(
      "TypeError",
      "'" + (isF ? "float" : "int") + "' object is not subscriptable",
    );
  }
  throw new CatalogPyError("TypeError", "'NoneType' object is not subscriptable");
}

/** Python `x or []` */
function pyOrEmpty(v: SV): SV {
  return truthy(v) ? v : [];
}

/** Python `for c in x`（x 已过 `or []`）⇒ 元素列表 */
export function pyIter(v: SV): PyVal[] {
  const x = pyOrEmpty(v);
  if (Array.isArray(x)) return x as PyVal[];
  if (x instanceof PyDict) return x.keys.slice();
  if (typeof x === "string") return Array.from(x);
  if (x === true || x === false) {
    throw new CatalogPyError("TypeError", "'bool' object is not iterable");
  }
  if (x instanceof PyNum) {
    throw new CatalogPyError(
      "TypeError",
      "'" + (x.isFloat ? "float" : "int") + "' object is not iterable",
    );
  }
  return [];
}

/**
 * Python `for c in x`（**没有** `or []` 兜底）⇒ 元素列表。
 * ⚠️ build_model_aliases / pick_model / pick_flagship 都不带兜底 ⇒
 *    None / 数字 / 布尔必须抛 **TypeError**（2026-12-06 对拍抓到的真 bug）。
 */
export function pyIterStrict(v: SV): PyVal[] {
  if (Array.isArray(v)) return v as PyVal[];
  if (v instanceof PyDict) return v.keys.slice();
  if (typeof v === "string") return Array.from(v);
  if (v === null || v === undefined) {
    throw new CatalogPyError("TypeError", "'NoneType' object is not iterable");
  }
  if (v === true || v === false) {
    throw new CatalogPyError("TypeError", "'bool' object is not iterable");
  }
  if (typeof v === "number" || v instanceof PyNum) {
    const isF = typeof v === "number" ? !Number.isInteger(v) : (v as PyNum).isFloat;
    throw new CatalogPyError(
      "TypeError",
      "'" + (isF ? "float" : "int") + "' object is not iterable",
    );
  }
  return [];
}

/** Python str.strip(chars)：字符**集合**（两端） */
function stripChars(s: string, chars: string): string {
  const set = new Set(Array.from(chars));
  const cps = Array.from(s);
  let i = 0;
  let j = cps.length;
  while (i < j && set.has(cps[i])) i++;
  while (j > i && set.has(cps[j - 1])) j--;
  return i === 0 && j === cps.length ? s : cps.slice(i, j).join("");
}

/** Python str.lstrip(chars) */
function lstripChars(s: string, chars: string): string {
  const set = new Set(Array.from(chars));
  const cps = Array.from(s);
  let i = 0;
  while (i < cps.length && set.has(cps[i])) i++;
  return i === 0 ? s : cps.slice(i).join("");
}

/** Python hashlib.sha1(s.encode("utf-8")).hexdigest()（孤立代理对 ⇒ UnicodeEncodeError） */
function sha1Hex(s: string): string {
  return createHash("sha1").update(encodeUtf8Strict(s)).digest("hex");
}

/** Python open(path, encoding="utf-8") 的 universal newlines：\r\n / \r ⇒ \n */
function pyUniversalNewlines(s: string): string {
  if (!s.includes("\r")) return s;
  return s.split("\r\n").join("\n").split("\r").join("\n");
}

/**
 * Python str.isdigit() 的**非 Nd** 码点（str.isdigit ⊃ isdecimal）。
 * 共 128 个码点 / 20 个区间（2026-12-06 实测导出）。
 */
const DIGIT_EXTRA: Array<[number, number]> = [
  [178, 179], [185, 185], [4969, 4977], [6618, 6618], [8304, 8304],
  [8308, 8313], [8320, 8329], [9312, 9320], [9332, 9340], [9352, 9360],
  [9450, 9450], [9461, 9469], [9471, 9471], [10102, 10110], [10112, 10120],
  [10122, 10130], [68160, 68163], [69216, 69224], [69714, 69722], [127232, 127242],
];
const ND_RE = new RegExp("\\p{Nd}", "u");

/** Python str.isdigit()：全部字符是 digit 且至少一个 */
export function pyIsDigit(s: string): boolean {
  if (s === "") return false;
  for (const ch of s) {
    if (ND_RE.test(ch)) continue;
    const cp = ch.codePointAt(0) as number;
    let hit = false;
    for (const [a, b] of DIGIT_EXTRA) {
      if (cp >= a && cp <= b) {
        hit = true;
        break;
      }
    }
    if (!hit) return false;
  }
  return true;
}

function pyIsAscii(s: string): boolean {
  for (let i = 0; i < s.length; i++) if (s.charCodeAt(i) >= 0x80) return false;
  return true;
}

function pyIsAlnumAscii(s: string): boolean {
  if (s.length === 0) return false;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    const ok = (c >= 0x30 && c <= 0x39) || (c >= 0x41 && c <= 0x5a) || (c >= 0x61 && c <= 0x7a);
    if (!ok) return false;
  }
  return true;
}

function asciiUpper(s: string): string {
  let out = "";
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    out += c >= 0x61 && c <= 0x7a ? String.fromCharCode(c - 32) : s[i];
  }
  return out;
}

// ── 拼音首字母（GB2312 一级汉字按拼音排序 ⇒ 区位码二分）──────────────
// ⚠️ 参照字**必须是一级字**（区位码 ≤ 8794）：二级字码值巨大 ⇒ 破坏排序 ⇒ 二分全错
//    （2026-12-01 实测踩过：「间」被算成 A）。
const FIRST_TABLE: Array<[string, string]> = [
  ["A", "阿"], ["B", "八"], ["C", "擦"], ["D", "搭"], ["E", "蛾"], ["F", "发"],
  ["G", "噶"], ["H", "哈"], ["J", "击"], ["K", "喀"], ["L", "垃"], ["M", "妈"],
  ["N", "拿"], ["O", "哦"], ["P", "啪"], ["Q", "期"], ["R", "然"], ["S", "撒"],
  ["T", "塌"], ["W", "挖"], ["X", "昔"], ["Y", "压"], ["Z", "匝"],
];

interface Bound {
  keys: number[];
  letters: string[];
}
let BOUND: Bound | null = null;

function bound(): Bound {
  if (BOUND !== null) return BOUND;
  const items: Array<[number, string]> = [];
  for (const [letter, ch] of FIRST_TABLE) {
    const c = gbCode(ch);
    // ⚠️ Python: `if _gb_code(c)` —— 0 也是假（本表里不会出现 0，但语义要一致）
    if (c) items.push([c, letter]);
  }
  // sorted((code, L))：先比区位码，再比字母（Python str 比较按码点）
  items.sort((a, b) => (a[0] !== b[0] ? a[0] - b[0] : pyCmp(a[1], b[1])));
  BOUND = { keys: items.map((x) => x[0]), letters: items.map((x) => x[1]) };
  return BOUND;
}

/** 单字的首字母（未知字 ⇒ 空串）。Python: pinyin_initial */
export function pinyinInitial(ch: string): string {
  if (pyIsAscii(ch)) return pyIsAlnumAscii(ch) ? asciiUpper(ch) : "";
  const c = gbCode(ch);
  if (c === null) return "";
  const b = bound();
  // bisect.bisect_right(keys, c) - 1
  let lo = 0;
  let hi = b.keys.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (b.keys[mid] <= c) lo = mid + 1;
    else hi = mid;
  }
  const i = lo - 1;
  return i >= 0 ? b.letters[i] : "";
}

/** Python: pinyin_initials */
export function pinyinInitials(s: string): string {
  let out = "";
  for (const ch of s) out += pinyinInitial(ch);
  return pyLower(out);
}

// ── 学期前后缀剥离 ────────────────────────────────────────────────
const S = PY_S_CLASS;
const S_INNER = PY_S_CLASS.slice(1, -1);
const ND = "\\p{Nd}";
const DOT = "[^\\n]";
const END = "(?=\\n?$)";
const FU = "[-－]";

/** 尾部：2026年秋冬学期 / 2026-2027-1 / 2026/2027 */
const TERM_TAIL: RegExp[] = [
  // \s*\d{4}\s*年\s一-鿿]*学期.*$
  new RegExp(
    S + "*" + ND + "{4}" + S + "*年[" + S_INNER + "\\u4e00-\\u9fff]*学期" + DOT + "*" + END,
    "gu",
  ),
  // \s*\d{4}-\d{4}-\d+.*$
  new RegExp(S + "*" + ND + "{4}-" + ND + "{4}-" + ND + "+" + DOT + "*" + END, "gu"),
  // \s*\d{4}/\d{4}.*$
  new RegExp(S + "*" + ND + "{4}/" + ND + "{4}" + DOT + "*" + END, "gu"),
];
/** 头部：26-27-1 / 26-27（1）/ 26-27 */
const TERM_HEAD: RegExp[] = [
  // ^\s*\d{2}-\d{2}\s*[（(]\s*\d+\s*[）)]\s*
  new RegExp(
    "^" + S + "*" + ND + "{2}-" + ND + "{2}" + S + "*[（(]" + S + "*" + ND + "+" +
      S + "*[）)]" + S + "*",
    "gu",
  ),
  // ^\s*\d{2}-\d{2}(-\d+)?\s*[-－]?\s*
  new RegExp(
    "^" + S + "*" + ND + "{2}-" + ND + "{2}(-" + ND + "+)?" + S + "*" + FU + "?" + S + "*",
    "gu",
  ),
  // ^\s*\d{2}\s*[-－]\s*\d{2}\s*
  new RegExp("^" + S + "*" + ND + "{2}" + S + "*" + FU + S + "*" + ND + "{2}" + S + "*", "gu"),
];

/** 剥掉课程名里的**学期前后缀** ⇒ 「跨学期稳定的课名」。Python: strip_term */
export function stripTerm(name: SV): string {
  const orig = strOr(name);
  let s = pyStrip(orig);
  for (const rx of TERM_TAIL) s = s.replace(rx, "");
  for (const rx of TERM_HEAD) s = s.replace(rx, "");
  // ⚠️ 只剥空白和连字符，**不能剥括号**（「高等数学I(理)」的括号要留着）
  const stripped = stripChars(s, " -－");
  return stripped !== "" ? stripped : pyStrip(orig);
}

/** 课程的**跨学期稳定**短键（拼音首字母）。Python: course_stable_key */
export function courseStableKey(name: SV): string {
  const base = stripTerm(name);
  let key = pinyinInitials(base);
  // 只剩 ASCII 数字/字母时直接用（英文课名）
  const asciiPart = base.replace(/[^A-Za-z0-9]+/g, "");
  if (asciiPart !== "" && key === "") key = pyLower(asciiPart);
  return key !== "" ? key : "c" + sha1Hex(base).slice(0, 6);
}

// ── 课程别名 ─────────────────────────────────────────────────────
/** 有 AI 学伴的课程类型（翻转课 spocCourse **没有** AI ⇒ 排除） */
export const AI_COURSE_TYPES: string[] = ["hikeAiCourse", "mapCourse"];

/** Python: _course_name */
function courseName(c: PyVal): string {
  if (c instanceof PyDict) {
    const a = c.get("courseName");
    if (truthy(a)) return strOf(a);
    const b = c.get("name");
    if (truthy(b)) return strOf(b);
    return "";
  }
  return truthy(c) ? strOf(c) : "";
}

export interface CourseItem {
  key: string;
  name: string;
  cid: string;
}

/**
 * ⇒ [{稳定键, 课程全名, courseId}]，**只含有 AI 学伴**的课。Python: _course_items
 * ⚠️ 这里是**唯一**的过滤点，别名表和索引表都从它派生 ⇒ 不会漂移。
 */
export function courseItems(courses: SV): CourseItem[] {
  const out: CourseItem[] = [];
  for (const c of pyIter(courses)) {
    if (!(c instanceof PyDict)) continue;
    const ct = c.get("courseType");
    const ctStr = truthy(ct) ? strOf(ct) : "";
    if (!AI_COURSE_TYPES.includes(ctStr)) continue;
    const name = courseName(c);
    if (name === "") continue;
    const cidV = c.get("courseId");
    const appV = c.get("appCode");
    const cid = truthy(cidV) ? strOf(cidV) : truthy(appV) ? strOf(appV) : "";
    out.push({ key: courseStableKey(name), name, cid });
  }
  return out;
}

/** 探测到的课程 ⇒ {稳定别名: 课程全名}。Python: build_course_aliases */
export function buildCourseAliases(courses: SV): PyDict {
  const out = new PyDict();
  const used = new Set<string>();
  const items = courseItems(courses);
  // 稳定键相同 ⇒ 用 courseId 哈希消歧（保证**跨学期不变**）
  const seen = new Map<string, number>();
  for (const it of items) seen.set(it.key, (seen.get(it.key) ?? 0) + 1);
  for (const it of items) {
    let alias = it.key;
    if ((seen.get(it.key) ?? 0) > 1) {
      const h = sha1Hex(it.cid !== "" ? it.cid : it.name).slice(0, 4);
      alias = it.key + "-" + h;
    }
    const base = alias;
    let i = 2;
    while (used.has(alias)) {
      alias = base + "-" + i;
      i++;
    }
    used.add(alias);
    out.set(alias, it.name);
  }
  return out;
}

/** 课程全名 ⇒ 稳定别名。Python: build_course_index（与别名表**同源**） */
export function buildCourseIndex(courses: SV): PyDict {
  const al = buildCourseAliases(courses);
  const out = new PyDict();
  for (const alias of al.keys) out.set(strOf(al.get(alias) as PyVal), alias);
  return out;
}

// ── 模型短名 ─────────────────────────────────────────────────────
/** ⭐ **锁定旧短名**（opencode 配置里已在用 ⇒ 不能变） */
export const PREFERRED_MODEL_SHORT: Array<[string, string]> = [
  ["glm-5.3", "glm"],
  ["qwen3.8-max", "qwen"],
  ["doubao-seed-2.1-pro", "doubao"],
];

/**
 * agent 场景的**模型优先级**（= `auto` 的冷启动先验，按实测延迟排）
 * ⚠️ 2026-12-02 晚重排：glm-5.3 实测最慢（EMA 234 秒）⇒ 垫底。
 * ⚠️ 短名别名不受影响（PREFERRED_MODEL_SHORT 单独锁）⇒ 改顺序不破坏旧配置。
 */
export const MODEL_PRIORITY: string[] = [
  "deepseek-v4.1-flash", "qwen3.8-flash", "qwen3.7-max",
  "doubao-seed-evolving", "Doubao-Seed-2.0-mini", "glm-5.3-flash",
  "Doubao-Seed-2.1-turbo", "Doubao-Seed-2.1-pro", "qwen3.8-max",
  "glm-5.3",
];

// ^([a-z]+)(.*)$ —— `.` 只排除 \n，`$` 还匹配结尾换行之前
const MODEL_FAM_RE = new RegExp("^([a-z]+)(" + DOT + "*)" + END, "u");
// v?\d+(\.\d+)? —— Python 用 re.fullmatch（JS 用 ^...$ 且不带 m）
const VER_RE = new RegExp("^v?" + ND + "+(\\." + ND + "+)?$", "u");

/** ⇒ [家族, 版本, 变体]。Python: _split_model_code */
export function splitModelCode(code: SV): [string, string, string] {
  const s = pyLower(strOr(code)).split("seed-").join("").split("_").join("-");
  const m = MODEL_FAM_RE.exec(s);
  if (m === null) return [s, "", ""];
  const fam = m[1];
  const rest = lstripChars(m[2], "-");
  if (rest === "") return [fam, "", ""];
  const di = rest.indexOf("-");
  const head = di < 0 ? rest : rest.slice(0, di);
  const tail = di < 0 ? "" : rest.slice(di + 1);
  if (VER_RE.test(head)) return [fam, lstripChars(head, "v"), tail];
  return [fam, "", rest];
}

/** 上游模型码 ⇒ {短名: 模型码}。Python: build_model_aliases */
export function buildModelAliases(modelCodes: SV): PyDict {
  const codes: string[] = [];
  // ⚠️ Python 是 `[str(c) for c in model_codes if c]` —— **没有** `or []` 兜底
  for (const c of pyIterStrict(modelCodes)) if (truthy(c)) codes.push(strOf(c));
  const lower = new Map<string, string>();
  for (const c of codes) lower.set(pyLower(c), c);
  const out = new PyDict();
  const used = new Set<string>();

  // ① 优先表先占坑
  for (const [codeLow, short] of PREFERRED_MODEL_SHORT) {
    const real = lower.get(codeLow);
    if (real !== undefined && real !== "" && !out.has(short)) {
      out.set(short, real);
      used.add(short);
    }
  }

  // ② 其余按家族聚合
  const prefPresent = new Set<string>();
  for (const [codeLow] of PREFERRED_MODEL_SHORT) if (lower.has(codeLow)) prefPresent.add(codeLow);
  const rest = codes.filter((c) => !prefPresent.has(pyLower(c)));
  const fams = new Map<string, string[]>();
  for (const c of rest) {
    const fam = splitModelCode(c)[0];
    const g = fams.get(fam);
    if (g === undefined) fams.set(fam, [c]);
    else g.push(c);
  }

  const alloc = (cand: string): string => {
    let alias = cand;
    let i = 2;
    while (used.has(alias)) {
      alias = cand + "-" + i;
      i++;
    }
    used.add(alias);
    return alias;
  };

  /** 按候选顺序取第一个没被占用的；全占 ⇒ 最后一个 + 序号 */
  const firstFree = (cands: string[]): string => {
    const free = cands.filter((c) => !used.has(c));
    if (free.length > 0) return alloc(free[0]);
    return alloc(cands[cands.length - 1]);
  };

  for (const [fam, group] of fams) {
    if (group.length === 1) {
      const c = group[0];
      const [, ver, vari] = splitModelCode(c);
      // ⚠️ 家族名可能被优先表占了（如 `glm`）⇒ 退回「家族+变体」
      const cands: string[] = [fam];
      if (vari !== "" && !pyIsDigit(vari)) cands.push(fam + "-" + vari);
      if (ver !== "") {
        cands.push(fam + "-" + ver.split(".").join("") + (vari !== "" ? "-" + vari : ""));
      }
      out.set(firstFree(cands), c);
      continue;
    }
    for (const c of group) {
      const [, ver, vari] = splitModelCode(c);
      let cand = vari !== "" && !pyIsDigit(vari) ? fam + "-" + vari : fam;
      if (used.has(cand)) {
        cand = fam + "-" + ver.split(".").join("") + (vari !== "" ? "-" + vari : "");
      }
      out.set(alloc(cand), c);
    }
  }
  return out;
}

/**
 * 探测结果 ⇒ **合并别名表** {别名: 目标}。Python: build_combined_aliases
 * ⚠️ **只有课代表课（hikeAiCourse）才有组合别名**：图谱课的 Dify workflow 固定模型 ⇒ 切不动。
 */
export function buildCombinedAliases(courses: SV, modelCodes: SV): PyDict {
  const out = new PyDict();
  const index = buildCourseIndex(courses);
  const mal = buildModelAliases(modelCodes);

  // ① 课程别名（Python: for name, alias in index.items(): out.setdefault(alias, name)）
  for (const name of index.keys) {
    const alias = strOf(index.get(name) as PyVal);
    if (!out.has(alias)) out.set(alias, name);
  }
  // ② 裸模型短名
  for (const short of mal.keys) {
    if (!out.has(short)) out.set(short, strOf(mal.get(short) as PyVal));
  }
  // ③ 组合别名（课代表课 × 上游模型）
  for (const c of pyIter(courses)) {
    if (!(c instanceof PyDict)) continue;
    const ct = c.get("courseType");
    const ctStr = truthy(ct) ? strOf(ct) : "";
    if (ctStr !== "hikeAiCourse") continue;
    const name = courseName(c);
    // ⚠️ PyDict.get 的缺键返回值与 null 撞车 ⇒ 必须用 has() 区分
    //    （2026-12-06 对拍抓到：空课程名 ⇒ get("") 被当成 "None" ⇒ 凭空造出 "None-glm"）
    if (!index.has(name)) continue;
    const calias = strOf(index.get(name) as PyVal);
    if (calias === "") continue;
    for (const short of mal.keys) {
      const key = calias + "-" + short;
      if (!out.has(key)) out.set(key, name + "/" + strOf(mal.get(short) as PyVal));
    }
  }
  return out;
}

// ── 档位（聪明档 / 快档）───────────────────────────────────────────
/** ⭐ 显式清单（2026-12-03 用户给的事实；名字里的 max/pro/flash 不代表智能水平） */
export const DEFAULT_SMART_MODELS: string[] = ["glm-5.3", "deepseek-v4.1-flash"];
export const DEFAULT_FAST_MODELS: string[] = [];
/** 档位文件的环境变量（默认在 XDG 配置目录） */
export const TIER_FILE_ENV = "POLYMAS_TIER_FILE";
/** **旗舰模型**（质量最高）⇒ 知识问答泳道优先选它 */
export const FLAGSHIP_MODELS: string[] = ["glm-5.3"];

export interface TierCache {
  mtime: number;
  smart: string[] | null;
  fast: string[] | null;
  /**
   * load_tiers 吞掉的异常**次数**（TS 侧专属，Python 没有）。
   * ⚠️ Python 是 `except Exception: pass`（**静默**）⇒ 行为照搬，但必须留痕：
   *    纪律③「静默失败不许静默」。挂在缓存上（而不是模块级）⇒ 缓存命中不会把它清掉，
   *    判据才能断言「坏档位文件确实被吞过」。
   */
  swallowed: number;
  lastError: unknown;
}

/** Python 的模块级 _TIER_CACHE 初值 */
export function newTierCache(): TierCache {
  return { mtime: 0.0, smart: null, fast: null, swallowed: 0, lastError: null };
}

export interface CatalogIo {
  getmtime(path: string): number;
  /** 严格 UTF-8 解码（非法字节抛错 ⇒ 对应 Python 的 UnicodeDecodeError） */
  readText(path: string): string;
}

/**
 * 严格 UTF-8 解码（非法字节抛错 ⇒ 对应 Python 的 UnicodeDecodeError）。
 * ⚠️ ignoreBOM: true —— TextDecoder 默认会**吞掉** BOM，而 Python open(encoding="utf-8")
 *    会保留 U+FEFF ⇒ json.load 抛 JSONDecodeError。两边必须一致 ⇒ 不许吞。
 * ⭐ 抽成共用函数：判据的虚拟文件系统与生产读盘走**同一条**解码路径（避免判据盲区）。
 */
export function decodeUtf8Strict(bytes: Uint8Array): string {
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
}

export function realCatalogIo(): CatalogIo {
  return {
    // ⚠️ Python os.path.getmtime 返回**秒**；Node statSync().mtimeMs 是**毫秒**
    //    ⇒ 必须除 1000（2026-12-06 端到端真实文件系统用例抓到的真 bug）。
    getmtime: (p) => statSync(p).mtimeMs / 1000,
    readText: (p) => decodeUtf8Strict(readFileSync(p)),
  };
}

/** Python: tier_file_path（os.path.expanduser("~/.config/polymas-openai/model_tiers.json")） */
export function tierFilePath(env: Record<string, string | undefined>): string {
  const raw = env[TIER_FILE_ENV];
  const t = pyStrip(raw === undefined || raw === null ? "" : raw);
  if (t !== "") return t;
  // ⚠️ Python os.path.expanduser：**HOME 存在就用它**（哪怕是空串），否则查 pwd
  const h = env["HOME"] !== undefined && env["HOME"] !== null
    ? (env["HOME"] as string)
    : homedir();
  return h + "/.config/polymas-openai/model_tiers.json";
}

/** ⇒ [聪明档, 快档]；优先读档位文件（改了即时生效），否则用内置默认。Python: load_tiers */
export function loadTiers(
  cache: TierCache,
  env: Record<string, string | undefined>,
  io: CatalogIo,
): [string[], string[]] {
  const path = tierFilePath(env);
  let mtime: number;
  try {
    mtime = io.getmtime(path);
  } catch (e) {
    cache.mtime = 0.0;
    cache.smart = DEFAULT_SMART_MODELS.slice();
    cache.fast = DEFAULT_FAST_MODELS.slice();
    return [DEFAULT_SMART_MODELS.slice(), DEFAULT_FAST_MODELS.slice()];
  }
  if (cache.mtime !== mtime || cache.smart === null) {
    let smart = DEFAULT_SMART_MODELS.slice();
    let fast = DEFAULT_FAST_MODELS.slice();
    try {
      const text = pyUniversalNewlines(io.readText(path));
      const lr = pyLoads(text);
      if (!lr.ok) throw new CatalogPyError("JSONDecodeError", "档位文件不是合法 JSON");
      const j = lr.value;
      if (j instanceof PyDict) {
        const sj = j.get("smart");
        if (Array.isArray(sj)) smart = sj.map((x) => strOf(x));
        const fj = j.get("fast");
        if (Array.isArray(fj)) fast = fj.map((x) => strOf(x));
      }
    } catch (e) {
      // ⚠️ 照搬 Python 的 `except Exception: pass`（行为一致），但留痕见 cache.swallowed
      cache.swallowed += 1;
      cache.lastError = e;
    }
    cache.mtime = mtime;
    cache.smart = smart;
    cache.fast = fast;
  }
  // Python: list(_TIER_CACHE["smart"] or [])
  return [(cache.smart ?? []).slice(), (cache.fast ?? []).slice()];
}

/** ⇒ 这个模型属于哪一档："smart" 或 "fast"。Python: model_tier */
export function modelTier(
  code: SV,
  cache: TierCache,
  env: Record<string, string | undefined>,
  io: CatalogIo,
): string {
  const c = pyStrip(strOr(code));
  if (c === "") return "fast";
  const [smart, fast] = loadTiers(cache, env, io);
  if (smart.includes(c)) return "smart";
  if (fast.includes(c)) return "fast";
  // 未知模型 ⇒ 保守算快档（聪明档只放**已确认**的）
  return "fast";
}

/** ⇒ [聪明档列表, 快档列表]（保持传入顺序）。Python: split_by_tier */
export function splitByTier(
  codes: SV,
  cache: TierCache,
  env: Record<string, string | undefined>,
  io: CatalogIo,
): [PyVal[], PyVal[]] {
  const smart: PyVal[] = [];
  const fast: PyVal[] = [];
  for (const c of pyIter(codes)) {
    (modelTier(c, cache, env, io) === "smart" ? smart : fast).push(c);
  }
  return [smart, fast];
}

/** 按**优先级表**挑一个模型码（表里没有的 ⇒ 用探测到的第一个）。Python: pick_model */
export function pickModel(modelCodes: SV, priority?: SV): PyVal {
  const pri: SV = priority === undefined || priority === null
    ? (MODEL_PRIORITY as PyVal[])
    : priority;
  const lower = new PyDict();
  // ⚠️ 两处都没有 `or []` 兜底
  for (const c of pyIterStrict(modelCodes)) lower.set(pyLower(strOf(c)), c);
  for (const p of pyIterStrict(pri)) {
    const hit = lower.get(pyLower(strOf(p)));
    if (truthy(hit)) return hit as PyVal;
  }
  // Python: `str(model_codes[0]) if model_codes else ""`
  if (!truthy(modelCodes)) return "";
  return strOf(pyIndex0(modelCodes));
}

/** 候选里有没有**旗舰**（质量最高）⇒ 有就返回它。Python: pick_flagship */
export function pickFlagship(modelCodes: SV): PyVal {
  const lower = new PyDict();
  // ⚠️ 没有 `or []` 兜底
  for (const c of pyIterStrict(modelCodes)) lower.set(pyLower(strOf(c)), c);
  for (const f of FLAGSHIP_MODELS) {
    const hit = lower.get(pyLower(f));
    if (truthy(hit)) return hit as PyVal;
  }
  return "";
}
