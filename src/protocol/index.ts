// index.ts —— 协议解析层入口：parse_agent_reply / parse_agent_reply_safe（与 Python 版同 diag 字段）
import { PyDict, type PyVal, PY_S_CLASS, pyDumps, pyStrip, pyRstrip, pySorted } from "./pyjson.ts";
import { extractJson, looksLikeProtocolJson } from "./scan.ts";
import { repairRawNewlines, repairBadEscapes, repairBareQuotes } from "./repair.ts";
import { toolFenceOn, plainFinalOn, protoFenceOn } from "./switches.ts";
import {
  extractFenceCalls,
  extractToolJsonFenceCalls,
  extractXmlCalls,
  extractCalls,
  deepestContent,
  peekNames,
  looksLikeCallAttempt,
  plainFinalText,
  repairTruncatedCalls,
  repairTruncatedFinal,
  truncatedResult,
  stripProtocolJson,
  TOOL_FENCE_SEARCH_RE,
} from "./calls.ts";

export { toolFenceOn, plainFinalOn, bracketCompleteOn, protoFenceOn } from "./switches.ts";
export * from "./pyjson.ts";
export * from "./scan.ts";
export * from "./repair.ts";
export * from "./calls.ts";

/** PROTOCOL_ERROR_NOTE（逐字取自 Python 版） */
export const PROTOCOL_ERROR_NOTE =
  "[网关] 上游返回的工具调用无法解析或未通过工具白名单校验，" +
  "本次工具调用**未派发**；已剥掉原始 JSON 片段。";

// ── 平台装饰剥离 ─────────────────────────────────────────────────────────

const DECOR_SPAN_RE = new RegExp(
  "(?:<br" + PY_S_CLASS + "*/?>" + PY_S_CLASS + "*)?<span[^>]*>" +
    PY_S_CLASS + "*（AI生成）" + PY_S_CLASS + "*</span>",
  "g",
);
const DECOR_BARE_RE = new RegExp(
  "(?:<br" + PY_S_CLASS + "*/?>" + PY_S_CLASS + "*)?（AI生成）",
  "g",
);
// ⚠️ Python 的 $ 还匹配「结尾换行之前」⇒ 用 (?=\n?$) 复现
const DECOR_TAIL_RE = new RegExp(
  "(?:" + PY_S_CLASS + "*<br" + PY_S_CLASS + "*/?>" + PY_S_CLASS + "*)+(?=\\n?$)",
  "g",
);

/** strip_provider_decoration：只去「（AI生成）」这一段装饰，不碰其它 HTML */
export function stripProviderDecoration(s: string): string {
  if (!s) return s;
  let out = s.replace(DECOR_SPAN_RE, "");
  out = out.replace(DECOR_BARE_RE, "");
  out = out.replace(DECOR_TAIL_RE, "");
  return pyRstrip(out);
}

// ── parse_agent_reply ────────────────────────────────────────────────────

function setDefault(d: Record<string, any>, k: string, v: any): void {
  if (!(k in d)) d[k] = v;
}

/**
 * parse_agent_reply：解析上游答复 ⇒ ("calls", [(name, args_json)…]) 或 ("text", 文本)
 * diag 是可观测出口（字段名与 Python 版完全一致）。
 */
