// history.ts —— 对话记录拼装（_text_of / tool_call_summary / clip_history /
//   _is_toolish_user_text / pick_quest / format_env_facts）
//
// ⚠️ 语义坑：
//   ① `len(p)` / `[:200]` / `[:60]` 全是码点
//   ② `int(limit * ratio)` 是**向零截断**（不是 floor，也不是 round）
//   ③ `m.get("role") or ""` 是 Python 真值（0 / False / "" 都落成 ""）
//   ④ `str(args)`：arguments 若不是字符串要按 Python repr
//   ⑤ 裁剪是**消息边界原子**的（不切碎单条），头尾都留 + 报省略字数
import { PyDict, type PyVal } from "../protocol/pyjson.ts";
import { contextHeadRatio, histCallArgsChars, histToolChars, questRealUserOn } from "./switches.ts";
import { pyLen, pyLstrip, pySlice, pyStr, pyStrip, pyTruthy } from "./pystr.ts";

/** _text_of：content 是字符串或多模态数组 */
export function textOf(msg: PyVal): string {
  if (!(msg instanceof PyDict)) throw new Error("_text_of: msg 必须是 dict（Python 侧会 AttributeError）");
  const c = msg.get("content");
  if (typeof c === "string") return pyStrip(c);
  if (Array.isArray(c)) {
    const parts: string[] = [];
    for (const it of c) {
      if (it instanceof PyDict) {
        const t = it.get("text");
        if (typeof t === "string") parts.push(t);
      }
    }
    return pyStrip(parts.join("\n"));
  }
  return "";
}

/** tool_call_summary：assistant 消息上的工具调用摘要（取不到返回 null） */
export function toolCallSummary(msg: PyVal): string | null {
  if (!(msg instanceof PyDict)) return null;
  const arr = msg.get("tool_calls");
  if (!Array.isArray(arr)) return null;
  const parts: string[] = [];
  // ⭐ 2026-12-06 用户要求「尊重原生消息」：
  //   · **全部** tool_calls 都渲染（原来只取前 4 个，其余静默丢掉）；
  //   · 参数**缺省原样**（原来无条件砍到 200 字且不带标记 ⇒ 生产实测 27 条里 22 条是半截 JSON）；
  //   · 要截断用 POLYMAS_HIST_CALL_ARGS_CHARS，且必带「已截断」标记。
  const cap = histCallArgsChars();
  for (const tc of arr) {
    if (!(tc instanceof PyDict)) continue;
    const f = tc.get("function");
    if (!(f instanceof PyDict)) continue;
    const nameV = f.get("name");
    const name = pyTruthy(nameV) ? pyStr(nameV as PyVal) : "?";
    const argsV = f.get("arguments");
    const args = pyTruthy(argsV) ? pyStr(argsV as PyVal) : "";
    let shown = args;
    if (cap > 0 && pyLen(args) > cap) {
      shown = pySlice(args, 0, cap) + "…（已截断，原 " + String(pyLen(args)) + " 字）";
    }
    parts.push("调用工具 " + name + "，参数 " + shown);
  }
  return parts.length ? parts.join("；") : null;
}

/**
 * clip_history ⇒ [head, tail, omitted]
 * ⭐⭐ 不切碎单条消息（上游看到半句话会自己补 ⇒ 幻觉）；头尾都留。
 */
export function clipHistory(
  parts: string[],
  limit: number,
  headRatio?: number | null,
): [string[], string[], number] {
  if (!parts.length) return [[], [], 0];
  let ratio = headRatio === undefined || headRatio === null ? contextHeadRatio() : headRatio;
  ratio = Math.max(0.0, Math.min(1.0, ratio));
  let total = 0;
  for (const p of parts) total += pyLen(p);
  total += Math.max(0, parts.length - 1);
  if (limit <= 0 || total <= limit) return [parts.slice(), [], 0];
  const headBudget = Math.trunc(limit * ratio);
  const tailBudget = limit - headBudget;
  const head: string[] = [];
  let used = 0;
  let i = 0;
  while (i < parts.length) {
    const c = pyLen(parts[i]) + (head.length ? 1 : 0);
    if (used + c > headBudget) break;
    head.push(parts[i]);
    used += c;
    i += 1;
  }
  const tail: string[] = [];
  let usedT = 0;
  let j = parts.length - 1;
  while (j >= i) {
    const c = pyLen(parts[j]) + (tail.length ? 1 : 0);
    if (usedT + c > tailBudget) break;
    tail.unshift(parts[j]);
    usedT += c;
    j -= 1;
  }
  const omitted = Math.max(0, total - (used + usedT));
  return [head, tail, omitted];
}

