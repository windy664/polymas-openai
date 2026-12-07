// build.ts —— build_plain_question / build_agent_question（与 Python 版逐字一致）
//
// ⚠️ 顺序是实测出来的：**任务在前，约束/规格在后** ⇒ 上游才照做。
// ⚠️ quest（最后一条 user）**不**进对话记录 ⇒ 不会重复出现。
import { PyDict, type PyVal } from "../protocol/pyjson.ts";
import { maxContextChars, toolBlockAtHead, toolResultChars } from "./switches.ts";
import { clipHistory, pickQuest, renderHistoryParts, textOf } from "./history.ts";
import { toolInstructions } from "./instructions.ts";
import { hasNativeHistory, histCallFormat, type ProtoFamily } from "./family.ts";
import { renderKimiNativeHistory, kimiSystemNote } from "./kimixtml.ts";
import type { ToolSpecs } from "../protocol/tags.ts";
import { pyLen, pySlice, pyStr, pyTruthy } from "./pystr.ts";

function asMessages(messages: PyVal): PyVal[] {
  if (!Array.isArray(messages)) {
    throw new Error("build_*: messages 必须是 list（Python 侧会 TypeError）");
  }
  return messages;
}

/** build_plain_question：不带工具清单、不带输出协议 */
export function buildPlainQuestion(
  messages: PyVal,
  quest: string,
  forwardSystem: boolean = false,
  noHistory: boolean = false,
): string {
  const msgs = asMessages(messages);
  const [lastUser] = pickQuest(msgs, "");
  // ⭐ 空闲清历史（2026-12-07）：这一轮不渲染对话记录，只发当前任务
  const parts = noHistory ? [] : renderHistoryParts(msgs, lastUser, forwardSystem);

  const NL = "\n";
  const out: string[] = [];
  if (parts.length) {
    const [head, tail, omitted] = clipHistory(parts, maxContextChars());
    const kept = head.slice();
    if (omitted) kept.push("[…中间省略 " + String(omitted) + " 字…]");
    for (const t of tail) kept.push(t);
    out.push("<对话记录>" + NL + kept.join(NL) + NL + "</对话记录>" + NL);
  }
  out.push("当前任务：" + quest);
  return out.join("");
}

export interface AgentBuildOpts {
  /** true ⇒ 上游是 kimi 时把历史渲染成原生 XTML（缺省 false = 现状逐字不变） */
  kimiNativeHistory?: boolean;
  allowed?: string[];
  specs?: ToolSpecs;
  /** 原生历史路径的可观测出口（纪律③：退回 legacy 必须留痕） */
  diag?: Record<string, unknown>;
  /** ⭐ 空闲清历史（2026-12-07）：true ⇒ 这一轮不渲染任何历史（含原生 XTML 与上一步工具返回） */
  noHistory?: boolean;
}

