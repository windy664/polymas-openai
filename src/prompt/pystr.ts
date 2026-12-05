// pystr.ts —— 提示词装配层额外需要的 Python 语义（**不重复造**：复用 protocol/pyjson.ts）
//
// ⚠️ 阶段 1 的 pyjson.ts 已提供：pyStrip / pyRstrip / pyLstrip / pyLen / pyLower /
//    pyCmp / pySorted / PyDict / PyNum / pyLoads / pyDumps / pyQuote / pyNumRepr /
//    PY_WS / PY_S_CLASS。这里只补提示词层新用到的：
//    · 代码点切片（Python s[:n] 数码点，JS slice 数码元）
//    · str() / repr()（enum 取值、tool_call_summary 的 arguments 可能不是字符串）
//    · str.split()（无参 ⇒ Unicode 空白切分 + 丢空串）
//    · str.rstrip(chars)（字符集合，不是空白）
//    · 真值判定（Python 的 0 / "" / [] / {} / None 全是 falsy）
//    · Python 正则的 \b（Unicode 词边界）与 $（结尾换行前也算）
import { PyDict, PyNum, type PyVal, PY_WS, pyNumRepr, pyQuote } from "../protocol/pyjson.ts";

const PY_WS_SET: Set<string> = new Set(Array.from(PY_WS));

/** Python len(str)：码点数 */
export function pyLen(s: string): number {
  let n = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) {
      const d = s.charCodeAt(i + 1);
      if (d >= 0xdc00 && d <= 0xdfff) i++;
    }
    n++;
  }
  return n;
}

export function pyStrip(s: string): string {
  let i = 0;
  let j = s.length;
  while (i < j && PY_WS_SET.has(s[i])) i++;
  while (j > i && PY_WS_SET.has(s[j - 1])) j--;
  return i === 0 && j === s.length ? s : s.slice(i, j);
}

export function pyLstrip(s: string): string {
  let i = 0;
  while (i < s.length && PY_WS_SET.has(s[i])) i++;
  return i === 0 ? s : s.slice(i);
}

export function pyRstrip(s: string): string {
  let j = s.length;
  while (j > 0 && PY_WS_SET.has(s[j - 1])) j--;
  return j === s.length ? s : s.slice(0, j);
}

/** Python str.rstrip(chars)：字符**集合** */
export function pyRstripChars(s: string, chars: string): string {
  const set = new Set(Array.from(chars));
  let j = s.length;
  while (j > 0 && set.has(s[j - 1])) j--;
  return j === s.length ? s : s.slice(0, j);
}

/** Python s[:n] / s[:end]（码点） */
export function pySlice(s: string, start: number, end?: number): string {
  if (start === 0 && end === undefined) return s;
  const cps = Array.from(s);
  const a = start < 0 ? Math.max(0, cps.length + start) : start;
  const b = end === undefined ? cps.length : end < 0 ? Math.max(0, cps.length + end) : end;
  if (b <= a) return "";
  return cps.slice(a, b).join("");
}

/** Python str.rfind(sub)：返回**码点**下标，找不到 -1 */
export function pyRfind(s: string, sub: string): number {
  const idx = s.lastIndexOf(sub);
  if (idx < 0) return -1;
  return pyLen(s.slice(0, idx));
}

/** Python s[-1]（最后一个码点）；空串返回 "" */
export function pyLastChar(s: string): string {
  if (!s) return "";
  const cps = Array.from(s);
  return cps[cps.length - 1];
}

/** Python str.split()：无参 ⇒ 按 Unicode 空白切分，丢空串 */
export function pySplitWs(s: string): string[] {
  const out: string[] = [];
  let cur = "";
  for (const ch of s) {
    if (PY_WS_SET.has(ch)) {
      if (cur) {
        out.push(cur);
        cur = "";
      }
    } else {
      cur += ch;
    }
  }
  if (cur) out.push(cur);
  return out;
}

