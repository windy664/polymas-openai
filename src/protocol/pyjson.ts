// pyjson.ts —— Python json / str 语义的**逐条移植**（协议解析层的地基）
//
// ⭐ 为什么不能直接用 JSON.parse / JSON.stringify：
//   1. 这个网关一半的工作是「救非法 JSON」⇒ 必须知道 Python json.loads **拒绝什么**
//      （裸控制字符 / 非法转义 / 尾逗号 / 单引号 / 前导零 / 多余数据 …）
//   2. args 字符串要**逐字**等于 Python 的 json.dumps(ensure_ascii=False)：
//      · 分隔符是 ", " / ": "（JS 是 "," / ":"）
//      · float 的 repr 规则不同（Python: 2.10→2.1、13e2→1300.0、1e16→1e+16）
//      · int 是任意精度（JS number 会丢精度）
//      · dict 键序 = 插入序（JS 对象会把「整数样式键」提前）
//   3. len() 数的是**码点**，JS .length 数的是 UTF-16 码元（候选排序会错）
//   4. str.strip() 的空白集合与 JS trim() 不同（Python 含 \x1c-\x1f、\x85，不含 \ufeff）

/** Python str.isspace() / re 的 \s 覆盖的字符（Unicode 空白） */
export const PY_WS =
  "\t\n\v\f\r \u001c\u001d\u001e\u001f\u0085\u00a0\u1680" +
  "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a" +
  "\u2028\u2029\u202f\u205f\u3000";

const PY_WS_SET: Set<string> = new Set(Array.from(PY_WS));

/** 供 RegExp 用的 Python \s 字符类（⚠️ 不能用 JS 的 \s：它含 \ufeff、缺 \x1c-\x1f 与 \x85） */
export const PY_S_CLASS =
  "[\\t\\n\\v\\f\\r \\u001c\\u001d\\u001e\\u001f\\u0085\\u00a0" +
  "\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]";

/** JSON 语法里的空白（Python json 只认这四个） */
const JSON_WS: Set<string> = new Set([" ", "\t", "\n", "\r"]);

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

/** Python len(str)：码点数（代理对算 1） */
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

/** Python str.lower()（Unicode 全量小写映射） */
export function pyLower(s: string): string {
  return s.toLowerCase();
}

/** Python 字符串比较：按码点，前缀更短者更小 */
export function pyCmp(a: string, b: string): number {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i) as number;
    const cb = b.codePointAt(j) as number;
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  const ra = a.length - i;
  const rb = b.length - j;
  if (ra === 0 && rb === 0) return 0;
  return ra === 0 ? -1 : 1;
}

/** Python sorted(strings) */
export function pySorted(list: string[]): string[] {
  return list.slice().sort(pyCmp);
}

// ── 值模型 ───────────────────────────────────────────────────────────────

/** Python dict：插入序 + 重复键「首次位置、末次值」 */
export class PyDict {
  keys: string[] = [];
  map: Map<string, PyVal> = new Map();

  set(k: string, v: PyVal): void {
    if (!this.map.has(k)) this.keys.push(k);
    this.map.set(k, v);
  }

  /** Python dict.get(k)：缺键与值为 null 都返回 None */
  get(k: string): PyVal {
    return this.map.has(k) ? (this.map.get(k) as PyVal) : null;
  }

  has(k: string): boolean {
    return this.map.has(k);
  }
}

/** Python int / float：保留原文，dump 时按 Python 规则重新格式化 */
export class PyNum {
  raw: string;
  isFloat: boolean;

  constructor(raw: string) {
    this.raw = raw;
    // Python：带小数点或指数 ⇒ float，否则 int
    this.isFloat = /[.eE]/.test(raw) || raw === "NaN" || raw === "Infinity" || raw === "-Infinity";
  }
}

export type PyVal = PyDict | PyVal[] | string | PyNum | boolean | null;

// ── json.loads ───────────────────────────────────────────────────────────

class PyJsonError extends Error {}