export function parseAgentReply(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
): [string, any] {
  const text = pyStrip(stripProviderDecoration(answer || ""));
  const d: Record<string, any> = diag !== null ? diag : {};
  setDefault(d, "kind", "text");
  setDefault(d, "proto_broken", false);
  setDefault(d, "truncated", false);
  setDefault(d, "stripped", false);

  // 双轨：围栏优先（开关关时整段跳过）
  if (toolFenceOn()) {
    const fc = extractFenceCalls(text, allowed);
    if (fc.length) {
      d["kind"] = "calls";
      d["fence"] = true;
      d["fence_count"] = fc.length;
      return ["calls", fc];
    }
    // ⚠️ 用**非全局**副本做 search（全局正则 test 会推进 lastIndex，污染后续 matchAll）
    if (TOOL_FENCE_SEARCH_RE.test(text)) d["fence_rejected"] = true;
  }

  // ⭐ ```tool_json 围栏（openclaw-zero-token 风格；开关关时整段跳过）
  if (protoFenceOn()) {
    const jc = extractToolJsonFenceCalls(text, allowed);
    if (jc.length) {
      d["kind"] = "calls";
      d["proto_fence"] = true;
      d["proto_fence_count"] = jc.length;
      return ["calls", jc];
    }
  }

  // 标签式工具调用兜底
  const xc = extractXmlCalls(text, allowed);
  if (xc.length) {
    d["kind"] = "calls";
    d["repaired"] = "xml_tags";
    d["proto_broken"] = true;
    return ["calls", xc];
  }

  const info: { loose?: boolean } = {};
  const v = extractJson(text, info);
  if (info.loose) d["loose_json"] = true;

  if (v === null) {
    if (looksLikeProtocolJson(text)) {
      d["proto_broken"] = true;
      const vq = extractJson(repairBareQuotes(text));
      if (vq !== null) {
        const callsq = extractCalls(vq, allowed, 0);
        if (callsq.length) {
          d["kind"] = "calls";
          d["repaired"] = "bare_quote";
          return ["calls", callsq];
        }
      }
      const ftext = repairTruncatedFinal(text);
      if (ftext) {
        d["proto_broken"] = true;
        d["truncated"] = true;
        d["proto_shape"] = "truncated_final_recovered";
        d["recovered_final"] = true;
        d["kind"] = "text";
        return ["text", ftext];
      }
      const fcalls = repairTruncatedCalls(text, allowed);
      if (fcalls) return truncatedResult(text, fcalls, d);
    }
    if (plainFinalOn()) d["plain_final"] = true;
    return ["text", text];
  }

  const calls = extractCalls(v, allowed, 0);
  if (calls.length) {
    d["kind"] = "calls";
    return ["calls", calls];
  }

  if (looksLikeProtocolJson(text)) {
    const v2 = extractJson(repairRawNewlines(text));
    if (v2 !== null) {
      const calls2 = extractCalls(v2, allowed, 0);
      if (calls2.length) {
        d["kind"] = "calls";
        return ["calls", calls2];
      }
    }
    const v3 = extractJson(repairBadEscapes(repairRawNewlines(text)));
    if (v3 !== null) {
      const calls3 = extractCalls(v3, allowed, 0);
      if (calls3.length) {
        d["kind"] = "calls";
        return ["calls", calls3];
      }
    }
    const v4 = extractJson(repairBareQuotes(text));
    if (v4 !== null) {
      const calls4 = extractCalls(v4, allowed, 0);
      if (calls4.length) {
        d["kind"] = "calls";
        d["repaired"] = "bare_quote";
        return ["calls", calls4];
      }
    }
    const ftext = repairTruncatedFinal(text);
    if (ftext) {
      d["proto_broken"] = true;
      d["truncated"] = true;
      d["proto_shape"] = "truncated_final_recovered";
      d["recovered_final"] = true;
      d["kind"] = "text";
      return ["text", ftext];
    }
    const fcalls = repairTruncatedCalls(text, allowed);
    if (fcalls) return truncatedResult(text, fcalls, d);
    // 诊断：解析成功但没认出调用
    const names = peekNames(v);
    d["tool_names"] = names;
    d["json_keys"] = v instanceof PyDict ? pySorted(v.keys).slice(0, 6) : [];
    if (names.length && !names.some((n) => allowed.includes(n))) {
      d["proto_shape"] = "name_rejected";
    } else if (names.length) {
      d["proto_shape"] = "no_call";
    } else {
      d["proto_shape"] = "no_candidate";
    }
  }

  if (plainFinalOn() && !looksLikeCallAttempt(v)) return plainFinalText(text, v, d);

  const t = deepestContent(v, 0);
  if (t !== null) return ["text", t];
  if (v instanceof PyDict) {
    const cv = v.get("content");
    if (typeof cv === "string") return ["text", pyStrip(cv)];
    if (cv !== null) {
      try {
        return ["text", pyDumps(cv)];
      } catch (e) {
        // Python: except Exception: pass ⇒ 继续往下兜底
      }
    }
  }
  // 兜底：只有真·协议 JSON 才算故障
  if (looksLikeProtocolJson(text)) d["proto_broken"] = true;
  return ["text", text];
}

/** parse_agent_reply_safe：兜底不许伪装成功（剥掉裸 JSON + 明说未派发 + 记 diag） */
export function parseAgentReplySafe(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
): [string, any] {
  const d: Record<string, any> = diag !== null ? diag : {};
  const [kind, val] = parseAgentReply(answer, allowed, d);
  if (kind === "calls") return [kind, val];
  const text = typeof val === "string" ? val : "";
  if (d["proto_broken"] && !d["recovered_final"]) {
    const [stripped0, did] = stripProtocolJson(text);
    if (did) {
      d["stripped"] = true;
      const note = PROTOCOL_ERROR_NOTE;
      const stripped = stripped0 ? stripped0 + "\n\n" + note : note;
      return ["text", stripped];
    }
  }
  return [kind, val];
}
