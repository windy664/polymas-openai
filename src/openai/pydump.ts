// pydump.ts —— 与 Python `json.dumps(obj, ensure_ascii=False)` **逐字节等价**的序列化器
//
// ⭐⭐ 为什么不能直接用 JSON.stringify：
//   1. 分隔符：Python 是 `", "` / `": "`（带空格），JS 没有空格
//   2. 数字：Python int 任意精度、float 用 repr（1e+16 / 1e-05 / 1234567890123456.0），
//      JS 的 Number.prototype.toString 规则完全不同
//   3. 键序：Python dict 是插入序；JS 对象会把「整数样式键」提前 ⇒ 必须用 PyDict
//   4. 转义：Python 只转义 " \\ 与 < 0x20（\b \f \n \r \t 短形式，其余 \\uXXXX **小写**），
//      0x7f 与非 ASCII **原样**；**孤立代理对也原样**（见下）
//
// ⚠️⚠️ 最大的坑（2026-12-05 实测）：**孤立代理对不转义**。
//   Python: json.dumps("\ud800", ensure_ascii=False) == '"\ud800"'（原样），
//   但紧接着的 `.encode()` 会抛 UnicodeEncodeError ⇒ **帧根本产不出来**。
//   ⇒ 所以本模块分两层：pyDump() 只管「拼字符串」（与 Python 的 str 结果逐字相同），
//     encodeUtf8Strict() 复刻 `.encode()` 的**失败行为**（含逐字相同的报错文案）。
//   ⇒ 判据必须断言「两边都抛、且报错文案逐字相同」，而不是断言 \\udXXX 转义。
//
// ⚠️ 数字：PyNum 走本模块自己的 repr（不引用 pyjson.pyNumRepr，避免两处漂移；
//   判据里另有一条「pydump == pyjson」的一致性交叉检查）。
import { PyDict, PyNum } from "../protocol/pyjson.ts";

/** Python `.encode()` 失败（等价于 UnicodeEncodeError） */
export class PyEncodeError extends Error {
  /** 判据要逐字比对 `类型: 文案` */
  readonly pyName = "UnicodeEncodeError";
}

export function isPyEncodeError(e: unknown): e is PyEncodeError {
  return e instanceof PyEncodeError;
}

/** Python json 的字符串转义：只转义 " \\ 与 < 0x20；0x7f / 非 ASCII / 孤立代理对原样 */
export function pyQuoteStr(s: string): string {
  let out = '"';
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c === 0x22) out += '\\"';
    else if (c === 0x5c) out += "\\\\";
    else if (c === 0x08) out += "\\b";
    else if (c === 0x0c) out += "\\f";
    else if (c === 0x0a) out += "\\n";
    else if (c === 0x0d) out += "\\r";
    else if (c === 0x09) out += "\\t";
    // ⚠️ 小写十六进制、4 位补零（Python: \\u000b 而不是 \\u000B）
    else if (c < 0x20) out += "\\u" + c.toString(16).padStart(4, "0");
    else out += s[i];
  }
  return out + '"';
}

/** Python repr(float)：最短往返数字；decpt <= -4 或 decpt > 16 用指数（指数至少两位） */
export function pyFloatRepr(f: number): string {
  if (Number.isNaN(f)) return "NaN";
  if (f === Infinity) return "Infinity";
  if (f === -Infinity) return "-Infinity";
  const neg = f < 0 || Object.is(f, -0);
  const m = Math.abs(f).toExponential(); // 最短往返数字
  const mm = /^(\d)(?:\.(\d+))?e([-+]\d+)$/.exec(m);
  if (mm === null) throw new Error("pyFloatRepr: 无法解析 " + m);
  const digits = mm[1] + (mm[2] || "");
  const exp = parseInt(mm[3], 10);
  const decpt = exp + 1;
  let body: string;
  if (decpt <= -4 || decpt > 16) {
    const mant = digits.length > 1 ? digits[0] + "." + digits.slice(1) : digits[0];
    const ea = Math.abs(exp).toString().padStart(2, "0");
    body = mant + "e" + (exp < 0 ? "-" : "+") + ea;
  } else if (decpt <= 0) {
    body = "0." + "0".repeat(-decpt) + digits;
  } else if (decpt >= digits.length) {
    body = digits + "0".repeat(decpt - digits.length) + ".0";
  } else {
    body = digits.slice(0, decpt) + "." + digits.slice(decpt);
  }
  return (neg ? "-" : "") + body;
}

/** 可被 pyDump 序列化的值（PyVal 的超集：多收 JS number / bigint） */
export type DumpVal = null | boolean | string | number | bigint | PyNum | PyDict | DumpVal[];