/** build_agent_question：对话记录 + 当前任务 + 工具清单 + 输出格式 */
export function buildAgentQuestion(
  messages: PyVal,
  tools: PyVal,
  quest: string,
  forwardSystem: boolean = false,
  envExtra: string = "",
  family: ProtoFamily = "",
  opts: AgentBuildOpts = {},
): string {
  const msgs = asMessages(messages);
  const [lastUser] = pickQuest(msgs, "");
  const diag = opts.diag ?? {};
  // ⭐ 2026-12-07 用户要求：kimi 时把**历史**转成原生 XTML（只转历史；工具清单与输出格式不动）
  let native: string[] | null = null;
  if (opts.kimiNativeHistory === true && hasNativeHistory(family) && opts.noHistory !== true) {
    native = renderKimiNativeHistory(
      msgs, lastUser, forwardSystem, opts.allowed ?? [], opts.specs ?? new Map(), diag, tools);
    if (native === null && !diag["kimi_hist_fallback"]) diag["kimi_hist_fallback"] = "unknown";
  }
  // ⭐ 2026-12-07：历史里的工具调用按家族呈现（deepseek ⇒ 官方 DSML 调用块）。
  //    ⛔ 查表，不许在调用方写 family 字面量（旧实现写死 kimi ⇒ 只做了一半）。
  const parts = (native === null && opts.noHistory !== true)
    ? renderHistoryParts(msgs, lastUser, forwardSystem, histCallFormat(family)) : [];

  let toolTail = false;
  if (msgs.length && opts.noHistory !== true) {
    const last = msgs[msgs.length - 1];
    const roleV = last instanceof PyDict ? last.get("role") : null;
    const role = pyTruthy(roleV) ? pyStr(roleV as PyVal) : "";
    toolTail = role === "tool" || role === "function";
  }

  const out: string[] = [];
  if (native !== null) {
    // ⭐ 原生路径：每条消息一块（官方形状自带 <|end_of_msg|>），裁剪仍是**消息边界原子**的
    // ⭐⭐ 但**工具声明块不参与裁剪**（2026-12-07 CI 抓到）：它等价于官方 system 段的
    //    render_tools——裁掉它模型就不知道有哪些工具/参数。声明块恒在最前，先扣掉再裁消息。
    if (native.length) {
      const decl2 = native.filter((b) => b.indexOf('type="tool-declare"') >= 0);
      const msgs2 = native.filter((b) => b.indexOf('type="tool-declare"') < 0);
      const [head2, tail2, omitted2] = clipHistory(msgs2, maxContextChars());
      const kept2 = decl2.slice();
      for (const t of head2) kept2.push(t);
      if (omitted2) kept2.push(kimiSystemNote("[…中间省略 " + String(omitted2) + " 字…]"));
      for (const t of tail2) kept2.push(t);
      out.push(kept2.join(""));
    }
  } else if (parts.length) {
    const [head, tail, omitted] = clipHistory(parts, maxContextChars());
    const kept = head.slice();
    if (omitted) kept.push("[…中间省略 " + String(omitted) + " 字…]");
    for (const t of tail) kept.push(t);
    out.push("<对话记录>\n" + kept.join("\n") + "\n</对话记录>\n");
  }

  out.push("当前任务：" + quest);
  // ⭐⭐⭐ 环境信息（可选；默认不注入 ⇒ 生产行为不变）
  if (envExtra) out.push(envExtra);
  if (toolTail) {
    // ⭐ 2026-12-06 用户要求「尊重原生消息」：上一步工具返回**缺省原样**
    //   （原来硬砍 2000 字且**静默**，砍掉的正是最新鲜的上下文）；
    //   要截断用 POLYMAS_TOOL_RESULT_CHARS，且必带「已截断」标记。
    // ⭐ 原生历史模式下它已经作为 role="tool" 消息块渲染 ⇒ 这里不再重复正文（只留判断指令）
    if (native === null) {
      const rawTail = textOf(msgs[msgs.length - 1]);
      const tailCap = toolResultChars();
      const shownTail = tailCap > 0 && pyLen(rawTail) > tailCap
        ? pySlice(rawTail, 0, tailCap) + "…（已截断，原 " + String(pyLen(rawTail)) + " 字）"
        : rawTail;
      out.push("\n\n上一步的工具返回：\n" + shownTail);
    }
    // ⭐ 协议 v2：没有 action=final 这回事了，够了就直接写正文
    const tailFinal = "直接写最终回答";
    out.push(
      "\n\n判断这个结果够不够完成任务：够了就" + tailFinal + "；" +
        "没够就继续调用工具做下一步（换工具、换参数都行，" +
        "但不要重复调用刚才那个工具的同一组参数）。",
    );
  }
  // ⚠️ 首轮绝对不能加「直接给出最终回答（action=final）」！

  const ins = toolInstructions(tools, family);
  if (ins) {
    if (toolBlockAtHead()) {
      // ⭐ 工具块放整个提问最前面（<对话记录> 之前）
      out.unshift(ins + "\n\n");
    } else {
      out.push("\n\n" + ins);
    }
  }
  return out.join("");
}
