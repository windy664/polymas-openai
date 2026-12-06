// switches.ts —— 三个设备级开关（缺省值必须与 Python 版一致：全关）
//
// ⚠️ Python 版是**每次调用**读 env（不是启动时快照）⇒ 这里也必须是函数。
import { pyStrip, pyLower } from "./pyjson.ts";

export const TOOL_FENCE_ENV = "POLYMAS_TOOL_FENCE";
export const PLAIN_FINAL_ENV = "POLYMAS_PLAIN_FINAL";
export const BRACKET_COMPLETE_ENV = "POLYMAS_BRACKET_COMPLETE";

function envOn(name: string): boolean {
  // Python: (os.environ.get(ENV) or "").strip().lower() in ("1","on","true","yes")
  const v = pyLower(pyStrip(process.env[name] ?? ""));
  return v === "1" || v === "on" || v === "true" || v === "yes";
}

export function toolFenceOn(): boolean {
  return envOn(TOOL_FENCE_ENV);
}

export function plainFinalOn(): boolean {
  return envOn(PLAIN_FINAL_ENV);
}

export function bracketCompleteOn(): boolean {
  return envOn(BRACKET_COMPLETE_ENV);
}

/** ⭐ ```tool_json 围栏协议（openclaw-zero-token 风格）；缺省关 ⇒ 与 Python 逐字一致 */
export const PROTO_FENCE_ENV = "POLYMAS_TOOL_PROTO_FENCE";

export function protoFenceOn(): boolean {
  return envOn(PROTO_FENCE_ENV);
}
