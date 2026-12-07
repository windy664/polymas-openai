// retry.ts —— 「上游答复不可用 ⇒ 网关内重发一次」的**触发判定**与**纠正提示**（纯函数）
//
// ⭐ 2026-12-07 用户拍板：不要让下游停住，实在用不了就**让上游重发一次**。
//    ⇒ 触发条件收窄到两类（都只判「这一轮能不能用」，不判「模型好不好」）：
//      ① 解析层拒派（proto_broken 且一个调用都没派出去）；
//      ② 派得出调用，但**有**调用缺必填参数（键缺失 / 值为空）。
//    ⚠️ 限 1 次；纠正提示**只进发给上游的 question**，绝不进客户端对话流（纪律⑦）。
import type { Call, ToolSpecs } from "../protocol/tags.ts";
import { unusableCalls } from "../protocol/usable.ts";

export interface RetryTrigger {
  /** 机器可读原因（进请求日志 retry_reason） */
  reason: string;
  /** 给上游看的人话（进纠正提示） */
  detail: string;
}

/** 这一轮要不要重发；null = 不重发 */
export function retryTriggerOf(
  diag: Record<string, unknown> | null,
  calls: Call[],
  specs: ToolSpecs,
): RetryTrigger | null {
  if (calls.length === 0) {
    if (!diag || !diag["proto_broken"]) return null; // 正常正文 ⇒ 不重发
    const shape = String(diag["proto_shape"] ?? "unknown");
    return {
      reason: "refused:" + shape,
      detail: "工具调用块没写完整（" + shape + "）",
    };
  }
  const bad = unusableCalls(calls, specs);
  if (bad.length === 0) return null;
  const parts: string[] = [];
  for (const b of bad) {
    const names = b.missing.concat(b.empty);
    parts.push(b.name + " 的必填参数 " + names.join("/") + (b.missing.length ? " 缺失" : " 为空"));
  }
  return {
    reason: "missing_required:" + bad.map((b) => b.name).join(","),
    detail: parts.join("；"),
  };
}

/**
 * 臂 + 第一轮耗时 → 这次到底重不重发（纯函数，便于判据）。
 * @param arm    brokenRetryArm 的结果：off / on / a / b
 * @param firstMs 第一轮耗时（毫秒）
 * @param capMs  retryMaxFirstMs 的结果；<=0 = 不限
 */
export function retryAllowed(arm: string, firstMs: number, capMs: number): boolean {
  if (arm !== "on" && arm !== "a") return false;
  if (capMs > 0 && firstMs > capMs) return false;
  return true;
}

/**
 * 重发用的 question = 原 question + 纠正提示（**只发给上游**）。
 * ⚠️ 不带上一次的答复原文：既省上下文，也避免模型照抄同一段坏块。
 */
export function buildRetryQuestion(question: string, trig: RetryTrigger): string {
  return question
    + "\n\n[上一次答复不能执行] " + trig.detail + "。"
    + "请重新输出完整的工具调用块：每个 <tool name=\"…\"> 必须以 </tool> 收尾，"
    + "每个必填参数都要给出非空的值。"
    + "不要解释、不要重复上一次的正文，直接重写调用块。";
}
