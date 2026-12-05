// summarize.ts —— Python _shape() / summarize_body()（polymas_log.py 第 196~280 行）
//
// ⭐⭐ 这是**零正文**的隐私摘要 ⇒ 判据必须断言「摘要里不出现任何消息正文」。
// ⚠️ 输出**键集与顺序**必须与 Python 逐字一致（机读契约）。
// ⚠️ 任何异常（例：body 里有孤立代理对 ⇒ .encode() 抛）⇒ Python 返回 {}。
import { PyDict, pyLen, pySorted, type PyVal } from "../protocol/pyjson.ts";
import { pySlice, pyStr, pyStrip, pyTruthy } from "../prompt/pystr.ts";
import { pyDump, pyUtf8Len } from "../openai/pydump.ts";
import { pyTypeName } from "./format.ts";
import { READ_KEYS, contentEnabled, type EnvLike } from "./paths.ts";

const EMPTY: PyVal[] = [];

function pyOr(v: PyVal | undefined, dflt: PyVal): PyVal {
  return pyTruthy(v) ? (v as PyVal) : dflt;
}

/** Python _shape(content) */
export function shape(content: PyVal | undefined): string {
  if (typeof content === "string") return "str";
  if (Array.isArray(content)) {
    const types: string[] = [];
    for (const it of content) {
      if (!(it instanceof PyDict)) continue; // ⚠️ 非 dict 元素直接跳过
      types.push(pyStr(pyOr(it.get("type"), "text")));
    }
    return "list[" + types.join(",") + "]";
  }
  if (content === null || content === undefined) return "none";
  return pyTypeName(content);
}

/** Python summarize_body(body) */
export function summarizeBody(body: PyVal | undefined, env: EnvLike): PyDict {
  try {
    const b = body instanceof PyDict ? body : new PyDict();
    const rawMsgs = pyOr(b.get("messages"), EMPTY);
    const msgs = Array.isArray(rawMsgs)
      ? (rawMsgs.filter((m) => m instanceof PyDict) as PyDict[])
      : [];

    const roles: string[] = [];
    const shapes: string[] = [];
    const chars = new Map<string, number>();
    let toolCallsIn = 0;
    for (const m of msgs) {
      const role = pyStr(pyOr(m.get("role"), "?"));
      roles.push(role);
      const c = m.get("content");
      shapes.push(shape(c));
      let n: number;
      if (typeof c === "string") n = pyLen(c); // ⚠️ 码点数
      else if (pyTruthy(c)) n = pyLen(pyDump(c)); // ⚠️ dumps 后的**码点**长度
      else n = 0;
      chars.set(role, (chars.get(role) ?? 0) + n);
      const tc = m.get("tool_calls");
      if (Array.isArray(tc)) toolCallsIn += tc.length;
    }

    const rawTools = pyOr(b.get("tools"), EMPTY);
    const tools = Array.isArray(rawTools)
      ? (rawTools.filter((t) => t instanceof PyDict) as PyDict[])
      : [];
    const names: string[] = [];
    for (const t of tools) {
      const fv = t.get("function");
      const f = fv instanceof PyDict ? fv : new PyDict();
      names.push(pyStr(pyOr(pyOr(f.get("name"), t.get("name")), "?")));
    }

    const top = pySorted(b.keys.map((k) => pyStr(k)));
    const charsDict = new PyDict();
    for (const [k, v] of chars) charsDict.set(k, v);

    const out = new PyDict();
    out.set("body_bytes", pyUtf8Len(pyDump(b)));
    out.set("top_keys", top);
    out.set("ignored_keys", top.filter((k) => !READ_KEYS.includes(k)));
    out.set("model", pyStr(pyOr(b.get("model"), "")));
    out.set("max_completion_tokens", b.get("max_completion_tokens"));
    out.set("max_tokens", b.get("max_tokens"));
    out.set("stream", pyTruthy(b.get("stream")));
    out.set("agent", tools.length > 0);
    out.set("tools_count", tools.length);
    out.set("tools_names", names);
    out.set("tools_bytes", pyUtf8Len(pyDump(tools)));
    out.set("msgs_count", msgs.length);
    out.set("roles", roles);
    out.set("content_shapes", shapes);
    out.set("chars_by_role", charsDict);
    out.set("tool_calls_in", toolCallsIn);
    out.set("tool_msgs", roles.filter((r) => r === "tool" || r === "function").length);

    if (contentEnabled(env)) {
      for (const m of msgs) {
        // ⚠️ 这里没有 or "?" ⇒ role 为 None 时是 "None"
        if (["system", "developer", "user"].includes(pyStr(m.get("role")))) {
          const c = m.get("content");
          if (typeof c === "string" && pyStrip(c)) {
            out.set("preview", pySlice(pyStrip(c), 0, 200));
            break;
          }
        }
      }
    }
    return out;
  } catch {
    return new PyDict(); // Python: except Exception: return {}
  }
}
