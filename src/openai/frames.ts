// frames.ts —— OpenAI 兼容层的**响应帧构造**（polymas_openai.py 第 2845~2931 行）
//
// ⭐ 全部是纯函数：只产出 bytes，不碰 socket、不碰上游。
// ⚠️ `created` 是 `int(time.time())` ⇒ 时钟**必须可注入**（判据要冻结时间才能逐字节对拍）。
// ⚠️ 键序必须与 Python 逐字一致：id / object / created / model / choices / usage。
import { PyDict } from "../protocol/pyjson.ts";
import { encodeUtf8Strict, pyDump, pyIntNum, type DumpVal } from "./pydump.ts";

export const FRAME_ID = "chatcmpl-polymas";
export const FRAME_OBJECT = "chat.completion.chunk";
export const FRAME_MODEL = "polymas";
/** to_openai_stream 的切块宽度（Python: re.findall(r"[\s\S]{1,40}")） */
export const STREAM_CHUNK_CHARS = 40;

export type Clock = () => number;

/** 缺省时钟（秒）。判据会注入固定值。 */
export const defaultClock: Clock = () => Date.now() / 1000;

function baseFrame(now: Clock): PyDict {
  const d = new PyDict();
  d.set("id", FRAME_ID);
  d.set("object", FRAME_OBJECT);
  d.set("created", pyIntNum(now()));
  d.set("model", FRAME_MODEL);
  return d;
}

function choiceOf(delta: PyDict, finishReason: DumpVal): PyDict {
  const c = new PyDict();
  c.set("index", 0);
  c.set("delta", delta);
  c.set("finish_reason", finishReason);
  return c;
}

function frameBytes(chunk: PyDict): Uint8Array {
  return encodeUtf8Strict("data: " + pyDump(chunk) + "\n\n");
}

/** Python _openai_chunk(piece, reasoning=False) */
export function openaiChunk(piece: string, reasoning = false, now: Clock = defaultClock): Uint8Array {
  const delta = new PyDict();
  if (reasoning) delta.set("reasoning_content", piece);
  else delta.set("content", piece);
  const chunk = baseFrame(now);
  chunk.set("choices", [choiceOf(delta, null)]);
  return frameBytes(chunk);
}

/** Python _openai_done() */
export function openaiDone(now: Clock = defaultClock): Uint8Array {
  const chunk = baseFrame(now);
  chunk.set("choices", [choiceOf(new PyDict(), "stop")]);
  return frameBytes(chunk);
}

/** Python _openai_finish(reason) */
export function openaiFinish(reason: string, now: Clock = defaultClock): Uint8Array {
  const chunk = baseFrame(now);
  chunk.set("choices", [choiceOf(new PyDict(), reason)]);
  return frameBytes(chunk);
}

/** Python _openai_usage_chunk(usage)（⚠️ choices 是**空数组**，且 usage 在 choices 之后） */
export function openaiUsageChunk(usage: DumpVal, now: Clock = defaultClock): Uint8Array {
  const chunk = baseFrame(now);
  chunk.set("choices", []);
  chunk.set("usage", usage);
  return frameBytes(chunk);
}

/**
 * Python _openai_tool_call_chunk(index, call_id, name="", arguments="")
 *
 * ⚠️ 条件字段逐分支照搬：
 *   · name 空 ⇒ 不写 name；arguments 空 ⇒ 不写 arguments
 *   · call_id 空 ⇒ 不写 id / type；func 空 ⇒ 不写 function
 */
export function openaiToolCallChunk(
  index: number,
  callId: string,
  name = "",
  args = "",
  now: Clock = defaultClock,
): Uint8Array {
  const func = new PyDict();
  if (name) func.set("name", name);
  if (args) func.set("arguments", args);
  const tc = new PyDict();
  tc.set("index", index);
  if (callId) {
    tc.set("id", callId);
    tc.set("type", "function");
  }
  if (func.keys.length > 0) tc.set("function", func);
  const delta = new PyDict();
  delta.set("tool_calls", [tc]);
  const chunk = baseFrame(now);
  chunk.set("choices", [choiceOf(delta, null)]);
  return frameBytes(chunk);
}

/**
 * Python re.findall(r"[\s\S]{1,40}", s) 的等价物。
 *
 * ⚠️⚠️ 两件事必须做对：
 *   ① **按码点**切（Python 的 . 与 [\s\S] 都吃码点；emoji 在 Python 里是 1 个字符）
 *   ② **含换行**（用 . 会静默吃掉换行 ⇒ 实测 118018 字符 → 114015）
 *   ⇒ 这里用 Array.from() 取码点，**不用 . 也不加 s 标志**。
 */
export function chunkByCodePoints(s: string, size: number = STREAM_CHUNK_CHARS): string[] {
  const cps = Array.from(s);
  const out: string[] = [];
  for (let i = 0; i < cps.length; i += size) out.push(cps.slice(i, i + size).join(""));
  return out;
}

/** Python to_openai_stream(answer) */
export function toOpenaiStream(answer: string, now: Clock = defaultClock): Uint8Array[] {
  const found = chunkByCodePoints(answer);
  // ⚠️ Python: `re.findall(...) or [answer]` ⇒ 空串时 findall 是 [] ⇒ 退化成 [""]
  const pieces = found.length > 0 ? found : [answer];
  const out: Uint8Array[] = [];
  for (const piece of pieces) out.push(openaiChunk(piece, false, now));
  out.push(openaiDone(now));
  out.push(encodeUtf8Strict("data: [DONE]\n\n"));
  return out;
}

/**
 * 流式**失败帧**（OpenAI 风格的 error 对象）。
 *
 * ⛔ 2026-12-06 用户要求：失败时**不许**往 content 里写网关说明（会被 agent 存进历史 ⇒ 污染上下文）。
 *    ⇒ 失败只走这一帧；账目（上游事件 / 异常类名 / 原始报错）只进日志。
 */
export function openaiErrorFrame(code: string, message: string): Uint8Array {
  return encodeUtf8Strict(
    "data: " + JSON.stringify({
      error: { message: message, type: "upstream_error", code: code },
    }) + "\n\n",
  );
}