const NUMBER_RE = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?/y;
const HEX4_RE = /^[0-9a-fA-F]{4}$/;
/** Python 的 C 扫描器用递归实现，深层嵌套会 RecursionError ⇒ 被 except Exception 吞成「解析失败」 */
const MAX_DEPTH = 1000;

class Parser {
  s: string;
  i: number;
  depth: number;

  constructor(s: string) {
    this.s = s;
    this.i = 0;
    this.depth = 0;
  }

  fail(): never {
    throw new PyJsonError("invalid json");
  }

  ws(): void {
    while (this.i < this.s.length && JSON_WS.has(this.s[this.i])) this.i++;
  }

  lit(word: string): void {
    if (this.s.slice(this.i, this.i + word.length) !== word) this.fail();
    this.i += word.length;
  }

  value(): PyVal {
    if (this.i >= this.s.length) this.fail();
    const c = this.s[this.i];
    if (c === "{") return this.object();
    if (c === "[") return this.array();
    if (c === '"') return this.string();
    if (c === "t") {
      this.lit("true");
      return true;
    }
    if (c === "f") {
      this.lit("false");
      return false;
    }
    if (c === "n") {
      this.lit("null");
      return null;
    }
    if (c === "N") {
      this.lit("NaN");
      return new PyNum("NaN");
    }
    if (c === "I") {
      this.lit("Infinity");
      return new PyNum("Infinity");
    }
    if (c === "-") {
      if (this.s.startsWith("-Infinity", this.i)) {
        this.i += 9;
        return new PyNum("-Infinity");
      }
      return this.number();
    }
    if (c >= "0" && c <= "9") return this.number();
    this.fail();
  }

  number(): PyVal {
    NUMBER_RE.lastIndex = this.i;
    const m = NUMBER_RE.exec(this.s);
    if (m === null || m.index !== this.i) this.fail();
    this.i = NUMBER_RE.lastIndex;
    return new PyNum(m[0]);
  }

  object(): PyVal {
    this.depth++;
    if (this.depth > MAX_DEPTH) this.fail();
    this.i++; // {
    const d = new PyDict();
    this.ws();
    if (this.s[this.i] === "}") {
      this.i++;
      this.depth--;
      return d;
    }
    for (;;) {
      this.ws();
      if (this.s[this.i] !== '"') this.fail();
      const k = this.string();
      this.ws();
      if (this.s[this.i] !== ":") this.fail();
      this.i++;
      this.ws();
      const v = this.value();
      d.set(k, v);
      this.ws();
      const c = this.s[this.i];
      if (c === ",") {
        this.i++;
        continue;
      }
      if (c === "}") {
        this.i++;
        break;
      }
      this.fail();
    }
    this.depth--;
    return d;
  }

  array(): PyVal {
    this.depth++;
    if (this.depth > MAX_DEPTH) this.fail();
    this.i++; // [
    const out: PyVal[] = [];
    this.ws();
    if (this.s[this.i] === "]") {
      this.i++;
      this.depth--;
      return out;
    }
    for (;;) {
      this.ws();
      out.push(this.value());
      this.ws();
      const c = this.s[this.i];
      if (c === ",") {
        this.i++;
        continue;
      }
      if (c === "]") {
        this.i++;
        break;
      }
      this.fail();
    }
    this.depth--;
    return out;
  }

