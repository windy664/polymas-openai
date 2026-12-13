// oldproto.ts —— 入站清洗：把 opencode 历史里的**旧协议外壳**吞掉（2026-12-06 用户要求）
//
// ⭐⭐ 只吞「旧协议专属载体」，绝不误伤普通 JSON：
//   ① ```tool_json 围栏 —— body 必须是协议形状（解出 dict 且含 action / tool；
//      解不出（被截断）则必须含 "action"）
//   ② ```tool:<名字> 围栏 —— body 必须解出 dict 或为空
//   ③ <function=名字>…</function> 标签式（顺带清掉空壳 <tool_call> / </tool_call>）
//   ④ 未闭合的 ```tool_json（历史被截断）—— 后面没有闭合围栏且 body 含 "action" 才吞到文末
//
// ⛔ 一律不碰：裸 JSON、```json 围栏、其它围栏、纯文本里提到 tool_json。
//    理由（用户硬要求「不要误伤普通 JSON」）：裸 JSON 里出现 action 字段太常见
//    （工具输出 / API 响应 / 配置文件）⇒ 宁可漏掉旧协议残片，也不吃用户的普通 JSON。
//
// ⚠️ 闭合围栏必须**独占一行且没有 info string**（```json 不能当闭合）
//    ⇒ 否则会把后面那个普通 JSON 围栏的开头一起吃掉。
// ⚠️ 吞掉 = 整块删除、不留占位（占位文字反而会被模型当成可模仿的格式）。
//    纪律③「静默失败不许静默」⇒ 调用方必须把 n 记进请求日志（oldproto_stripped）。
import { PyDict, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { stripNativeEnvelopes } from "../protocol/native.ts";
import { collapseStrayClosers } from "../protocol/degeneration.ts";

const TICK3 = String.fromCharCode(96).repeat(3);
const DQ = String.fromCharCode(34);
const SQ = String.fromCharCode(39);
const ACTION_DQ = DQ + "action" + DQ;
const ACTION_SQ = SQ + "action" + SQ;

/** 闭合的 ```tool_json 围栏（info string 大小写容忍） */
const FENCE_TOOL_JSON_RE = /```[ \t]*tool_json[ \t]*\r?\n([\s\S]*?)^```[ \t]*\r?$/gim;
/** 闭合的 ```tool:<名字> 围栏 */
const FENCE_TOOL_NAME_RE = /```[ \t]*tool:([A-Za-z0-9_.-]+)[ \t]*\r?\n([\s\S]*?)^```[ \t]*\r?$/gm;
/** 标签式 <function=名字>…</function>（旧协议第三种外壳） */
const XML_FUNCTION_RE = /<function=([A-Za-z0-9_-]+)>[\s\S]*?<\/function>/g;
const XML_TOOL_CALL_TAG_RE = /<\/?tool_call[ \t]*>/g;
/** 未闭合的 ```tool_json 开围栏 */
const FENCE_TOOL_JSON_OPEN_RE = /```[ \t]*tool_json[ \t]*\r?\n/gi;
/** 合法闭合围栏（独占一行、没有 info string） */
const CLOSE_FENCE_RE = /^```[ \t]*\r?$/m;
/**
 * body 里出现**任何**围栏行 ⇒ 这不是一个干净的旧协议块。
 * ⚠️ 2026-12-06 写判据时抓到的真漏洞：```tool_json 后面紧跟一个 ```json 围栏时，
 *    非贪婪匹配会把「普通 JSON 围栏」一起吃掉 ⇒ 必须先否掉（宁漏勿误伤）。
 */
const INNER_FENCE_RE = /^[ \t]*```/m;

/** ```tool_json 的 body 是不是旧协议形状 */
function bodyIsOldProtoJson(body: string): boolean {
  if (INNER_FENCE_RE.test(body || "")) return false;
  const s = pyStrip(body || "");
  if (!s) return false;
  const r = pyLoads(s);
  if (r.ok) {
    if (!(r.value instanceof PyDict)) return false;
    return r.value.has("action") || r.value.has("tool");
  }
  // 解不出（被截断 / 多段）⇒ 必须见到 "action" 才认（宁漏勿误伤）
  return s.includes(ACTION_DQ) || s.includes(ACTION_SQ);
}

/** ```tool:<名字> 的 body：空或能解出 dict 才算 */
function bodyIsJsonDictOrEmpty(body: string): boolean {
  if (INNER_FENCE_RE.test(body || "")) return false;
  const s = pyStrip(body || "");
  if (!s) return true;
  const r = pyLoads(s);
  return r.ok && r.value instanceof PyDict;
}

/**
 * stripOldProtocol(text) ⇒ { out, n }
 * n = 被吞掉的旧协议外壳**块数**（留痕用）；out 里整块删除，不留占位。
 */
export function stripOldProtocol(text: string): { out: string; n: number } {
  if (!text) return { out: text, n: 0 };
  let out = text;
  let n = 0;

  // ① ```tool_json 闭合围栏
  out = out.replace(FENCE_TOOL_JSON_RE, (whole: string, body: string) => {
    if (!bodyIsOldProtoJson(body)) return whole;
    n += 1;
    return "";
  });

  // ② ```tool:<名字> 闭合围栏
  out = out.replace(FENCE_TOOL_NAME_RE, (whole: string, _name: string, body: string) => {
    if (!bodyIsJsonDictOrEmpty(body)) return whole;
    n += 1;
    return "";
  });

  // ③ 标签式 <function=…>…</function>（顺带清掉空壳 <tool_call>）
  let xmlHit = false;
  out = out.replace(XML_FUNCTION_RE, () => {
    xmlHit = true;
    n += 1;
    return "";
  });
  if (xmlHit) out = out.replace(XML_TOOL_CALL_TAG_RE, "");

  // ④ 未闭合的 ```tool_json（后面没有合法闭合围栏）
  let from = 0;
  for (;;) {
    FENCE_TOOL_JSON_OPEN_RE.lastIndex = from;
    const m = FENCE_TOOL_JSON_OPEN_RE.exec(out);
    if (m === null) break;
    const bodyStart = m.index + m[0].length;
    const rest = out.slice(bodyStart);
    if (CLOSE_FENCE_RE.test(rest)) {
      // 有闭合围栏 ⇒ ① 已经判过（没吞说明 body 不是协议形状），跳过
      from = bodyStart;
      continue;
    }
    if (rest.includes(ACTION_DQ) || rest.includes(ACTION_SQ)) {
      out = out.slice(0, m.index);
      n += 1;
    }
    break;
  }

  return { out, n };
}

function withContent(m: PyDict, content: PyVal): PyDict {
  const d = new PyDict();
  for (const k of m.keys) d.set(k, k === "content" ? content : m.get(k));
  return d;
}

/** 多模态 content 数组：只动 text 段 */
function stripContentArray(items: PyVal[], fn: (t: string) => { out: string; n: number }): { items: PyVal[]; n: number } {
  let n = 0;
  let out: PyVal[] | null = null;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    let replaced: PyVal = it;
    if (it instanceof PyDict) {
      const t = it.get("text");
      if (typeof t === "string") {
        const r = fn(t);
        if (r.n > 0) {
          n += r.n;
          const d = new PyDict();
          for (const k of it.keys) d.set(k, k === "text" ? r.out : it.get(k));
          replaced = d;
        }
      }
    }
    if (out === null) {
      if (replaced === it) continue;
      out = items.slice(0, i);
    }
    out.push(replaced);
  }
  return { items: out === null ? items : out, n };
}