/** Python json.dumps(v, ensure_ascii=False) */
export function pyDump(v: DumpVal): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return pyQuoteStr(v);
  if (typeof v === "bigint") return v.toString();
  if (typeof v === "number") {
    // ⚠️ -0 必须当 float（Python: json.dumps(-0.0) == "-0.0"）
    if (!Object.is(v, -0) && Number.isInteger(v) && Math.abs(v) <= Number.MAX_SAFE_INTEGER) {
      return v.toString();
    }
    return pyFloatRepr(v);
  }
  if (v instanceof PyNum) {
    if (!v.isFloat) return BigInt(v.raw).toString();
    return pyFloatRepr(Number(v.raw));
  }
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyQuoteStr(k) + ": " + pyDump(v.map.get(k) as DumpVal));
    return "{" + parts.join(", ") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => pyDump(x)).join(", ") + "]";
  throw new Error("pyDump: 未知类型");
}


/**
 * Python `json.dumps(v, ensure_ascii=False, indent=n)`。
 *
 * ⚠️ 与 pyDump 的差别**只有**分隔符与换行：
 *   · item_separator = ","（后面跟 "\n" + 缩进），key_separator 仍是 ": "
 *   · **空 dict / 空 list 仍然是 `{}` / `[]`**（Python 不给空容器换行）
 *   · 叶子值（标量）完全复用 pyDump
 */
export function pyDumpIndent(v: DumpVal, indent: number): string {
  return dumpIndent(v, indent, 0);
}

function dumpIndent(v: DumpVal, indent: number, depth: number): string {
  if (v instanceof PyDict) {
    if (v.keys.length === 0) return "{}";
    const pad = " ".repeat(indent * (depth + 1));
    const padEnd = " ".repeat(indent * depth);
    const parts: string[] = [];
    for (const k of v.keys) {
      parts.push(pad + pyQuoteStr(k) + ": " + dumpIndent(v.map.get(k) as DumpVal, indent, depth + 1));
    }
    return "{\n" + parts.join(",\n") + "\n" + padEnd + "}";
  }
  if (Array.isArray(v)) {
    if (v.length === 0) return "[]";
    const pad = " ".repeat(indent * (depth + 1));
    const padEnd = " ".repeat(indent * depth);
    const parts: string[] = [];
    for (const x of v) parts.push(pad + dumpIndent(x, indent, depth + 1));
    return "[\n" + parts.join(",\n") + "\n" + padEnd + "]";
  }
  return pyDump(v);
}
/** Python int(n)：显式要一个 int（截断向零） */
export function pyIntNum(n: number): number {
  return Math.trunc(n);
}

/** Python repr(单个字符)：孤立代理对 ⇒ '\udXXX' */
function pyReprChar(c: number): string {
  return "'\\u" + c.toString(16).padStart(4, "0") + "'";
}

/**
 * Python `s.encode()`（utf-8，strict）⇒ 遇到孤立代理对**抛**，
 * 报错文案与 Python 逐字相同：'utf-8' codec can't encode character '\ud800' in position N: surrogates not allowed
 * （N = 该字符在字符串里的**码点**下标）
 */
export function encodeUtf8Strict(s: string): Uint8Array {
  const n = s.length;
  let cp = 0;
  let i = 0;
  while (i < n) {
    const c = s.charCodeAt(i);
    const isHigh = c >= 0xd800 && c <= 0xdbff;
    const isLow = c >= 0xdc00 && c <= 0xdfff;
    if (isHigh) {
      const d = i + 1 < n ? s.charCodeAt(i + 1) : 0;
      if (d >= 0xdc00 && d <= 0xdfff) {
        i += 2;
        cp += 1;
        continue;
      }
    }
    if (isHigh || isLow) {
      // ⭐ Python 把**连续**的孤立代理合并成一个区间报错（复数 + position a-b）；
      //    单个才带 repr。判据 enc_two_lone 实测抓到过这个差异。
      const start = cp;
      let j = i;
      while (j < n) {
        const cj = s.charCodeAt(j);
        const hj = cj >= 0xd800 && cj <= 0xdbff;
        const lj = cj >= 0xdc00 && cj <= 0xdfff;
        if (hj) {
          const dj = j + 1 < n ? s.charCodeAt(j + 1) : 0;
          if (dj >= 0xdc00 && dj <= 0xdfff) break;
          j += 1;
          cp += 1;
          continue;
        }
        if (lj) {
          j += 1;
          cp += 1;
          continue;
        }
        break;
      }
      const end = cp - 1;
      if (end === start) {
        throw new PyEncodeError(
          "'utf-8' codec can't encode character " + pyReprChar(c) +
            " in position " + start + ": surrogates not allowed",
        );
      }
      throw new PyEncodeError(
        "'utf-8' codec can't encode characters in position " + start +
          "-" + end + ": surrogates not allowed",
      );
    }
    cp += 1;
    i += 1;
  }
  return new TextEncoder().encode(s);
}

/** Python len(s.encode("utf-8"))（strict：孤立代理对会抛） */
export function pyUtf8Len(s: string): number {
  return encodeUtf8Strict(s).length;
}
