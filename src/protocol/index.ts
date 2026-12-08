// index.ts —— 协议 v2 入口：parse_agent_reply / parse_agent_reply_safe
//
// ⭐ 2026-12-06 换协议：JSON 协议（裸 JSON / ```tool_json 围栏 / ```tool:<名字> 围栏 /
//    <function=…> 标签式 / 五级修复 / 候选竞争 / 截断补齐）**整体退役**。
//    现在只认 <tool name="工具名"> 标签信封 + 自由文本参数（见 tags.ts）。
//    回滚方式：git revert 换协议那个提交。
import { PY_S_CLASS, pyStrip, pyRstrip } from "./pyjson.ts";
import { extractTagCalls, stripAllTagBlocks, stripDanglingTags, stripSpans, type Call, type ToolSpecs } from "./tags.ts";
import { extractNativeCalls } from "./native.ts";
import { recoverBareCalls } from "./bareargs.ts";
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

  // ⭐⭐ 2026-12-07 用户拍板：入向**并联全收** ——
  //    「上游给你的不论什么协议，你都收，然后根据我们所有的协议库直接解析就行」。
  //    ⇒ 三个协议库（<tool> 标签 / 各家原生信封 / 裸参数签名反推）**都跑**，
  //      只要库里解析出可派发的调用就派发；**不因为另一个库认不出或拒派就把整轮判成坏**。
  //    （旧实现是串行 fallback：<tool> 一有调用就 return，原生信封里的其余调用跟着丢。）
  const r = extractTagCalls(text, allowed || [], sp, d);
  const nv = extractNativeCalls(text, allowed || [], sp, d);
  if (nv.families.length) d["native_family"] = nv.families;

  // 合并去重：同名 + 参数逐字相同 ⇒ 只留一份（模型混写时两边会认出同一个调用）
  const merged: Call[] = [];
  const seenKeys = new Set<string>();
  for (const c of r.calls.concat(nv.calls)) {
    const key = String(c[0]) + "\u0000" + String(c[1]);
    if (seenKeys.has(key)) continue;
    seenKeys.add(key);
    merged.push(c);
  }
  if (merged.length) {
    d["kind"] = "calls";
    if (r.calls.length) d["tag_calls"] = r.calls.length;
    if (nv.calls.length) d["native_calls"] = nv.calls.length;
    // ⭐⭐ 2026-12-07 用户发现：模型写了结论正文 + 工具块时，原实现把正文**整个丢掉**
    //    （content=null）⇒ 客户端历史里没有「我已经给过结论」⇒ 下一轮它继续跑、永远停不下来。
    //    （实测近 6 小时 42 条请求共丢掉 126081 字模型正文，最大一条 9.4 万字。）
    //    ⇒ 块外正文放进 diag.answer_text，由 server 层原样交给客户端（与 tool_calls 并存）。
    d["answer_text"] = stripAllTagBlocks(stripSpans(text, r.spans.concat(nv.spans)));
    // ⛔ 纪律③：这一轮有调用可派发，但**尾部还有一块没闭合**（被当残片剥掉）——
    //    不许静默：让日志看得见「还有一次调用被丢了」。
    if (nv.truncated) d["native_tail_truncated"] = 1;
    if (r.truncated) d["tag_tail_truncated"] = 1;
    return ["calls", merged];
  }
  if (nv.blocked.length || nv.truncated) {
    // ⛔ 认出了原生信封却派发不了 ⇒ 同样不许静默当正文
    d["proto_broken"] = true;
    if (nv.truncated) d["truncated"] = true;
    d["proto_shape"] = nv.blocked.length ? nv.blocked[0].reason : "native_truncated";
    d["tool_names"] = nv.blocked.map((b) => b.name).slice(0, 5);
    return ["text", stripAllTagBlocks(stripSpans(text, nv.spans))];
  }

  if (r.blocked.length || r.truncated) {
    // ⛔ 兜底不许伪装成功：认出标签块却派发不了 ⇒ 明说 + 剥掉残片
    d["proto_broken"] = true;
    if (r.truncated) d["truncated"] = true;
    d["proto_shape"] = r.blocked.length ? r.blocked[0].reason : "truncated_tag";
    d["tool_names"] = r.blocked.map((b) => b.name).slice(0, 5);
    return ["text", stripAllTagBlocks(stripSpans(text, r.spans))];
  }

  // ⭐⭐ 2026-12-07 转换层兜底（用户指出 deepseek 信封没转成 openai）：
  //    认不出任何调用、也没有 blocked/truncated，但答复里**确实有配对的参数标签**
  //    （<arg…>…</arg…> / <parameter …>…</parameter>）⇒ 模型是想调工具、只是外壳丢了
  //    （生产实证 12-07 14:42:08 deepseek-v4.1-flash：裸 <arg key="…" string="true">…</arg>）
  //    ⇒ 判协议坏（走「不下发 + 原样重发」），**绝不许静默当正文**。
  //    ⛔ 三条硬条件防止误伤正文里的「提到」：
  //       ① 必须有配对收尾；② 属性值必须是真实标识符（<parameter name=…> 这种带省略号的不算）；
  //       ③ 不能落在反引号里（摘要里写 `<parameter name=…>` 是提及，不是调用）。
  const trace = traceTagOf(text);
  if (trace !== "") {
    d["proto_shape"] = "trace_no_call";
    d["proto_trace"] = trace;
    // ⭐⭐ 2026-12-07 转换层重建（用户要求「修转换层本身，不许逐形状打补丁」）：
    //    外壳丢了，但参数名集合还在 ⇒ 拿它当**签名**去匹配客户端下发的 tools schema，
    //    唯一命中就重建调用（生产实证 15:13:55 deepseek：{description,timeout_ms,code} ⇒ run_code）。
    const rec = recoverBareCalls(text, allowed || [], sp, d);
    d["bare_keys"] = rec.keys.slice(0, 8);
    if (rec.calls.length) {
      d["kind"] = "calls";
      d["bare_calls"] = rec.calls.length;
      d["proto_recovered"] = "bare_args";
      d["proto_broken"] = false;
      d["answer_text"] = stripAllTagBlocks(stripSpans(text, rec.spans)); // ⭐ 块外正文不许丢（残片一并剥）
      return ["calls", rec.calls];
    }
    // ⛔ 重建不出来也**不许 502**（2026-12-07 15:13 生产事故：deepseek 因此完全不可用）：
    //    降级成「剥掉裸参数残片 + 正文照发」，日志留痕 proto_broken / proto_rescue / proto_degraded。
    //    ⭐ proto_degraded 是 server 层的闸：它决定这一轮**不下发成错误**，而不是「静默伪装成功」。
    d["proto_broken"] = true;
    d["proto_rescue"] = rec.reason;
    d["proto_degraded"] = true;
    // 只有「参数名确实落在某个工具的 schema 里」才敢剥（那确实是调用意图）；
    // 连 schema 都不沾边的，多半是正文里的提及 ⇒ 一个字节都不动（text_untouched 判据靠这条）。
    return ["text", rec.matched ? stripAllTagBlocks(stripSpans(text, rec.spans)) : text];
  }

  // 没有任何 <tool> 标签 ⇒ 整段就是回答正文 ⛔ 一个字都不动
  //   （2026-12-08 CI 抓到：对纯正文也做残片清理，会把「正文里讨论标签」误剥）
  return ["text", text];
}

