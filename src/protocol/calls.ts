// calls.ts —— 调用提取 / 工具白名单 / 截断修复 / 标签式 / 围栏 / 协议残片剥离
import { PyDict, type PyVal, PY_S_CLASS, pyDumps, pyLoads, pyStrip, pyRstrip } from "./pyjson.ts";
import { extractJson, matchSpan } from "./scan.ts";
import { stripOuterFence, closeTruncatedJson } from "./repair.ts";

/** 解套深度上限（上游可能把调用包在 final 的 content 里） */
export const UNWRAP_DEPTH = 3;
export const PROTO_KEYWORDS = ["final", "error", "tool_call"];

const SRC_TOOL = "tool";
const SRC_ACTION = "action";
const SRC_NAME = "name";
const SRC_FUNCTION = "function.name";

const TICK3 = String.fromCharCode(96).repeat(3);

export type Call = [string, string];

// ── 围栏（双轨协议，缺省关）──────────────────────────────────────────────

/** FENCE_RE：\`\`\`tool:<工具名> + 参数 JSON \`\`\`（tool: 前缀是防误判的关键） */
export const TOOL_FENCE_RE = new RegExp(
  TICK3 + "tool:([A-Za-z0-9_.-]+)[ \\t]*\\r?\\n(.*?)" + TICK3,
  "gs",
);
/** FENCE_RE.search 用：非全局副本（Python 的 search 每次都从头找） */
export const TOOL_FENCE_SEARCH_RE = new RegExp(
  TICK3 + "tool:([A-Za-z0-9_.-]+)[ \\t]*\\r?\\n(.*?)" + TICK3,
  "s",
);

/** _extract_fence_calls：名字不在白名单 / 参数体解不出 JSON 对象 ⇒ 一律不算调用 */
export function extractFenceCalls(text: string, allowed: string[]): Call[] {
  const out: Call[] = [];
  const src = text || "";
  for (const m of src.matchAll(TOOL_FENCE_RE)) {
    const name = pyStrip(m[1]);
    if (!(allowed || []).includes(name)) continue;
    const rawArgs = pyStrip(m[2] || "");
    let args: PyVal;
    if (!rawArgs) {
      args = new PyDict();
    } else {
      const r = pyLoads(rawArgs);
      if (!r.ok) continue;
      if (!(r.value instanceof PyDict)) continue;
      args = r.value;
    }
    out.push([name, pyDumps(args)]);
  }
  return out;
}

// ── ```tool_json 围栏（openclaw-zero-token 风格；缺省关）───────────────────

/** 内部是**完整协议 JSON**（{"action":"tool_call","tool":...,"arguments":{...}}） */
export const TOOL_JSON_FENCE_RE = new RegExp(
  TICK3 + "tool_json[ \\t]*\\r?\\n([\\s\\S]*?)" + TICK3,
  "gs",
);

/**
 * extract_tool_json_fence_calls：从 ```tool_json 围栏里取调用。
 * ⚠️ SSE 可能把结尾的 `}` 冲掉 ⇒ 补一个再解（openclaw-zero-token 的 fuzzy repair）。
 */
export function extractToolJsonFenceCalls(text: string, allowed: string[]): Call[] {
  const out: Call[] = [];
  const src = text || "";
  for (const m of src.matchAll(TOOL_JSON_FENCE_RE)) {
    const inner = pyStrip(m[1] || "");
    if (!inner) continue;
    // ⚠️ 先按原文解；解不出**调用**再试补齐版（extractJson 对不平衡 JSON 会返回内层那个
    //    平衡对象 ⇒ 认不出工具名 ⇒ 必须靠 extractCalls 的结果判断，而不是靠 v === null）
    let got: Call[] = [];
    const v = extractJson(inner, {});
    if (v !== null) got = extractCalls(v, allowed, 0);
    if (!got.length) {
      const closed = closeTruncatedJson(inner);
      if (closed !== null) {
        const v2 = extractJson(closed, {});
        if (v2 !== null) got = extractCalls(v2, allowed, 0);
      }
    }
    out.push(...got);
  }
  return out;
}

