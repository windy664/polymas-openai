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
  upstreamEmpty = false,
): RetryTrigger | null {
  if (calls.length === 0) {
    if (diag && diag["proto_broken"]) {
      const shape = String(diag["proto_shape"] ?? "unknown");
      return {
        reason: "refused:" + shape,
        detail: "工具调用块没写完整（" + shape + "）",
      };
    }
    // ⭐ 2026-12-07 生产实证：上游对长上下文偶发「静默 180 秒后关流」——requests.jsonl
    //    14 条精确 180.1~180.5s、零事件、零首字节、proto_broken=0，网关当正常 EOF 记成
    //    空答复，而 broken_retry 一次都没兜住（原先不在触发条件里）。
    //    ⇒「上游这一轮没给任何内容」原样重发一次；正常正文（false）行为逐字不变。
    if (upstreamEmpty) {
      return { reason: "upstream_empty", detail: "上游这一轮没给任何内容" };
    }
    return null; // 正常正文 ⇒ 不重发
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
/**
 * 该触发原因最多重发几次（2026-12-13 用户要求）。
 *
 * ⭐ 原生调用被上游**写断**（`refused:native_truncated` / `refused:native_no_name` …）是**随机**退化：
 *   同样的输入下一轮常常就好，与内容无关 ⇒ 值得多给一次。
 *   其余原因（缺必填参数 / 空答复）仍是 1 次 —— 那两类重发一次没救回来，多半重发第二次也没用。
 */
export function maxRetriesFor(reason: string | null): number {
  if (reason && reason.indexOf("refused:native_") === 0) return 2;
  return 1;
}

export function retryAllowed(arm: string, firstMs: number, capMs: number): boolean {
  if (arm !== "on" && arm !== "a") return false;
  if (capMs > 0 && firstMs > capMs) return false;
  return true;
}

/**
 * 重发以后「这一轮算不算可用」（纯函数，进日志 retry_ok）。
 *
 * ⭐ 2026-12-07 用户要求把「上游零内容」纳入重发 ⇒ retry_ok 不能再只认 tool_calls：
 *    重发拿到**非空正文**也算救回来了；拿到可用调用也算；调用缺参/仍然空正文才算失败。
 * @param kind          解析结果类型：calls / text
 * @param calls         kind === calls 时的调用数组（text 可传 []）
 * @param specs         工具 schema（用于 unusableCalls）
 * @param textNonEmpty  kind === text 时，上游正文去空白后是否非空
 * @param protoBroken   这一轮协议是否坏（proto_broken）⇒ 文本不算救回
 */
export function retryOkFor(
  kind: string,
  calls: Call[],
  specs: ToolSpecs,
  textNonEmpty: boolean,
  protoBroken = false,
): number {
  if (kind === "calls") return unusableCalls(calls, specs).length === 0 ? 1 : 0;
  // ⭐⭐ 2026-12-07 用户要求：协议坏（模型本来要调工具、块没写完整）时，拿到正文**不算**救回
  //    —— 那正是「只发文本、没有工具调用」，必须记成失败（生产 14:02/14:04 两条就是这么被记成 1 的）。
  if (protoBroken) return 0;
  return textNonEmpty ? 1 : 0;
}

// ⛔ 2026-12-07 用户明确纠正：原来这里有个 buildRetryQuestion（往 question 尾部追加纠正提示）
//    —— 已删除。重发就是**原样再发一次**，一个字节都不许加。