// ⚠️⚠️ 2026-12-08 真实语料回归抓到：上游病态输出（`type="string"` 重复几百次）**通篇没有 `>`**，
//   旧正则要求 `>` ⇒ 只有靠末尾水印的 `<br/>` 才误匹配到，去掉水印后 traceTagOf 就返回 ""
//   ⇒ 有调用意图却**完全静默**（当正文回给用户）。
//   ⇒ 不要求 `>`；属性区限长 2000 防贪婪回溯（旧 `[^>]*` 会吞掉 10 万字符）。
const TRACE_OPEN_RE = new RegExp("<(arg[a-z]*|parameter)\\b([^>]{0,2000})", "gi");
const TRACE_ATTR_RE = /\b(?:name|key)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/i;
const TRACE_IDENT_RE = /^[A-Za-z_][A-Za-z0-9_.-]*$/;

/**
 * 找到一处「真调用意图」的参数**开**标签 ⇒ 返回标签名；没有 ⇒ ""
 * ⛔ 三条硬条件（防止误伤正文里的「提到」）：
 *   ① 标签名必须是 arg… / parameter（收尾标签不算）；
 *   ② 属性 name/key 的值必须是**真实标识符**（name=… 这种带省略号的不算）；
 *   ③ 不能落在反引号里（摘要里把标签写在反引号内 = 提及，不是调用）。
 * ⭐ 不要求配对收尾：生产实证 12-07 11:31:38 的参数根本没闭合，也必须判坏（不许静默）。
 */
export function traceTagOf(text: string): string {
  if (!text) return "";
  TRACE_OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = TRACE_OPEN_RE.exec(text)) !== null) {
    const attrs = m[2] || "";
    const am = TRACE_ATTR_RE.exec(attrs);
    if (am === null) continue;
    const val = am[1] !== undefined ? am[1] : (am[2] !== undefined ? am[2] : (am[3] || ""));
    if (!TRACE_IDENT_RE.test(val)) continue;
    let ticks = 0;
    for (let i = 0; i < m.index; i++) if (text[i] === "\u0060") ticks += 1;
    if (ticks % 2 === 1) continue;
    return String(m[1]).toLowerCase();
  }
  return "";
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