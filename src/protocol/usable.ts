// usable.ts —— 派发前判「这个工具调用能不能用」（纯函数，2026-12-07）
//
// ⭐ 为什么单独一个模块：2026-12-07 生产实证，解析器**成功**派发的调用里仍有一部分
//    是「不可用」的 —— 必填参数缺键或值为空（例如 {"path": ""} 的 write）。
//    这类调用派给客户端只会换来一次工具报错；用户的要求是「实在用不了就上游重发一次」
//    ⇒ 这里只负责**判定**，重试与收口在 server/ 层。
//
// ⚠️ 判定口径（只按实证，别扩大）：
//    · 只看工具声明里的 **required**（缺键 / 值为 null / 值为空串 ⇒ 不可用）；
//    · 参数 JSON 解析不出来 ⇒ **不判**（那是解析层的职责，别在这里制造新的拒派）；
//    · 工具没有声明 required ⇒ 一律视为可用（宁可放过，不可误判）。
import type { Call, ToolSpecs } from "./tags.ts";

export interface Unusable {
  /** 在 calls 里的下标 */
  idx: number;
  name: string;
  /** required 里**根本没出现**的参数名 */
  missing: string[];
  /** required 里出现了但值为 null / undefined / 空串的参数名 */
  empty: string[];
}

/** 逐个调用判可用性；返回所有不可用的（空数组 = 全部可用） */
export function unusableCalls(calls: Call[], specs: ToolSpecs): Unusable[] {
  const out: Unusable[] = [];
  for (let i = 0; i < calls.length; i++) {
    const pair = calls[i];
    if (!Array.isArray(pair) || pair.length < 2) continue;
    const name = String(pair[0]);
    const argsJson = String(pair[1]);
    const spec = specs.get(name);
    if (!spec || !Array.isArray(spec.required) || spec.required.length === 0) continue;
    let parsed: unknown;
    try {
      parsed = JSON.parse(argsJson);
    } catch {
      continue; // ⛔ 解析不出来不判（不是本模块职责）
    }
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) continue;
    const rec = parsed as Record<string, unknown>;
    const missing: string[] = [];
    const empty: string[] = [];
    for (const k of spec.required) {
      if (!Object.prototype.hasOwnProperty.call(rec, k)) {
        missing.push(k);
        continue;
      }
      const v = rec[k];
      if (v === null || v === undefined) {
        empty.push(k);
        continue;
      }
      if (typeof v === "string" && v.trim() === "") empty.push(k);
    }
    if (missing.length > 0 || empty.length > 0) {
      out.push({ idx: i, name: name, missing: missing, empty: empty });
    }
  }
  return out;
}