// ── 标签式工具调用（2026-12-05 新加）─────────────────────────────────────

const XML_CALL_RE = new RegExp(
  "<tool_call>" + PY_S_CLASS + "*<function=([A-Za-z0-9_-]+)>" + PY_S_CLASS + "*(.*?)</function>",
  "gs",
);
const XML_CALL_LOOSE_RE = new RegExp(
  "<function=([A-Za-z0-9_-]+)>" + PY_S_CLASS + "*(.*?)</function>",
  "gs",
);
const XML_PARAM_RE = new RegExp(
  "<parameter=([A-Za-z0-9_-]+)>" + PY_S_CLASS + "*(.*?)" + PY_S_CLASS + "*</parameter>",
  "gs",
);

/** _extract_xml_calls：标签式 → 标准调用（白名单外不救；一个参数都没有也不救） */
export function extractXmlCalls(text: string, allowed: string[]): Call[] {
  const t = text || "";
  if (!t.includes("<function=")) return [];
  const blocks: [string, string][] = [];
  for (const m of t.matchAll(XML_CALL_RE)) blocks.push([m[1], m[2]]);
  if (!blocks.length) {
    // ⚠️ Python 是 \`_XML_CALL_RE.findall(t) or _XML_CALL_LOOSE_RE.findall(t)\`
    for (const m of t.matchAll(XML_CALL_LOOSE_RE)) blocks.push([m[1], m[2]]);
  }
  const calls: Call[] = [];
  for (const [name, body] of blocks) {
    if (!(allowed || []).includes(name)) continue;
    const args = new PyDict();
    for (const m of body.matchAll(XML_PARAM_RE)) args.set(m[1], m[2]);
    if (!args.keys.length) continue;
    calls.push([name, pyDumps(args)]);
  }
  return calls;
}

// ── 单个调用 / 白名单 ────────────────────────────────────────────────────

export type OneCall = { names: [string, string][]; args: string; hasArgs: boolean };

/** _one_call：从一个 JSON 值里认出一个**候选**工具调用 */
export function oneCall(v: PyVal): OneCall | null {
  if (!(v instanceof PyDict)) return null;
  const names: [string, string][] = [];
  const push = (s: PyVal, src: string): void => {
    if (typeof s === "string" && s && !names.some((p) => p[0] === s)) names.push([s, src]);
  };
  push(v.get("tool"), SRC_TOOL);
  const a = v.get("action");
  if (typeof a === "string" && a && !PROTO_KEYWORDS.includes(a)) push(a, SRC_ACTION);
  push(v.get("name"), SRC_NAME);
  const fn = v.get("function");
  if (fn instanceof PyDict) push(fn.get("name"), SRC_FUNCTION);
  if (!names.length) return null;

  let argsVal: PyVal = v.get("arguments");
  if (argsVal === null) argsVal = v.get("args");
  if (argsVal === null && v.get("function") instanceof PyDict) {
    argsVal = (v.get("function") as PyDict).get("arguments");
  }
  const hasArgs = argsVal !== null;
  let argsS: string;
  if (typeof argsVal === "string") {
    argsS = argsVal;
  } else if (hasArgs) {
    try {
      argsS = pyDumps(argsVal);
    } catch (e) {
      argsS = "{}";
    }
  } else {
    argsS = "{}";
  }
  return { names, args: argsS, hasArgs };
}

/** _resolve_call：候选调用解析出的真工具名（认得才算数） */
export function resolveCall(c: OneCall, allowed: string[]): string | null {
  for (const [n] of c.names) {
    if (allowed.includes(n)) return n;
  }
  if (!allowed.length) {
    for (const [n, src] of c.names) {
      if (src === SRC_TOOL || src === SRC_FUNCTION) return n;
      if (src === SRC_ACTION && c.hasArgs) return n;
    }
    return null;
  }
  if (c.hasArgs) {
    for (const [n, src] of c.names) {
      if (src === SRC_ACTION) return n;
    }
  }
  return null;
}

