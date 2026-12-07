// gate.ts —— 思考链闸门（流式）+ 草稿剥离 + 一次性清洗 + tool_calls 构造
//
// ⭐⭐ 索引语义必须分清（思考链里有 emoji，弄错就漏草稿）：
//   · **结构定位**（正则 index / matchSpan / slice）⇒ UTF-16 码元。
//     TS 内部自洽，且扫描只认 ASCII 的 { } [ ] " \ ⇒ 与 Python 的码点索引**语义等价**
//     （同一子串在两个坐标系里的起点换算后，切到的是同一个字符边界）。
//   · **长度与截断**（cap / hold=32 / sent）⇒ **码点**（pyLen / pySlice），
//     必须与 Python 的 len() / s[:n] 逐字一致。
import { PyDict, pyRstrip } from "../protocol/pyjson.ts";
import { pyLen, pySlice, pyIntStrict } from "../prompt/pystr.ts";

export const REASONING_DRAFT_MARKER = "\n…（此处是上游的 JSON 草稿，已隐藏）\n";
// ⭐ 2026-12-07 用户要求：协议早已不逼 JSON（现在是 <tool> 标签 + 自由文本参数），
//    当年「雷霆大思考」是逼 JSON 造成的 JSON 内耗，不是思考本身太长 ⇒
//    **缺省不再截断**上游给的思考（0 = 不封顶）。要回滚用 POLYMAS_MAX_REASONING_CHARS。
export const DEFAULT_MAX_REASONING_CHARS = 0;

/**
 * 思考封顶字数（码点）；0 = 不截断（缺省）。
 * ⚠️ 每次调用读 env（与 prompt/switches.ts 同一条纪律）。
 */
export function maxReasoningChars(): number {
  const v = process.env["POLYMAS_MAX_REASONING_CHARS"];
  const s = v === undefined || v === null ? "" : String(v).trim();
  if (!s) return DEFAULT_MAX_REASONING_CHARS;
  try {
    return pyIntStrict(s);
  } catch {
    return DEFAULT_MAX_REASONING_CHARS;
  }
}
/** 跨块余量：REASONING_JSON_RE 的最短匹配是 16 字节 ⇒ 取 32 */
export const GATE_HOLD = 32;

// ⭐ 协议 v2：思考链里的草稿是 <tool …>…</tool> 标签块（不再挖 JSON 草稿）
const TAG_OPEN_RE = /<tool\b[^>]*>/i;
const TAG_CLOSE_RE = /<\/tool\s*>/i;

/** Python strip_reasoning_drafts(text) ⇒ [out, n] */
export function stripReasoningDrafts(text: string): { out: string; n: number } {
  if (!text) return { out: "", n: 0 };
  const parts: string[] = [];
  let rest = text;
  let n = 0;
  for (;;) {
    const m = TAG_OPEN_RE.exec(rest);
    if (m === null) break;
    const after = rest.slice(m.index + m[0].length);
    const cm = TAG_CLOSE_RE.exec(after);
    if (cm === null) {
      // ⚠️ 标签没闭合/被截断 ⇒ 保守：从起点切到文末（宁少给，不漏半个调用）
      parts.push(rest.slice(0, m.index));
      parts.push(REASONING_DRAFT_MARKER);
      rest = "";
      n += 1;
      break;
    }
    parts.push(rest.slice(0, m.index));
    parts.push(REASONING_DRAFT_MARKER);
    rest = after.slice(cm.index + cm[0].length);
    n += 1;
  }
  parts.push(rest);
  return { out: parts.join(""), n };
}

/** Python sanitize_reasoning(text, cap=None, info=None)（非流式路径） */
export function sanitizeReasoning(
  text: string,
  cap?: number | null,
  info?: Record<string, unknown> | null,
): string {
  if (!text) return "";
  const limit = cap === undefined || cap === null ? maxReasoningChars() : cap;
  let s = stripReasoningDrafts(text).out;
  const cutAtCap = Boolean(limit) && pyLen(s) > limit;
  if (cutAtCap) s = pySlice(s, 0, limit);
  s = pyRstrip(s);
  if (info) {
    info["cut"] = cutAtCap;
    info["shown"] = pyLen(s);
    info["total"] = pyLen(text);
    info["cap"] = Math.trunc(limit || 0);
  }
  return s;
}

/** Python ReasoningGate（流式：边收边放行，只挖掉 JSON 草稿块） */
export class ReasoningGate {
  readonly cap: number;
  readonly hold: number = GATE_HOLD;
  buf = "";
  sent = 0;
  cut = false;
  drafts = 0;
  pending = false;

  constructor(cap?: number | null) {
    this.cap = cap === undefined || cap === null ? maxReasoningChars() : cap;
  }

  /** ⇒ 该转发出去的部分（空串 = 不转发） */
  feed(text: string): string {
    if (this.cut || !text) return "";
    this.buf += text;
    const out: string[] = [];
    for (;;) {
      const m = TAG_OPEN_RE.exec(this.buf);
      if (m === null) break;
      const after = this.buf.slice(m.index + m[0].length);
      const cm = TAG_CLOSE_RE.exec(after);
      if (cm === null) {
        // ⚠️ 标签块还没收齐（跨块）⇒ 先按住，等下一块
        if (m.index > 0) {
          const head = this.buf.slice(0, m.index);
          out.push(head);
          this.sent += pyLen(head);
          this.buf = this.buf.slice(m.index);
        }
        this.pending = true;
        return out.join("");
      }
      out.push(this.buf.slice(0, m.index));
      out.push(REASONING_DRAFT_MARKER);
      this.drafts += 1;
      this.buf = after.slice(cm.index + cm[0].length);
      this.pending = false;
    }
    if (this.cap && this.sent + pyLen(this.buf) > this.cap) {
      this.cut = true;
      const keep = Math.max(0, this.cap - this.sent);
      out.push(pySlice(this.buf, 0, keep));
      this.sent += keep;
      this.buf = "";
      return out.join("");
    }
    if (pyLen(this.buf) > this.hold) {
      const n = pyLen(this.buf);
      out.push(pySlice(this.buf, 0, n - this.hold));
      this.sent += n - this.hold;
      this.buf = pySlice(this.buf, n - this.hold);
    }
    return out.join("");
  }

  /** ⇒ 被**长度封顶**切断时的事实（只给日志，**不给客户端**） */
  cutInfo(total?: number | null): { cut: boolean; shown: number; total: number } {
    const t = total === undefined || total === null ? this.sent : total;
    return { cut: this.cut, shown: this.sent, total: Math.trunc(t) };
  }

  /** 上游结束 ⇒ 把还按着的尾巴放出来（已切断 / 草稿没收齐 ⇒ 不放） */
  flush(): string {
    if (this.cut) {
      this.buf = "";
      return "";
    }
    if (this.pending) {
      this.buf = "";
      this.pending = false;
      this.drafts += 1;
      return REASONING_DRAFT_MARKER;
    }
    const out = this.buf;
    this.buf = "";
    this.sent += pyLen(out);
    return out;
  }
}

/** Python tool_calls_of(calls, stamp) */
export function toolCallsOf(calls: [string, string][], stamp = ""): PyDict[] {
  const out: PyDict[] = [];
  for (let i = 0; i < calls.length; i++) {
    const [name, args] = calls[i];
    const fn = new PyDict();
    fn.set("name", name);
    fn.set("arguments", args);
    const d = new PyDict();
    d.set("id", stamp ? "call_" + i + "_" + stamp : "call_" + i);
    d.set("type", "function");
    d.set("function", fn);
    out.push(d);
  }
  return out;
}