/** _is_toolish_user_text：这条 user 消息其实是工具输出 / 会话摘要 */
export function isToolishUserText(t: string): boolean {
  const s = pySlice(pyLstrip(t || ""), 0, 60);
  return s.startsWith("<background-result") || s.startsWith("<conversation-checkpoint");
}

/** pick_quest ⇒ [下标, 任务文本] */
export function pickQuest(messages: PyVal, fallback: string = ""): [number, string] {
  const msgs: PyVal[] = Array.isArray(messages) ? messages : [];
  const idxs: number[] = [];
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    const roleV = m instanceof PyDict ? m.get("role") : null;
    const role = pyTruthy(roleV) ? pyStr(roleV as PyVal) : "";
    if (role === "user" && textOf(m)) idxs.push(i);
  }
  if (!idxs.length) return [-1, fallback];
  if (questRealUserOn()) {
    const real = idxs.filter((i) => !isToolishUserText(textOf(msgs[i])));
    if (real.length) {
      const i = real[real.length - 1];
      return [i, textOf(msgs[i])];
    }
  }
  const i = idxs[idxs.length - 1];
  return [i, textOf(msgs[i])];
}

const LABEL_MAP: Record<string, string> = {
  system: "系统设定",
  developer: "系统设定",
  assistant: "助手",
  tool: "工具结果",
  function: "工具结果",
};

/** 历史渲染（build_plain_question / build_agent_question 共用） */
export function renderHistoryParts(
  messages: PyVal[],
  lastUser: number,
  forwardSystem: boolean,
): string[] {
  const parts: string[] = [];
  for (let i = 0; i < messages.length; i++) {
    if (i === lastUser) continue;
    const m = messages[i];
    const t = textOf(m);
    const callSummary = toolCallSummary(m);
    if (!t) {
      // assistant 的工具调用没有 content，但要带上
      if (callSummary) parts.push("[助手] " + callSummary);
      continue;
    }
    const roleV = m instanceof PyDict ? m.get("role") : null;
    const role = pyTruthy(roleV) ? pyStr(roleV as PyVal) : "";
    if ((role === "system" || role === "developer") && !forwardSystem) continue;
    let label = Object.prototype.hasOwnProperty.call(LABEL_MAP, role) ? LABEL_MAP[role] : "用户";
    if (label === "用户" && questRealUserOn() && isToolishUserText(t)) label = "工具结果";
    // ⭐ 历史里的工具结果逐条截断（缺省 0 = 不截断 ⇒ 现状逐字不变）
    const cap = histToolChars();
    let body = t;
    if (cap > 0 && (role === "tool" || role === "function") && pyLen(t) > cap) {
      body = pySlice(t, 0, cap) + "…（已截断，原 " + String(pyLen(t)) + " 字）";
    }
    parts.push("[" + label + "] " + body);
    // ⭐ 2026-12-06：assistant **同时**有正文和 tool_calls 时，两样都要给模型
    //   （原来只渲染正文，工具调用被静默丢掉）。
    if (callSummary) parts.push("[助手] " + callSummary);
  }
  return parts;
}

/** format_env_facts：把环境事实渲染成一小段「只读事实」（不是指令） */
export function formatEnvFacts(facts: Map<string, string>, extra: string = ""): string {
  if (facts.size === 0 && !extra) return "";
  const lines: string[] = [];
  const wd = facts.get("Working directory") || facts.get("Primary working directory");
  if (wd) lines.push("- 当前工作目录：" + wd);
  const plat = facts.get("Platform");
  if (plat) lines.push("- 平台：" + plat);
  if (facts.get("Is directory a git repo")) lines.push("- 当前目录**不是** git 仓库");
  for (const [k, v] of facts) {
    if (k === "Working directory" || k === "Platform" || k === "Is directory a git repo") continue;
    const low = k.toLowerCase();
    if (low.startsWith("prefer") && low.includes("tmp")) lines.push("- " + k + ": " + v);
  }
  if (extra) lines.push(extra);
  if (!lines.length) return "";
  return (
    "\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n" +
    lines.join("\n") +
    "\n"
  );
}