  string(): string {
    this.i++; // 开引号
    let out = "";
    let chunk = this.i;
    for (;;) {
      if (this.i >= this.s.length) this.fail();
      const c = this.s.charCodeAt(this.i);
      if (c === 0x22) {
        out += this.s.slice(chunk, this.i);
        this.i++;
        return out;
      }
      if (c === 0x5c) {
        out += this.s.slice(chunk, this.i);
        this.i++;
        if (this.i >= this.s.length) this.fail();
        const e = this.s[this.i];
        this.i++;
        if (e === '"') out += '"';
        else if (e === "\\") out += "\\";
        else if (e === "/") out += "/";
        else if (e === "b") out += "\b";
        else if (e === "f") out += "\f";
        else if (e === "n") out += "\n";
        else if (e === "r") out += "\r";
        else if (e === "t") out += "\t";
        else if (e === "u") {
          const hex = this.s.slice(this.i, this.i + 4);
          if (hex.length < 4 || !HEX4_RE.test(hex)) this.fail();
          this.i += 4;
          const cu = parseInt(hex, 16);
          if (cu >= 0xd800 && cu <= 0xdbff && this.s[this.i] === "\\" && this.s[this.i + 1] === "u") {
            const hex2 = this.s.slice(this.i + 2, this.i + 6);
            if (hex2.length === 4 && HEX4_RE.test(hex2)) {
              const cu2 = parseInt(hex2, 16);
              if (cu2 >= 0xdc00 && cu2 <= 0xdfff) {
                this.i += 6;
                out += String.fromCharCode(cu, cu2);
                chunk = this.i;
                continue;
              }
            }
          }
          out += String.fromCharCode(cu);
        } else {
          this.fail();
        }
        chunk = this.i;
        continue;
      }
      // strict=True：字符串里的裸控制字符非法（裸换行就是死在这条）
      if (c < 0x20) this.fail();
      this.i++;
    }
  }
}

export type LoadResult = { ok: true; value: PyVal } | { ok: false };

/** Python json.loads(s)：成功返回 {ok:true,value}，失败返回 {ok:false}（不抛） */
export function pyLoads(s: string): LoadResult {
  if (s.startsWith("\ufeff")) return { ok: false }; // Unexpected UTF-8 BOM
  const p = new Parser(s);
  try {
    p.ws();
    const v = p.value();
    p.ws();
    if (p.i !== s.length) return { ok: false }; // Extra data
    return { ok: true, value: v };
  } catch (e) {
    if (e instanceof PyJsonError || e instanceof RangeError) return { ok: false };
    throw e;
  }
}

// ── json.dumps(ensure_ascii=False) ───────────────────────────────────────

/** Python json 的字符串转义：只转义 " \\ 与 <0x20 的控制字符（0x7f 与非 ASCII 原样） */
export function pyQuote(s: string): string {
  let out = '"';
  for (const ch of s) {
    const c = ch.codePointAt(0) as number;
    if (ch === '"') out += '\\"';
    else if (ch === "\\") out += "\\\\";
    else if (c === 0x08) out += "\\b";
    else if (c === 0x0c) out += "\\f";
    else if (c === 0x0a) out += "\\n";
    else if (c === 0x0d) out += "\\r";
    else if (c === 0x09) out += "\\t";
    else if (c < 0x20) out += "\\u" + c.toString(16).padStart(4, "0");
    else out += ch;
  }
  return out + '"';
}

/** Python repr(float)：最短往返数字；decpt <= -4 或 decpt > 16 用指数形式 */
export function pyNumRepr(n: PyNum): string {
  if (!n.isFloat) return BigInt(n.raw).toString();
  if (n.raw === "NaN") return "NaN";
  if (n.raw === "Infinity") return "Infinity";
  if (n.raw === "-Infinity") return "-Infinity";
  const f = Number(n.raw);
  if (!Number.isFinite(f)) return f > 0 ? "Infinity" : "-Infinity"; // 溢出成 inf
  const neg = f < 0 || Object.is(f, -0);
  const m = Math.abs(f).toExponential(); // 最短往返数字
  const mm = /^(\d)(?:\.(\d+))?e([-+]\d+)$/.exec(m);
  if (mm === null) throw new Error("pyNumRepr: 无法解析 " + m);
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

/** Python json.dumps(v, ensure_ascii=False) */
export function pyDumps(v: PyVal): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return pyQuote(v);
  if (v instanceof PyNum) return pyNumRepr(v);
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyQuote(k) + ": " + pyDumps(v.map.get(k) as PyVal));
    return "{" + parts.join(", ") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => pyDumps(x)).join(", ") + "]";
  throw new Error("pyDumps: 未知类型");
}
