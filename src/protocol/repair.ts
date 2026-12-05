// repair.ts —— Python 版各 _repair_* / _lenient_variants / _complete_brackets 的**逐条移植**
//
// ⛔ 纪律：这里是网关价值的 90%（启发式修复）⇒ 语义**不许「改进」**，与 Python 逐字对齐。
import { PY_S_CLASS, pyStrip, pyRstrip } from "./pyjson.ts";

const BS = String.fromCharCode(92); // Python _BS = chr(92)
const DQ = String.fromCharCode(34); // chr(34)
const SQ = String.fromCharCode(39); // chr(39)
const TICK3 = String.fromCharCode(96).repeat(3);
const WS4 = " \t\r\n"; // chr(32)+chr(9)+chr(13)+chr(10)

// ── 外层围栏 ─────────────────────────────────────────────────────────────

const OUTER_FENCE_RE = new RegExp("^" + TICK3 + "[a-zA-Z0-9_+-]*" + PY_S_CLASS + "*");

/** _strip_outer_fence：剥掉 \`\`\`json … \`\`\` 这类外层围栏 */
export function stripOuterFence(s: string): string {
  let t = pyStrip(s);
  if (t.startsWith(TICK3)) {
    t = t.replace(OUTER_FENCE_RE, "");
    const rt = pyRstrip(t);
    if (rt.endsWith(TICK3)) t = rt.slice(0, -3);
  }
  return pyStrip(t);
}

// ── 裸换行 / 坏转义 / 裸引号 ─────────────────────────────────────────────

/** _repair_raw_newlines：把**字符串字面量里**的裸换行/裸制表符转义掉 */
export function repairRawNewlines(s: string): string {
  const out: string[] = [];
  let inStr = false;
  let esc = false;
  for (const c of s) {
    if (inStr) {
      if (esc) {
        out.push(c);
        esc = false;
      } else if (c === BS) {
        out.push(c);
        esc = true;
      } else if (c === DQ) {
        out.push(c);
        inStr = false;
      } else if (c === "\n") {
        out.push("\\n");
      } else if (c === "\r") {
        out.push("\\r");
      } else if (c === "\t") {
        out.push("\\t");
      } else {
        out.push(c);
      }
      continue;
    }
    if (c === DQ) inStr = true;
    out.push(c);
  }
  return out.join("");
}

function isHex4(t: string): boolean {
  return t.length === 4 && /^[0-9a-fA-F]{4}$/.test(t);
}

/** _repair_bad_escapes：非法转义**去掉反斜杠、保留字符**（只在字符串内部动） */
export function repairBadEscapes(s: string): string {
  const out: string[] = [];
  let inStr = false;
  let i = 0;
  const n = s.length;
  const LEGAL = DQ + BS + "/bfnrt";
  while (i < n) {
    const c = s[i];
    if (!inStr) {
      if (c === DQ) inStr = true;
      out.push(c);
      i += 1;
      continue;
    }
    if (c === BS) {
      if (i + 1 >= n) break; // 结尾的孤立反斜杠 ⇒ 丢掉（Python 是 break，不是 continue）
      const nxt = s[i + 1];
      if (LEGAL.includes(nxt)) {
        out.push(c);
        out.push(nxt);
        i += 2;
        continue;
      }
      if (nxt === "u" && i + 5 < n && isHex4(s.slice(i + 2, i + 6))) {
        out.push(s.slice(i, i + 6));
        i += 6;
        continue;
      }
      out.push(nxt);
      i += 2;
      continue;
    }
    if (c === DQ) inStr = false;
    out.push(c);
    i += 1;
  }
  return out.join("");
}

/** _repair_bare_quotes：字符串里未转义的双引号补反斜杠（保守判据：后看 , } ] : 或结尾） */
export function repairBareQuotes(s: string): string {
  const out: string[] = [];
  let inStr = false;
  let i = 0;
  const n = s.length;
  const ENDERS = ",}]:";
  while (i < n) {
    const c = s[i];
    if (!inStr) {
      if (c === DQ) inStr = true;
      out.push(c);
      i += 1;
      continue;
    }
    if (c === BS) {
      if (i + 1 >= n) {
        out.push(c);
        i += 1;
        continue;
      }
      out.push(c);
      out.push(s[i + 1]);
      i += 2;
      continue;
    }
    if (c === DQ) {
      let j = i + 1;
      while (j < n && WS4.includes(s[j])) j += 1;
      const nxt = j < n ? s[j] : "";
      if (nxt === "" || ENDERS.includes(nxt)) {
        inStr = false;
        out.push(c);
      } else {
        out.push(BS);
        out.push(c);
      }
      i += 1;
      continue;
    }
    out.push(c);
    i += 1;
  }
  return out.join("");
}

// ── 尾逗号 / 单引号 / 弯引号 ─────────────────────────────────────────────

/** _repair_trailing_commas：去掉对象/数组末尾的多余逗号（只动字符串之外的） */
export function repairTrailingCommas(s: string): string {
  const out: string[] = [];
  let inStr = false;
  let esc = false;
  let i = 0;
  const n = s.length;
  while (i < n) {
    const c = s[i];
    if (inStr) {
      out.push(c);
      if (esc) esc = false;
      else if (c === BS) esc = true;
      else if (c === DQ) inStr = false;
      i += 1;
      continue;
    }
    if (c === DQ) {
      inStr = true;
      out.push(c);
      i += 1;
      continue;
    }
    if (c === ",") {
      let j = i + 1;
      while (j < n && WS4.includes(s[j])) j += 1;
      if (j < n && (s[j] === "}" || s[j] === "]")) {
        i += 1;
        continue;
      }
    }
    out.push(c);
    i += 1;
  }
  return out.join("");
}