/** _extract_calls：找出工具调用（含套在 final 的 content 里那种） */
export function extractCalls(v: PyVal, allowed: string[], depth: number = 0): Call[] {
  if (depth > UNWRAP_DEPTH) return [];
  if (v instanceof PyDict) {
    const arr = v.get("tool_calls");
    if (Array.isArray(arr)) {
      const calls: Call[] = [];
      for (const item of arr) {
        const c = oneCall(item);
        if (!c) continue;
        const n = resolveCall(c, allowed);
        if (n) calls.push([n, c.args]);
      }
      if (calls.length) return calls;
    }
    const c = oneCall(v);
    if (c) {
      const n = resolveCall(c, allowed);
      if (n) return [[n, c.args]];
    }
  }
  let inner: PyVal = null;
  if (v instanceof PyDict) {
    const cv = v.get("content");
    if (typeof cv === "string") {
      const got = extractJson(cv);
      inner = got instanceof PyDict || Array.isArray(got) ? got : null;
    } else if (cv instanceof PyDict) {
      inner = cv;
    }
  }
  if (inner !== null) return extractCalls(inner, allowed, depth + 1);
  return [];
}

/** _deepest_content：剥到最里层的 content 文本 */
export function deepestContent(v: PyVal, depth: number = 0): string | null {
  if (depth > UNWRAP_DEPTH || !(v instanceof PyDict)) return null;
  const s = v.get("content");
  if (typeof s !== "string") return null;
  const t = pyStrip(s);
  if (t.startsWith("{")) {
    const inner = extractJson(t);
    if (inner instanceof PyDict) {
      const a = inner.get("action");
      const isWrapper = (typeof a === "string" && PROTO_KEYWORDS.includes(a)) || inner.has("content");
      if (isWrapper) {
        const deeper = deepestContent(inner, depth + 1);
        if (deeper !== null) return deeper;
      }
    }
  }
  return t;
}

/** _peek_names：只取候选工具名（诊断用） */
export function peekNames(v: PyVal): string[] {
  const out: string[] = [];
  const add = (x: PyVal): void => {
    if (typeof x === "string" && x && !out.includes(x)) out.push(x);
  };
  if (v instanceof PyDict) {
    const arr = v.get("tool_calls");
    if (Array.isArray(arr)) {
      for (const it of arr.slice(0, 4)) {
        if (it instanceof PyDict) {
          add(it.get("name"));
          const fn = it.get("function");
          if (fn instanceof PyDict) add(fn.get("name"));
        }
      }
    }
    add(v.get("tool"));
    add(v.get("name"));
    const a = v.get("action");
    if (typeof a === "string" && a && !PROTO_KEYWORDS.includes(a)) add(a);
    const fn = v.get("function");
    if (fn instanceof PyDict) add(fn.get("name"));
  }
  return out.slice(0, 5);
}

/** _looks_like_call_attempt：PLAIN_FINAL 的安全守卫 */
export function looksLikeCallAttempt(v: PyVal): boolean {
  if (!(v instanceof PyDict)) return false;
  const a = v.get("action");
  if (typeof a === "string" && a === "tool_call") return true;
  if (Array.isArray(v.get("tool_calls"))) return true;
  const t = v.get("tool");
  if (typeof t === "string" && t) return true;
  const fn = v.get("function");
  if (fn instanceof PyDict && typeof fn.get("name") === "string") return true;
  return false;
}

/** _plain_final_text：没认出工具调用 ⇒ 优先把原文逐字当回答（老式 final 外壳仍解 content） */
export function plainFinalText(text: string, v: PyVal, d: Record<string, any>): [string, any] {
  const body = text || "";
  const head = pyStrip(stripOuterFence(body)); // ⚠️ Python 是 .lstrip()，这里 pyStrip 与 lstrip 对「是否 startswith」等价
  const legacy = head.startsWith('{"action"') || head.startsWith('{"tool_calls"');
  if (!legacy && v instanceof PyDict && v.get("action") === "final") {
    const i = body.indexOf('{"action"');
    if (i >= 0) {
      const end = matchSpan(body, i);
      const rest = end ? pyStrip(body.slice(end)) : "";
      if (!rest) {
        // legacy = True
        return legacyText(body, v, d);
      }
    }
  }
  if (legacy) return legacyText(body, v, d);
  d["plain_final"] = true;
  return ["text", body];
}