/**
 * 单条消息：content 是字符串或多模态数组；tool_calls **不动**（那是 opencode 原生消息）。
 * ⭐ 2026-12-07：assistant 历史里的**原生信封残片**（DSML / <tool_call> / Kimi special token）
 *    也吞掉 —— 实测 23:34:03 那条 DSML 被当正文回给客户端，下一轮作为 [助手] 再喂回上游
 *    ⇒ 自我强化。只吞 assistant：用户自己贴的 <tool_call> 例子不能动。
 */
function stripMessage(m: PyVal): { msg: PyVal; n: number; native: number } {
  if (!(m instanceof PyDict)) return { msg: m, n: 0, native: 0 };
  const isAssistant = m.get("role") === "assistant";
  const c = m.get("content");
  let n = 0;
  let native = 0;
  let content: PyVal = c;
  if (typeof c === "string") {
    const r = stripOldProtocol(c);
    n = r.n;
    let out = r.out;
    if (isAssistant) {
      const nv = stripNativeEnvelopes(out);
      if (nv.n > 0) { native = nv.n; out = nv.out; }
    } else {
      // ⭐ 2026-12-13 用户要求「入站也过滤」：user / tool / system 里同样可能存着退化连片。
      //   ⚠️ 这里**只塌陷退化连片**，不剥合法信封 —— 用户自己贴的例子、工具读到的协议样例
      //      都可能在这些角色里，剥信封等于篡改原文（纪律⑦同理：只删垃圾，不动正文）。
      const cg = collapseStrayClosers(out);
      if (cg.n > 0) { native = cg.n; out = cg.out; }
    }
    if (n > 0 || native > 0) content = out;
  } else if (Array.isArray(c)) {
    const r = stripContentArray(c, stripOldProtocol);
    n = r.n;
    let items = r.items;
    if (isAssistant) {
      const r2 = stripContentArray(items, (t) => stripNativeEnvelopes(t));
      if (r2.n > 0) { native = r2.n; items = r2.items; }
    } else {
      // 同上：非 assistant 的多模态数组只做退化连片塌陷
      const r3 = stripContentArray(items, (t) => collapseStrayClosers(t));
      if (r3.n > 0) { native = r3.n; items = r3.items; }
    }
    if (n > 0 || native > 0) content = items;
  }
  if (n === 0 && native === 0) return { msg: m, n: 0, native: 0 };
  return { msg: withContent(m, content), n: n, native: native };
}

/**
 * stripOldProtocolMessages(msgs) ⇒ { msgs, n }
 * ⚠️ **不原地改**：没命中的消息原样返回**同一个对象**（逐字不变），
 *    命中的消息复制一份、只换 content ⇒ 入站留证（trace / logIncoming）仍能看原文。
 */
export function stripOldProtocolMessages(msgs: PyVal[]): { msgs: PyVal[]; n: number; native: number } {
  const src = Array.isArray(msgs) ? msgs : [];
  let total = 0;
  let nativeTotal = 0;
  let out: PyVal[] | null = null;
  for (let i = 0; i < src.length; i++) {
    const r = stripMessage(src[i]);
    total += r.n;
    nativeTotal += r.native;
    if (out === null) {
      if (r.msg === src[i]) continue;
      out = src.slice(0, i);
    }
    out.push(r.msg);
  }
  return { msgs: out === null ? src : out, n: total, native: nativeTotal };
}
