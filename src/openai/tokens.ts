// tokens.ts —— token 估算（polymas_tokens.py 逐字照搬）
//
// ⭐⭐ 口径必须和 opencode 一致：round(len(text) / 4)
//   ⚠️ 两处 Python 语义 JS 会做错：
//     ① len() 数**码点**（emoji 在 Python 里是 1 个字符，JS .length 是 2）
//     ② round() 是**银行家舍入**（round(2.5)==2、round(3.5)==4；JS Math.round(2.5)==3）
import { PyDict } from "../protocol/pyjson.ts";
import { pyLen } from "../protocol/pyjson.ts";

/** opencode 的字符→token 换算（实测自 v2.4.3 二进制：var Nj=4） */
export const CHARS_PER_TOKEN = 4;

/** Python round()：四舍六入五成双 */
export function pyRoundHalfEven(x: number): number {
  const f = Math.floor(x);
  const d = x - f;
  if (d < 0.5) return f;
  if (d > 0.5) return f + 1;
  return f % 2 === 0 ? f : f + 1;
}

/** Python estimate_tokens(text) */
export function estimateTokens(text: string | null | undefined): number {
  if (!text) return 0;
  return Math.max(0, pyRoundHalfEven(pyLen(text) / CHARS_PER_TOKEN));
}

/** Python estimate_tokens_of(parts) */
export function estimateTokensOf(parts: (string | null | undefined)[]): number {
  let s = 0;
  for (const p of parts) s += estimateTokens(p);
  return s;
}

/** Python usage_for(prompt, completion) ⇒ 键序 prompt_tokens / completion_tokens / total_tokens */
export function usageFor(
  prompt: string | null | undefined,
  completion: string | null | undefined,
): PyDict {
  const p = estimateTokens(prompt || "");
  const c = estimateTokens(completion || "");
  const d = new PyDict();
  d.set("prompt_tokens", p);
  d.set("completion_tokens", c);
  d.set("total_tokens", p + c);
  return d;
}