/** _repair_single_quotes：单引号串改双引号（单引号串里的双引号要转义） */
export function repairSingleQuotes(s: string): string {
  const out: string[] = [];
  let inStr = false;
  let esc = false;
  let inSq = false;
  let sqEsc = false;
  for (const c of s) {
    if (inStr) {
      out.push(c);
      if (esc) esc = false;
      else if (c === BS) esc = true;
      else if (c === DQ) inStr = false;
      continue;
    }
    if (inSq) {
      if (sqEsc) {
        out.push(c);
        sqEsc = false;
        continue;
      }
      if (c === BS) {
        out.push(c);
        sqEsc = true;
        continue;
      }
      if (c === SQ) {
        out.push(DQ);
        inSq = false;
        continue;
      }
      if (c === DQ) {
        out.push(BS + DQ);
        continue;
      }
      out.push(c);
      continue;
    }
    if (c === DQ) {
      inStr = true;
      out.push(c);
      continue;
    }
    if (c === SQ) {
      inSq = true;
      out.push(DQ);
      continue;
    }
    out.push(c);
  }
  return out.join("");
}

/** _repair_smart_quotes：弯引号 → 直引号；全角冒号 → 半角（**全局**，含字符串内容） */
export function repairSmartQuotes(s: string): string {
  const t = (s || "").split("\u201c").join(DQ).split("\u201d").join(DQ);
  return t.split("\uff1a").join(":");
}

// ── 围栏内容 / 宽松变体 ──────────────────────────────────────────────────

const FENCE_CONTENT_RE = new RegExp(
  TICK3 + "[a-zA-Z0-9_+-]*[ \\t]*\\n?(.*?)" + TICK3,
  "gs",
);

/** _fence_contents：正文里围栏代码块的内容（只作额外候选） */
export function fenceContents(s: string): string[] {
  const out: string[] = [];
  const src = s || "";
  for (const m of src.matchAll(FENCE_CONTENT_RE)) {
    const t = pyStrip(m[1]);
    if (t) out.push(t);
  }
  return out;
}

/** _lenient_variants：一组越来越宽松的文本版本（只在严格路径全败后才用） */
export function lenientVariants(text: string): string[] {
  const vs: string[] = [];
  const seen = new Set<string>();
  const add = (t: string): void => {
    if (t && !seen.has(t)) {
      seen.add(t);
      vs.push(t);
    }
  };
  add(text);
  const base = [text, stripOuterFence(text)].concat(fenceContents(text));
  for (const b of base) add(b);
  for (const v of vs.slice()) add(repairTrailingCommas(v));
  for (const v of vs.slice()) add(repairSmartQuotes(v));
  for (const v of vs.slice()) add(repairSingleQuotes(v));
  for (const v of vs.slice()) add(repairRawNewlines(v));
  for (const v of vs.slice()) add(repairBadEscapes(v));
  return vs;
}

// ── 截断补齐 / 只补右括号 ────────────────────────────────────────────────

/** _close_truncated_json：关字符串 + 补括号（只用于「认形状」，不派发半截命令） */
export function closeTruncatedJson(s: string): string | null {
  const t = s || "";
  if (!t) return null;
  let inStr = false;
  let esc = false;
  const stack: string[] = [];
  for (const ch of t) {
    if (inStr) {
      if (esc) esc = false;
      else if (ch === BS) esc = true;
      else if (ch === DQ) inStr = false;
      continue;
    }
    if (ch === DQ) inStr = true;
    else if (ch === "{" || ch === "[") stack.push(ch === "{" ? "}" : "]");
    else if (ch === "}" || ch === "]") {
      if (stack.length && stack[stack.length - 1] === ch) stack.pop();
    }
  }
  if (!stack.length && !inStr) return null; // 本来就闭合 ⇒ 不该走这条路
  let out = t;
  if (inStr) {
    if (out.endsWith(BS)) out = out.slice(0, -1);
    out += DQ;
  }
  out += stack.slice().reverse().join("");
  return out;
}

/** _complete_brackets：**只补右括号**（一个字符的内容都不补；字符串没闭合一律不补） */
export function completeBrackets(s: string): string | null {
  const t = pyStrip(s || "");
  if (!t || (t[0] !== "{" && t[0] !== "[")) return null;
  const end = Math.max(t.lastIndexOf("}"), t.lastIndexOf("]"));
  if (end < 0) return null;
  const core = t.slice(0, end + 1);
  const stack: string[] = [];
  let inStr = false;
  let esc = false;
  for (const c of core) {
    if (inStr) {
      if (esc) esc = false;
      else if (c === BS) esc = true;
      else if (c === DQ) inStr = false;
      continue;
    }
    if (c === DQ) inStr = true;
    else if (c === "{" || c === "[") stack.push(c === "{" ? "}" : "]");
    else if (c === "}" || c === "]") {
      if (!stack.length || stack[stack.length - 1] !== c) return null;
      stack.pop();
    }
  }
  if (inStr || esc) return null;
  if (!stack.length) return null;
  return core + stack.slice().reverse().join("");
}
