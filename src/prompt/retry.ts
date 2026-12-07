// retry.ts —— 「上游答复不可用 ⇒ 把**同一个请求**重发一次」的**触发判定**（纯函数）
//
// ⭐ 2026-12-07 用户拍板：不要让下游停住，实在用不了就**让上游重发一次**。
//    ⇒ 触发条件收窄到两类（都只判「这一轮能不能用」，不判「模型好不好」）：
//      ① 解析层拒派（proto_broken 且一个调用都没派出去）；
//      ② 派得出调用，但**有**调用缺必填参数（键缺失 / 值为空）。
//    ⚠️ 限 1 次。
//    ⛔⛔ 2026-12-07 用户明确纠正：**不许往 question 里追加任何纠正提示**——
//       那样会干扰上游的上下文。重发 = 把**逐字相同的请求**再发一次，仅此而已。
//    ⭐ 顺序：**先修**（src/protocol/repair.ts，在解析里先跑），**修不好才重发**。
import type { Call, ToolSpecs } from "../protocol/tags.ts";
import { unusableCalls } from "../protocol/usable.ts";

export interface RetryTrigger {
  /** 机器可读原因（进请求日志 retry_reason） */
  reason: string;
  /** 给人看的说明（**只进日志**，绝不进发给上游的 question，也不进客户端流） */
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

// ⛔ 2026-12-07 用户明确纠正：原来这里有个 buildRetryQuestion（往 question 尾部追加纠正提示）
//    —— 已删除。重发就是**原样再发一次**，一个字节都不许加。