/** Python bool(v)（对 json.loads 出来的值） */
export function pyTruthy(v: PyVal | undefined): boolean {
  if (v === null || v === undefined) return false;
  if (v === true) return true;
  if (v === false) return false;
  if (typeof v === "string") return v.length > 0;
  if (v instanceof PyNum) {
    if (!v.isFloat) return v.raw !== "0" && v.raw !== "-0";
    const f = Number(v.raw);
    return f !== 0 && !Number.isNaN(f);
  }
  if (Array.isArray(v)) return v.length > 0;
  if (v instanceof PyDict) return v.keys.length > 0;
  return false;
}

/** Python str.isprintable()（近似：\p{C} 与 \p{Z} 都不可打印，U+0020 除外） */
const NON_PRINTABLE_RE = /[\p{C}\p{Z}]/u;

function pyReprStr(s: string): string {
  const hasSingle = s.includes("'");
  const hasDouble = s.includes('"');
  const q = hasSingle && !hasDouble ? '"' : "'";
  let out = q;
  for (const ch of s) {
    const cp = ch.codePointAt(0) as number;
    if (ch === q) out += "\\" + q;
    else if (ch === "\\") out += "\\\\";
    else if (cp === 0x0a) out += "\\n";
    else if (cp === 0x0d) out += "\\r";
    else if (cp === 0x09) out += "\\t";
    else if (cp < 0x20 || cp === 0x7f) out += "\\x" + cp.toString(16).padStart(2, "0");
    else if (NON_PRINTABLE_RE.test(ch)) {
      if (cp < 0x100) out += "\\x" + cp.toString(16).padStart(2, "0");
      else if (cp < 0x10000) out += "\\u" + cp.toString(16).padStart(4, "0");
      else out += "\\U" + cp.toString(16).padStart(8, "0");
    } else out += ch;
  }
  return out + q;
}

/** Python repr(v)（对 json.loads 出来的值；str / list / dict） */
export function pyRepr(v: PyVal): string {
  if (v === null) return "None";
  if (v === true) return "True";
  if (v === false) return "False";
  if (typeof v === "string") return pyReprStr(v);
  if (v instanceof PyNum) return pyNumRepr(v);
  if (Array.isArray(v)) return "[" + v.map((x) => pyRepr(x)).join(", ") + "]";
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyReprStr(k) + ": " + pyRepr(v.map.get(k) as PyVal));
    return "{" + parts.join(", ") + "}";
  }
  return String(v);
}

/** Python str(v)：标量与 repr 相同，str 本身不加引号 */
export function pyStr(v: PyVal): string {
  if (typeof v === "string") return v;
  return pyRepr(v);
}

/** Python int(s)：严格（非法即抛，对应 Python 侧 import 期 ValueError） */
export function pyIntStrict(s: string): number {
  const t = pyStrip(s).replace(/_/g, "");
  if (!/^[+-]?\d+$/.test(t)) throw new Error("invalid literal for int(): " + JSON.stringify(s));
  return Number(t);
}

/** Python float(s) */
export function pyFloatStrict(s: string): number {
  const t = pyStrip(s).replace(/_/g, "");
  const low = t.toLowerCase();
  if (low === "inf" || low === "+inf" || low === "infinity" || low === "+infinity") return Infinity;
  if (low === "-inf" || low === "-infinity") return -Infinity;
  if (low === "nan" || low === "+nan" || low === "-nan") return NaN;
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(t)) {
    throw new Error("could not convert string to float: " + JSON.stringify(s));
  }
  return Number(t);
}

/**
 * Python 正则的 \b（**Unicode** 词边界）。
 * ⚠️ JS 的 \b 只认 [A-Za-z0-9_]：中文/全角字符在 JS 里是「非词」⇒
 *    "必须must" 在 JS 里 \b 命中、在 Python 里不命中（须 是 \w）。
 *    ⇒ 必须用 \p{L}\p{N}_ 显式复现。
 */
export const PY_WORD_CLASS = "[\\p{L}\\p{N}_]";

/** Python $（非 MULTILINE）：结尾**或**结尾换行之前 */
export const PY_DOLLAR = "(?=\\n?$)";

export { pyQuote };
