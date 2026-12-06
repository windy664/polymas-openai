// index.ts —— 协议 v2 入口：parse_agent_reply / parse_agent_reply_safe
//
// ⭐ 2026-12-06 换协议：JSON 协议（裸 JSON / ```tool_json 围栏 / ```tool:<名字> 围栏 /
//    <function=…> 标签式 / 五级修复 / 候选竞争 / 截断补齐）**整体退役**。
//    现在只认 <tool name="工具名"> 标签信封 + 自由文本参数（见 tags.ts）。
//    回滚方式：git revert 换协议那个提交。
import { PY_S_CLASS, pyStrip, pyRstrip } from "./pyjson.ts";
import { extractTagCalls, stripSpans, type ToolSpecs } from "./tags.ts";

export * from "./pyjson.ts";
export * from "./tags.ts";

/** 协议失败时给客户端的说明 —— ⚠️ 只说事实，**不教模型怎么写协议**（教写法 = 注意力税） */
export const PROTOCOL_ERROR_NOTE =
  "[网关] 这次的工具调用没有执行（内容在传输中被截断，或格式无法识别）。";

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
 * parseAgentReply：解析上游答复 ⇒ ("calls", [(name, args_json)…]) 或 ("text", 文本)
 * diag 是可观测出口；specs 是「工具名 → 参数类型」，用于把自由文本参数转成正确类型。
 */
export function parseAgentReply(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
  specs: ToolSpecs | null = null,
): [string, any] {
  const text = pyStrip(stripProviderDecoration(answer || ""));
  const d: Record<string, any> = diag !== null ? diag : {};
  setDefault(d, "kind", "text");
  setDefault(d, "proto_broken", false);
  setDefault(d, "truncated", false);
  setDefault(d, "stripped", false);

  const sp: ToolSpecs = specs !== null ? specs : new Map();
  const r = extractTagCalls(text, allowed || [], sp, d);

  if (r.calls.length) {
    d["kind"] = "calls";
    d["tag_calls"] = r.calls.length;
    return ["calls", r.calls];
  }

  if (r.blocked.length || r.truncated) {
    // ⛔ 兜底不许伪装成功：认出标签块却派发不了 ⇒ 明说 + 剥掉残片
    d["proto_broken"] = true;
    if (r.truncated) d["truncated"] = true;
    d["proto_shape"] = r.blocked.length ? r.blocked[0].reason : "truncated_tag";
    d["tool_names"] = r.blocked.map((b) => b.name).slice(0, 5);
    return ["text", stripSpans(text, r.spans)];
  }

  // 没有任何 <tool> 标签 ⇒ 整段就是回答正文
  return ["text", text];
}

/** parse_agent_reply_safe：兜底不许伪装成功（剥掉残片 + 明说未派发 + 记 diag） */
export function parseAgentReplySafe(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
  specs: ToolSpecs | null = null,
): [string, any] {
  const d: Record<string, any> = diag !== null ? diag : {};
  const [kind, val] = parseAgentReply(answer, allowed, d, specs);
  if (kind === "calls") return [kind, val];
  const text = typeof val === "string" ? val : "";
  if (d["proto_broken"]) {
    d["stripped"] = true;
    return ["text", text ? text + "\n\n" + PROTOCOL_ERROR_NOTE : PROTOCOL_ERROR_NOTE];
  }
  return [kind, val];
}