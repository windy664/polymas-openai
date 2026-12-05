// cap.ts —— Python reasoning_cap()（polymas_log.py 第 78~87 行）
//
// ⭐ Python 侧是「懒导入 polymas_agent，读它的 MAX_REASONING_CHARS」；
//   TS 侧没有 polymas_agent ⇒ 用**可注入的 provider** 保持「单一真相源在别处」的语义：
//   拿不到（provider 抛 / 返回 0）就返回 0（= 不判断封顶）。
import { PyNum } from "../protocol/pyjson.ts";
import { pyIntOrZero } from "./format.ts";

let provider: () => number = () => 0;

export function setReasoningCapProvider(fn: () => number): void {
  provider = fn;
}

export function resetReasoningCapProvider(): void {
  provider = () => 0;
}

/** Python: int(getattr(polymas_agent, "MAX_REASONING_CHARS", 0) or 0)，异常 ⇒ 0 */
export function reasoningCap(): bigint {
  try {
    return pyIntOrZero(new PyNum(String(provider() || 0)));
  } catch {
    return 0n;
  }
}
