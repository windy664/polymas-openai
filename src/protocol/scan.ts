// scan.ts —— 手写 JSON 扫描器 + 候选竞争 + extract_json（**不许用 JSON.parse 当主解析器**）
import { PyDict, type PyVal, pyLen, pyLoads, pyDumps, pyStrip, pyLower } from "./pyjson.ts";
import {
  stripOuterFence,
  repairRawNewlines,
  repairBadEscapes,
  fenceContents,
  lenientVariants,
  completeBrackets,
} from "./repair.ts";
import { bracketCompleteOn } from "./switches.ts";

const TICK3 = String.fromCharCode(96).repeat(3);

/** _match_span：从 s[start]（{ 或 [）找配对结束位置（返回右括号后一位）；不配对返回 null */
export function matchSpan(s: string, start: number): number | null {
  const opener = s[start];
  const closer = opener === "{" ? "}" : "]";
  let depth = 0;
  let inStr = false;
  let esc = false;
  for (let i = start; i < s.length; i++) {
    const c = s[i];
    if (inStr) {
      if (esc) esc = false;
      else if (c === "\\") esc = true;
      else if (c === '"') inStr = false;
      continue;
    }
    if (c === '"') inStr = true;
    else if (c === opener) depth += 1;
    else if (c === closer) {
      depth -= 1;
      if (depth === 0) return i + 1;
    }
  }
  return null;
}

/** _candidates：扫**全部** { / [ 起点生成候选，去重后长优先（len = 码点数，稳定排序） */
export function candidates(text: string): string[] {
  const s = pyStrip(text);
  const out: string[] = [stripOuterFence(s)];
  for (const opener of ["{", "["]) {
    let start = 0;
    for (;;) {
      const i = s.indexOf(opener, start);
      if (i < 0) break;
      start = i + 1;
      const end = matchSpan(s, i);
      if (end !== null) out.push(s.slice(i, end));
    }
  }
  const seen = new Set<string>();
  const uniq: string[] = [];
  for (const c of out) {
    if (c && !seen.has(c)) {
      seen.add(c);
      uniq.push(c);
    }
  }
  if (bracketCompleteOn()) {
    const extra: string[] = [];
    for (const c of uniq.slice()) {
      const v = completeBrackets(c);
      if (v && !seen.has(v)) {
        seen.add(v);
        extra.push(v);
      }
    }
    if (extra.length) uniq.push(...extra);
  }
  const lens = new Map<string, number>();
  for (const c of uniq) lens.set(c, pyLen(c));
  // Python sorted(key=len, reverse=True) 是**稳定**的 ⇒ 等长保持原序
  return uniq.slice().sort((a, b) => (lens.get(b) as number) - (lens.get(a) as number));
}

const HINT_KEYS = new Set([
  "action",
  "tool",
  "tool_calls",
  "tool_call",
  "arguments",
  "args",
  "function",
  "name",
]);

/** _json_has_protocol_hint：这个 JSON 值像不像协议对象 */
export function jsonHasProtocolHint(v: PyVal): boolean {
  if (v instanceof PyDict) {
    for (const k of v.keys) {
      if (HINT_KEYS.has(pyLower(pyStrip(k)))) return true;
    }
  }
  return false;
}

/** 候选竞争：先看有没有协议字段，再看 dump 长度（严格 > ⇒ 同长取先） */
function pick(vals: PyVal[]): PyVal {
  if (vals.length === 0) return null;
  const hints = vals.filter((v) => jsonHasProtocolHint(v));
  const pool = hints.length ? hints : vals;
  let best = pool[0];
  let bestLen = pyLen(pyDumps(best));
  for (let i = 1; i < pool.length; i++) {
    const v = pool[i];
    const l = pyLen(pyDumps(v));
    if (l > bestLen) {
      best = v;
      bestLen = l;
    }
  }
  return best;
}

function isContainer(v: PyVal): boolean {
  return v instanceof PyDict || Array.isArray(v);
}

/**
 * extract_json：从文本里抽出 JSON 值。
 * 顺序：①严格（长优先）→ ②修裸换行 → ③裸换行+非法转义 → ④只修非法转义 → ⑤宽松兜底
 * info.loose = true 表示**只有宽松兜底**解出来。
 */
export function extractJson(text: string, info: { loose?: boolean } | null = null): PyVal {
  const cands = candidates(text);
  // ① 严格（⚠️ 不限 dict/list：标量也进池，null 会被 pick 返回后当作「没解出来」）
  let ok: PyVal[] = [];
  for (const c of cands) {
    const r = pyLoads(c);
    if (r.ok) ok.push(r.value);
  }
  let r = pick(ok);
  if (r !== null) return r;
  // ② 修裸换行
  ok = [];
  for (const c of cands) {
    const res = pyLoads(repairRawNewlines(c));
    if (res.ok && isContainer(res.value)) ok.push(res.value);
  }
  r = pick(ok);
  if (r !== null) return r;
  // ③ 裸换行 + 非法转义
  ok = [];
  for (const c of cands) {
    const res = pyLoads(repairBadEscapes(repairRawNewlines(c)));
    if (res.ok && isContainer(res.value)) ok.push(res.value);
  }
  r = pick(ok);
  if (r !== null) return r;
  // ④ 只修非法转义
  ok = [];
  for (const c of cands) {
    const res = pyLoads(repairBadEscapes(c));
    if (res.ok && isContainer(res.value)) ok.push(res.value);
  }
  r = pick(ok);
  if (r !== null) return r;
  // ⑤ 宽松兜底（每个变体重新扫候选；解出东西就停）
  ok = [];
  for (const v of lenientVariants(text)) {
    for (const c of candidates(v).concat(fenceContents(v))) {
      const res = pyLoads(c);
      if (res.ok && isContainer(res.value)) ok.push(res.value);
    }
    if (ok.length) break;
  }
  r = pick(ok);
  if (r !== null) {
    if (info !== null) info.loose = true;
    return r;
  }
  return null;
}

const FENCE_STRIP_RE = new RegExp(TICK3 + ".*?" + TICK3, "gs");
const PROTO_PROBES = ['{"action"', '{"action":', '{"tool_calls"', '{"tool_calls":'];

/** _looks_like_protocol_json：剥掉围栏示例之后还有没有协议痕迹 */
export function looksLikeProtocolJson(text: string): boolean {
  const t = text || "";
  if (!t) return false;
  const stripped = t.replace(FENCE_STRIP_RE, " ");
  for (const probe of PROTO_PROBES) {
    if (stripped.includes(probe)) return true;
  }
  return false;
}
