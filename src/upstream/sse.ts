// sse.ts —— Upstream._chat_events 的 SSE 解析（**唯一一份**，一次性/流式共用）
//
// ⚠️ 逐条对齐 Python：
//  ① 行切分 = **只在 0x0A**（Python 是 for raw in resp ⇒ readline；CR 不是边界，
//     靠后面的 strip() 去掉）⇒ 一个 data 行被 TCP 切成两半也必须**拼回一行**
//  ② **逐行** decode(utf-8, replace)（不是整缓冲解码）
//  ③ 触发条件是「**空行 且 ev 为真**」—— ev 为空串（event: 后面没内容）不触发
//  ④ **先解析再清空**（反过来 ⇒ json.loads("") 恒失败 ⇒ 永远不 yield）
//  ⑤ 解析失败 ⇒ ev/data 复位后 continue（**不 yield**）
//  ⑥ 空行触发时 data 为空 ⇒ json.loads("") 失败 ⇒ 同样复位跳过
//  ⑦ 事件名**大小写敏感**：只有 ANSWER/REASONING/OUT_COMPLETE 走专用分支，
//     其它（含小写 answer）落 else ⇒ yield (name, text) —— 小写 answer 在
//     _chat_once 里**照样**会被当成 answer 累加（Python 的真实行为）
//  ⑧ 载荷不是 dict ⇒ Python 在 try 之外调 o.get ⇒ AttributeError **向上抛**，
//     整条流中断（不是跳过）
import { PyDict, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pySlice } from "../prompt/pystr.ts";
import { pyDecodeUtf8Replace } from "./pytext.ts";

export type SseEvent = [string, string];

/** 载荷不是 dict（Python: AttributeError: 'list' object has no attribute 'get'） */
export function nonDictPayloadError(): Error {
  const e = new Error("AttributeError: 非 dict 载荷没有 .get");
  (e as { code?: string }).code = "non_dict_payload";
  return e;
}

export function isNonDictPayloadError(e: unknown): boolean {
  return e instanceof Error && (e as { code?: string }).code === "non_dict_payload";
}

export interface SseParser {
  /** 喂一块字节（TCP 分块）；完整行立刻处理 */
  feed(chunk: Uint8Array): void;
  /** EOF：把残留的半行也当一行处理（Python readline 在 EOF 返回残余字节） */
  flush(): void;
  /** 取走已产生的事件（抛错前产生的也在这里） */
  drain(): SseEvent[];
  /** 调试用：当前累积状态 */
  snapshot(): { ev: string | null; data: string[] };
}

export function createSseParser(): SseParser {
  let buf: number[] = [];
  let ev: string | null = null;
  let data: string[] = [];
  let pending: SseEvent[] = [];

  function handleLine(raw: number[]): void {
    // ⚠️ Python: raw.decode("utf-8", "replace").strip()
    const line = pyStrip(pyDecodeUtf8Replace(Uint8Array.from(raw)));
    if (line.startsWith("event:")) {
      ev = pyStrip(pySlice(line, 6));
    } else if (line.startsWith("data:")) {
      data.push(pyStrip(pySlice(line, 5)));
    } else if (!line && ev) {
      // ⚠️ ev 用**真值**判定（空串不触发），不是 is not None
      const name = ev;
      const raw = data.join("\n");
      const lr = pyLoads(raw);
      if (!lr.ok) {
        // ⛔ 纪律③：这里原来是**静默丢弃**（照搬 Python 语义）—— 上游若按小块推事件，
        //    丢一个事件就等于丢一段内容，而且**没有任何留痕**（本次 00:48:28 的坏分隔符
        //    我就无法从日志里排除「事件被丢」这种可能）。
        //    ⇒ payload 非空就留痕：合成事件名带 error ⇒ gateway 会打进 trace + stderr。
        //    ⚠️ payload 为空（事件没带 data）仍静默跳过：那是正常空事件，不是丢内容。
        if (raw.trim() !== "") {
          pending.push(["__sse_parse_error__", pySlice(raw, 0, 200)]);
        }
        ev = null;
        data = [];
        return;
      }
      ev = null;
      data = [];
      const o = lr.value;
      if (!(o instanceof PyDict)) throw nonDictPayloadError();
      const t = o.get("text");
      const isStr = typeof t === "string";
      if (name === "ANSWER" && isStr && t) {
        pending.push(["answer", t]);
      } else if (name === "REASONING" && isStr && t) {
        pending.push(["reasoning", t]);
      } else if (name === "OUT_COMPLETE" && isStr && t) {
        pending.push(["out_complete", t]);
      } else {
        pending.push([name, isStr ? t : ""]);
      }
      data = []; // Python 这里还有一行冗余的 data = []（上面已清空）
    }
    // ⚠️ 其它行（注释行 / 未知前缀 / 无 ev 的空行）**完全不动状态**：
    //    data 会一直累积到下一个「空行 + ev」才一起 json.loads
  }

  return {
    feed(chunk: Uint8Array): void {
      for (const b of chunk) buf.push(b);
      for (;;) {
        const nl = buf.indexOf(0x0a);
        if (nl < 0) break;
        const line = buf.slice(0, nl + 1); // 含换行符（后面 strip 掉）
        buf = buf.slice(nl + 1);
        handleLine(line);
      }
    },
    flush(): void {
      if (buf.length > 0) {
        const line = buf;
        buf = [];
        handleLine(line);
      }
    },
    drain(): SseEvent[] {
      const out = pending;
      pending = [];
      return out;
    },
    snapshot(): { ev: string | null; data: string[] } {
      return { ev, data: data.slice() };
    },
  };
}

export interface SseParseResult {
  events: SseEvent[];
  /** 非 dict 载荷（Python 会向上抛） */
  error: string | null;
}

/** 喂完所有分块 + EOF，返回事件（出错时保留出错前已产生的事件） */
export function parseSseChunks(chunks: Uint8Array[]): SseParseResult {
  const p = createSseParser();
  let error: string | null = null;
  try {
    for (const c of chunks) p.feed(c);
    p.flush();
  } catch (e) {
    if (!isNonDictPayloadError(e)) throw e;
    error = "non_dict_payload";
  }
  return { events: p.drain(), error };
}

export interface ChatOnceResult {
  answer: string;
  reasoning: string;
  events: string[];
}

/** Python Upstream._chat_once：把事件流折叠成 (answer, reasoning, events) */
export function chatOnce(events: SseEvent[]): ChatOnceResult {
  let answer = "";
  let reasoning = "";
  const evs: string[] = [];
  for (const [kind, text] of events) {
    if (kind === "answer") {
      answer += text;
    } else if (kind === "reasoning") {
      reasoning += text;
    } else if (kind === "out_complete") {
      // OUT_COMPLETE 带**全量**文本 ⇒ 只在增量没来时兜底
      evs.push("OUT_COMPLETE");
      if (!answer) answer = text;
    } else {
      evs.push(kind);
    }
  }
  return { answer, reasoning, events: evs };
}