function legacyText(body: string, v: PyVal, d: Record<string, any>): [string, any] {
  const t = deepestContent(v, 0);
  if (t !== null) {
    d["plain_final_legacy"] = true;
    return ["text", t];
  }
  if (v instanceof PyDict) {
    const cv = v.get("content");
    if (typeof cv === "string" && pyStrip(cv)) {
      d["plain_final_legacy"] = true;
      return ["text", pyStrip(cv)];
    }
  }
  d["plain_final"] = true;
  return ["text", body];
}

// ── 截断修复 ─────────────────────────────────────────────────────────────

/** _repair_truncated_calls：从被截断的协议 JSON 里恢复「调用形状」 */
export function repairTruncatedCalls(text: string, allowed: string[]): Call[] | null {
  for (const opener of ['{"action"', '{"tool_calls"']) {
    const i = text.indexOf(opener);
    if (i < 0) continue;
    const fixed = closeTruncatedJson(text.slice(i));
    if (!fixed) continue;
    const fv = extractJson(fixed);
    if (fv === null) continue;
    const fcalls = extractCalls(fv, allowed, 0);
    if (fcalls.length) return fcalls;
  }
  return null;
}

/** _repair_truncated_final：从被截断的协议 JSON 里恢复 action=final 的正文 */
export function repairTruncatedFinal(text: string): string | null {
  for (const opener of ['{"action"', '{"tool_calls"']) {
    const i = text.indexOf(opener);
    if (i < 0) continue;
    const fixed = closeTruncatedJson(text.slice(i));
    if (!fixed) continue;
    const fv = extractJson(fixed);
    if (!(fv instanceof PyDict)) continue;
    if (fv.get("action") !== "final") continue;
    const c = fv.get("content");
    if (typeof c === "string" && pyStrip(c)) return c;
  }
  return null;
}

/** _truncated_result：遇到被截断的调用 ⇒ 拦截 + 明确说明 */
export function truncatedResult(text: string, fcalls: Call[], d: Record<string, any>): [string, any] {
  d["truncated"] = true;
  d["proto_broken"] = true;
  d["proto_shape"] = "truncated_json";
  d["tool_names"] = fcalls.map((p) => p[0]).slice(0, 5);
  d["kind"] = "text";
  const [prose] = stripProtocolJson(text);
  const out = prose ? prose + "\n\n" + TRUNCATED_CALL_NOTE : TRUNCATED_CALL_NOTE;
  return ["text", out];
}

/** TRUNCATED_CALL_NOTE（逐字取自 Python 版） */
export const TRUNCATED_CALL_NOTE =
  "[网关] 上游这次的工具调用**太长、在 JSON 中途被截断**；" +
  "已拦截（不执行半截命令）。请把这条命令**拆成几次较短的调用**再重试。";

/** strip_protocol_json：把正文里的协议 JSON 残片剥掉 ⇒ (文本, 是否真的剥掉过东西) */
export function stripProtocolJson(text: string): [string, boolean] {
  const t = text || "";
  const marks: number[] = [];
  const i1 = t.indexOf('{"action"');
  if (i1 >= 0) marks.push(i1);
  const i2 = t.indexOf('{"tool_calls"');
  if (i2 >= 0) marks.push(i2);
  if (!marks.length) return [t, false];
  const cut = Math.min(...marks);
  const prose = pyRstrip(t.slice(0, cut));
  const end = matchSpan(t, cut);
  if (end === null) return [prose, true]; // 截断 ⇒ 从 cut 到文末都是残片
  const rest = pyStrip(t.slice(end));
  if (!rest) return [prose, true];
  return [prose ? prose + "\n\n" + rest : rest, true];
}
