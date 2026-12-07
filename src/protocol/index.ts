// index.ts —— 协议 v2 入口：parse_agent_reply / parse_agent_reply_safe
//
// ⭐ 2026-12-06 换协议：JSON 协议（裸 JSON / ```tool_json 围栏 / ```tool:<名字> 围栏 /
//    <function=…> 标签式 / 五级修复 / 候选竞争 / 截断补齐）**整体退役**。
//    现在只认 <tool name="工具名"> 标签信封 + 自由文本参数（见 tags.ts）。
//    回滚方式：git revert 换协议那个提交。
import { PY_S_CLASS, pyStrip, pyRstrip } from "./pyjson.ts";
import { extractTagCalls, stripSpans, type ToolSpecs } from "./tags.ts";
import { extractNativeCalls } from "./native.ts";
import { repairAnswer } from "./repair.ts";

export * from "./pyjson.ts";
export * from "./tags.ts";

// ⛔ 2026-12-06 用户要求：协议失败**不许**往客户端正文里写网关说明
//    （opencode / MCode 会把它当 assistant 正文存进历史 ⇒ 下一轮再喂给模型 ⇒ 污染上下文）。
//    ⇒ 失败只记 diag（进日志）；正文一个字节都不加。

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
 *
 * @param repair 是否允许 B 类「补收尾」（A 类官方 token 全角还原**总是**做，不受此参数影响）
 */
export function parseAgentReply(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
  specs: ToolSpecs | null = null,
  repair: boolean = false,
): [string, any] {
  const raw = pyStrip(stripProviderDecoration(answer || ""));
  const d: Record<string, any> = diag !== null ? diag : {};
  setDefault(d, "kind", "text");
  setDefault(d, "proto_broken", false);
  setDefault(d, "truncated", false);
  setDefault(d, "stripped", false);

  // ⭐ 2026-12-07 用户要求：协议自我修复（只修有证据的形状问题，见 repair.ts）
  //    ⚠️ 纪律③：修过必须留痕。
  const fixed = repairAnswer(raw, repair);
  if (fixed.normalized > 0) d["proto_normalized"] = fixed.normalized;
  if (fixed.fixedTags > 0 || fixed.closedArgs > 0 || fixed.closedBlocks > 0) {
    d["proto_repaired"] = {
      tags: fixed.fixedTags, args: fixed.closedArgs, blocks: fixed.closedBlocks,
    };
  }
  const text = fixed.text;

  const sp: ToolSpecs = specs !== null ? specs : new Map();
  const r = extractTagCalls(text, allowed || [], sp, d);

  if (r.calls.length) {
    d["kind"] = "calls";
    d["tag_calls"] = r.calls.length;
    // ⭐⭐ 2026-12-07 用户发现：模型写了结论正文 + 工具块时，原实现把正文**整个丢掉**
    //    （content=null）⇒ 客户端历史里没有「我已经给过结论」⇒ 下一轮它继续跑、永远停不下来。
    //    （实测近 6 小时 42 条请求共丢掉 126081 字模型正文，最大一条 9.4 万字。）
    //    ⇒ 块外正文放进 diag.answer_text，由 server 层原样交给客户端（与 tool_calls 并存）。
    d["answer_text"] = stripSpans(text, r.spans);
    return ["calls", r.calls];
  }

  // ⭐ 原生信封兜底（2026-12-07）：<tool> 一个都没解析出来时，才认各家模型的原生信封
  //    （DeepSeek DSML / Qwen-GLM <tool_call> / Kimi special token）。
  //    ⚠️ 顺序不能反：<tool> 是实测五家都听话的主路径，原生信封只是救火。
  const nv = extractNativeCalls(text, allowed || [], sp, d);
  if (nv.families.length) d["native_family"] = nv.families;
  if (nv.calls.length) {
    d["kind"] = "calls";
    d["native_calls"] = nv.calls.length;
    d["answer_text"] = stripSpans(text, nv.spans); // ⭐ 同上：块外正文不许丢
    return ["calls", nv.calls];
  }
  if (nv.blocked.length || nv.truncated) {
    // ⛔ 认出了原生信封却派发不了 ⇒ 同样不许静默当正文
    d["proto_broken"] = true;
    if (nv.truncated) d["truncated"] = true;
    d["proto_shape"] = nv.blocked.length ? nv.blocked[0].reason : "native_truncated";
    d["tool_names"] = nv.blocked.map((b) => b.name).slice(0, 5);
    return ["text", stripSpans(text, nv.spans)];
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

/** parse_agent_reply_safe：兜底不许伪装成功（剥掉残片 + 记 diag；⛔ 不再往正文拼网关说明） */
export function parseAgentReplySafe(
  answer: string,
  allowed: string[],
  diag: Record<string, any> | null = null,
  specs: ToolSpecs | null = null,
  repair: boolean = false,
): [string, any] {
  const d: Record<string, any> = diag !== null ? diag : {};
  const [kind, val] = parseAgentReply(answer, allowed, d, specs, repair);
  if (kind === "calls") return [kind, val];
  const text = typeof val === "string" ? val : "";
  if (d["proto_broken"]) {
    d["stripped"] = true;
    // ⛔ 不拼网关说明：正文只留模型自己写的内容（残片已被剥掉）
    return ["text", text];
  }
  return [kind, val];
}