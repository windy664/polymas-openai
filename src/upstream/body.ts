// body.ts —— chat body 的拼装（Upstream._build_chat_body）
//
// ⚠️ **键序就是字节序**：Python 用 dict 插入序 + json.dumps(ensure_ascii=False)，
//    分隔符是 ", " / ": " ⇒ 必须用 pyDumps + PyDict（不能用 JSON.stringify）。
// ⚠️ now / rand 必须**可注入**：Python 侧是 int(time.time()) 与 str(uuid4().int)[:10]，
//    对拍时两边要喂同一对值。
import { PyDict, PyNum, pyDumps, pyLower, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pySlice } from "../prompt/pystr.ts";
import { BIZ_CODE, SYSTEM_PROMPT, SYSTEM_PROMPT_ENV, TASK_PROMPT } from "./consts.ts";
import type { Env } from "./config.ts";

/** Python int 字面量（走 PyNum ⇒ dumps 时按 Python int 规则输出） */
function num(n: number): PyNum {
  return new PyNum(String(Math.trunc(n)));
}

/**
 * Python _system_prompt()：**每次构造 body 时**读 env（不是 import 期）。
 *   不设/空/persona/default ⇒ SYSTEM_PROMPT（现状逐字不变）
 *   task|task_first|1|on|true|yes ⇒ TASK_PROMPT
 *   custom:<文本> ⇒ 文本（空则回落 SYSTEM_PROMPT）
 *   其它任何值 ⇒ SYSTEM_PROMPT（写错不会误改行为）
 */
export function systemPrompt(env: Env = process.env as Env): string {
  const v = pyStrip(env[SYSTEM_PROMPT_ENV] ?? "");
  if (!v) return SYSTEM_PROMPT;
  const low = pyLower(v);
  if (low === "task" || low === "task_first" || low === "1" || low === "on" ||
      low === "true" || low === "yes") {
    return TASK_PROMPT;
  }
  if (low.startsWith("custom:")) {
    // ⚠️ Python 切的是**原串** v 的前 7 个字符（不是 low）
    return pyStrip(pySlice(v, 7)) || SYSTEM_PROMPT;
  }
  return SYSTEM_PROMPT;
}

export interface ChatBodyInput {
  appCode: string;
  question: string;
  model: string;
  userNid: string;
  /** 上游会话游标（空 = 不带 cleanTime 键） */
  cleanTime?: string;
  /** int(time.time()) */
  now: number;
  /** str(uuid.uuid4().int)[:10] */
  rand: string;
  env?: Env;
}

export interface ChatBodyResult {
  body: PyDict;
  /** json.dumps(body, ensure_ascii=False) 的逐字结果 */
  json: string;
  msgId: string;
}

export function buildChatBody(i: ChatBodyInput): ChatBodyResult {
  const now = Math.trunc(i.now);
  const rand = i.rand;
  const msgId = rand + "-" + now + "-" + pySlice(rand, 0, 6);

  // inner = {agentResults, cleanDate, originQuestion, fileIds, sourceQuestion}
  const inner = new PyDict();
  inner.set("agentResults", [] as PyVal[]);
  inner.set("cleanDate", "");
  inner.set("originQuestion", i.question);
  inner.set("fileIds", [] as PyVal[]);
  inner.set("sourceQuestion", i.question);

  const configMsg = new PyDict();
  configMsg.set("webRetrieve", num(1));
  configMsg.set("useTools", num(1));
  configMsg.set("model", i.model);
  configMsg.set("bizCode", BIZ_CODE);
  configMsg.set("agentInstanceId", "");
  configMsg.set("useMcp", num(0));
  configMsg.set("useAgent", num(0));
  configMsg.set("mcpNidList", [] as PyVal[]);
  // ⭐ cleanTime 只在非空时追加（追加在 configMsg **末尾**）
  if (i.cleanTime) configMsg.set("cleanTime", i.cleanTime);

  const metadata = new PyDict();
  metadata.set("fromUserNid", i.appCode);
  metadata.set("toUserNid", i.userNid);
  metadata.set("optPlatform", "Web");
  metadata.set("msgId", msgId);
  metadata.set("msgKey", rand + "_" + pySlice(rand, 0, 8) + "_" + now);
  metadata.set("msgTime", num(now));
  metadata.set("traceId", rand);
  metadata.set("redirectVisual", false);
  metadata.set("scenarioType", "DAILY_CHAT");
  metadata.set("model", i.model);
  metadata.set("prompt", systemPrompt(i.env));
  metadata.set("webRetrieve", num(1));
  metadata.set("configMsg", configMsg);
  metadata.set("metadata", inner);
  metadata.set("bizCode", BIZ_CODE);
  metadata.set("sourceOriginQuestion", i.question);

  const body = new PyDict();
  body.set("appCode", i.appCode);
  body.set("userNid", i.userNid);
  body.set("question", i.question);
  body.set("metadata", metadata);
  body.set("msgId", msgId);

  return { body, json: pyDumps(body), msgId };
}
