// kimixtml.ts —— 把**对话历史**渲染成 Kimi K3 原生 XTML 消息块（2026-12-07 用户要求）
//
// ⭐ 为什么：下游（opencode）历史里带着我们自己的 <tool name="…"> 块和四家混写的残片，
//   喂回上游后模型照着学 ⇒「写着写着不执行了」。用户拍板：**网关不吞并**，改成
//   「上游是 kimi 时，把历史转换成 kimi 原生协议」。
//   ⚠️ 本轮**只转历史**：工具清单、输出格式（<tool>）保持现状（用户问卷 Q1）。
//
// ⭐⭐ 依据**只来自官方源**（2026-12-07 实抓
//    https://huggingface.co/moonshotai/Kimi-K3.1-Pro/raw/main/encoding_k3.py）：
//   常量：OPEN=<|open|>  CLOSE=<|close|>  SEP=<|sep|>  END_OF_MSG=<|end_of_msg|>
//   _open_tag(tag, attrs) = OPEN + tag + 每个属性（空格 + key + =" + 值 + "）+ SEP
//   _close_tag(tag)       = CLOSE + tag + SEP
//   _escape_attr_value    = str(v).replace("&","&amp;").replace('"',"&quot;")  ← 只有这两处转义
//   _append_text          = 空串**不产段**（其余原样，不转义）
//   user / system         = <|open|>message role="…"<|sep|>正文<|close|>message<|sep|><|end_of_msg|>
//   assistant（thinking=True 恒有 think 通道；空串 = 无内容）
//                         = <|open|>message role="assistant"<|sep|>
//                           <|open|>think<|sep|>reasoning<|close|>think<|sep|>
//                           <|open|>response<|sep|>正文<|close|>response<|sep|>
//                           [tools 块]  <|close|>message<|sep|><|end_of_msg|>
//   tools 块              = <|open|>tools<|sep|> 每个调用
//                             <|open|>call tool="名字" index="N"<|sep|>   （N 从 1 枚举）
//                               每个参数 <|open|>argument key="k" type="t"<|sep|>值<|close|>argument<|sep|>
//                               或（参数不是合法 JSON 对象时）整块
//                                 <|open|>json type="object"<|sep|>原文<|close|>json<|sep|>
//                             <|close|>call<|sep|>  <|close|>tools<|sep|>
//   tool 消息             = <|open|>message role="tool" tool="名字" index="N"<|sep|>内容
//                           <|close|>message<|sep|><|end_of_msg|>
//                           （N = 该 assistant 之后第几条 tool 消息；名字取 tool/name，
//                             取不到就按顺序匹配上一条 assistant 的 tool_calls）
//   参数规范化（normalize_tool_arguments / _parse_arguments_object）：
//     · None ⇒ 无参数块；"" ⇒ 无参数块
//     · 字符串 ⇒ **只解一层**：非字符串值保留**原始 JSON 字面量**（1e2 还是 1e2、[1,2] 原字节），
//       字符串值用**解码后**的文本；右花括号之后的内容丢弃
//     · 解析失败（不是合法 JSON 对象）⇒ 整块 <json type="object"> 原文
//     · dict ⇒ 每个键 (key, _xtml_type, _xtml_value)；其它类型官方抛 TypeError ⇒ 本模块退回 legacy
//   工具结果重排（normalize_xtml_tool_result_messages）：连续 tool 消息按 tool_call_id 匹配
//     **最近一条** assistant 的 tool_calls 的 1-based 位置排序（稳定），并把 tool/name 对齐成
//     匹配到的函数名；**有一段匹配不全就整段原样不动**。
//
// ⛔ 官方对未知 role / 缺工具名 / 非 dict 消息是**抛异常**（"Malformed messages are rejected
//    instead of being silently skipped"）。本模块不抛：返回 null 让调用方退回 legacy 渲染，
//    并把原因写进 diag（纪律③：静默失败不许静默）。
import { PyDict, PyNum, pyDumps, pyNumRepr, pyQuote, type PyVal } from "../protocol/pyjson.ts";
import { extractTagCalls, stripSpans, type Call, type ToolSpecs } from "../protocol/tags.ts";
import { extractNativeCalls } from "../protocol/native.ts";
import { pyStr, pyTruthy } from "./pystr.ts";

export const XTML_OPEN = "<|open|>";
export const XTML_CLOSE = "<|close|>";
export const XTML_SEP = "<|sep|>";
export const XTML_EOM = "<|end_of_msg|>";

// ── 官方 tool-declare（encoding_k3.py 的 _render_tool_declare）───────────────
//
// ⭐ 官方源码（2026-12-07 实抓）：
//     def _render_tool_declare(tools, *, dynamic=False):
//         body = ("# Tools\n"
//                 "Here are the available tools, described in JSONSchema.\n\n"
//                 "```json\n" f"{_json_compact(tools)}\n" "```")
//         _open_tag("message", [("role","system"),("type","tool-declare")]) + _text(body)
//         + _close_tag("message") + _end_of_msg()
//     _json_compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
//     build_chat_segments：tools 先过 deep_sort_dict，再**在所有消息之前**输出这一块。
// ⚠️ 我们此前遇到「system 消息自带 tools」时直接 fallback 回 legacy（kimi_hist_fallback=
//    system_with_tools）⇒ 原生模式下等于放弃工具声明。官方文档里有这块，现在补上。

/** 码点比较（Python sorted 按码点；JS 默认按 UTF-16 code unit，非 BMP 会不一致） */
function cpCompare(a: string, b: string): number {
  const A = Array.from(a);
  const B = Array.from(b);
  const n = Math.min(A.length, B.length);
  for (let i = 0; i < n; i++) {
    const x = A[i].codePointAt(0) as number;
    const y = B[i].codePointAt(0) as number;
    if (x !== y) return x - y;
  }
  return A.length - B.length;
}

/** 官方 deep_sort_dict：递归按键排序（list 保序） */
export function deepSortValue(v: PyVal): PyVal {
  if (v instanceof PyDict) {
    const keys = v.keys.slice().sort(cpCompare);
    const out = new PyDict();
    for (const k of keys) out.set(k, deepSortValue(v.map.get(k) as PyVal));
    return out;
  }
  if (Array.isArray(v)) return v.map((x) => deepSortValue(x));
  return v;
}

/** 官方 _json_compact：json.dumps(…, ensure_ascii=False, separators=(",", ":")) */
export function jsonCompact(v: PyVal): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return pyQuote(v);
  if (v instanceof PyNum) return pyNumRepr(v);
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyQuote(k) + ":" + jsonCompact(v.map.get(k) as PyVal));
    return "{" + parts.join(",") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => jsonCompact(x)).join(",") + "]";
  throw new Error("jsonCompact: 未知类型");
}

/** 官方 tool-declare 块（一条独立 message + EOM）；tools 为空 ⇒ null */
export function renderToolDeclare(tools: PyVal): string | null {
  const arr = Array.isArray(tools) ? tools : [];
  if (!arr.length) return null;
  const body = "# Tools\n" +
    "Here are the available tools, described in JSONSchema.\n\n" +
    "```json\n" +
    jsonCompact(deepSortValue(arr as unknown as PyVal)) + "\n" +
    "```";
  return messageBlock([["role", "system"], ["type", "tool-declare"]], appendText(body));
}

/** 官方 _escape_attr_value：只有 & 与 " 两处转义（顺序不能反） */
export function escapeAttrValue(v: string): string {
  return v.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

/** 官方 _open_tag */
export function openTag(tag: string, attrs: [string, string][] = []): string {
  let s = XTML_OPEN + tag;
  for (const [k, v] of attrs) s += " " + k + '="' + escapeAttrValue(v) + '"';
  return s + XTML_SEP;
}

/** 官方 _close_tag */
export function closeTag(tag: string): string {
  return XTML_CLOSE + tag + XTML_SEP;
}

/** 官方 _append_text：空串不产段 */
function appendText(s: string): string {
  return s === "" ? "" : s;
}

/** 一整条 message 块（含 <|end_of_msg|>） */
export function messageBlock(attrs: [string, string][], body: string): string {
  return openTag("message", attrs) + body + closeTag("message") + XTML_EOM;
}

/** 裁剪时的省略提示：官方允许的 system 消息形状（不带 type 属性，避免自造 type） */
export function kimiSystemNote(text: string): string {
  return messageBlock([["role", "system"]], text);
}

// ── 参数类型 / 取值（官方 _xtml_type / _xtml_value）───────────────────────

/** 官方 _xtml_type */
export function xtmlType(v: PyVal): string {
  if (typeof v === "boolean") return "boolean";
  if (v === null) return "null";
  if (v instanceof PyNum) return "number";
  if (typeof v === "string") return "string";
  if (v instanceof PyDict) return "object";
  return "array";
}

/** 官方 _xtml_value：字符串原样，其它 json.dumps(ensure_ascii=False) */
export function xtmlValue(v: PyVal): string {
  return typeof v === "string" ? v : pyDumps(v);
}

// ── 官方 _parse_arguments_object 的逐条移植（strict=False 的 raw_decode）──

export type ArgTriple = [string, string, string];

class ArgParseError extends Error {}

const JSON_WS = new Set([" ", "\t", "\n", "\r"]);
const NUMBER_RE = /-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?/y;
const HEX4_RE = /^[0-9a-fA-F]{4}$/;
/** Python 的 C 扫描器是递归的；深层嵌套会 RecursionError ⇒ 这里按失败处理（退 <json> 块） */
const MAX_DEPTH = 1000;

interface Scanned {
  type: string;
  /** 只有字符串才有解码值 */
  decoded: string | null;
}

class RawScanner {
  s: string;
  i = 0;
  depth = 0;

  constructor(s: string) {
    this.s = s;
  }

  fail(): never {
    throw new ArgParseError("invalid json");
  }

  ws(): void {
    while (this.i < this.s.length && JSON_WS.has(this.s[this.i])) this.i++;
  }

  nextChar(): string | null {
    if (this.i < this.s.length) {
      const c = this.s[this.i];
      this.i += 1;
      return c;
    }
    return null;
  }

  lit(word: string): void {
    if (this.s.slice(this.i, this.i + word.length) !== word) this.fail();
    this.i += word.length;
  }

  value(): Scanned {
    if (this.i >= this.s.length) this.fail();
    const c = this.s[this.i];
    if (c === '"') return { type: "string", decoded: this.string() };
    if (c === "{") {
      this.object();
      return { type: "object", decoded: null };
    }
    if (c === "[") {
      this.array();
      return { type: "array", decoded: null };
    }
    if (c === "t") {
      this.lit("true");
      return { type: "boolean", decoded: null };
    }
    if (c === "f") {
      this.lit("false");
      return { type: "boolean", decoded: null };
    }
    if (c === "n") {
      this.lit("null");
      return { type: "null", decoded: null };
    }
    if (c === "N") {
      this.lit("NaN");
      return { type: "number", decoded: null };
    }
    if (c === "I") {
      this.lit("Infinity");
      return { type: "number", decoded: null };
    }
    if (c === "-") {
      if (this.s.startsWith("-Infinity", this.i)) {
        this.i += 9;
        return { type: "number", decoded: null };
      }
      return this.number();
    }
    if (c >= "0" && c <= "9") return this.number();
    this.fail();
  }

  number(): Scanned {
    NUMBER_RE.lastIndex = this.i;
    const m = NUMBER_RE.exec(this.s);
    if (m === null || m.index !== this.i) this.fail();
    this.i = NUMBER_RE.lastIndex;
    return { type: "number", decoded: null };
  }

  object(): void {
    this.depth++;
    if (this.depth > MAX_DEPTH) this.fail();
    this.i++;
    this.ws();
    if (this.s[this.i] === "}") {
      this.i++;
      this.depth--;
      return;
    }
    for (;;) {
      this.ws();
      if (this.s[this.i] !== '"') this.fail();
      this.string();
      this.ws();
      if (this.s[this.i] !== ":") this.fail();
      this.i++;
      this.ws();
      this.value();
      this.ws();
      const c = this.s[this.i];
      if (c === ",") {
        this.i++;
        continue;
      }
      if (c === "}") {
        this.i++;
        break;
      }
      this.fail();
    }
    this.depth--;
  }

  array(): void {
    this.depth++;
    if (this.depth > MAX_DEPTH) this.fail();
    this.i++;
    this.ws();
    if (this.s[this.i] === "]") {
      this.i++;
      this.depth--;
      return;
    }
    for (;;) {
      this.ws();
      this.value();
      this.ws();
      const c = this.s[this.i];
      if (c === ",") {
        this.i++;
        continue;
      }
      if (c === "]") {
        this.i++;
        break;
      }
      this.fail();
    }
    this.depth--;
  }

  /** strict=False：字符串里的裸控制字符合法（Python json 的宽松模式） */
  string(): string {
    this.i++;
    let out = "";
    let chunk = this.i;
    for (;;) {
      if (this.i >= this.s.length) this.fail();
      const c = this.s.charCodeAt(this.i);
      if (c === 0x22) {
        out += this.s.slice(chunk, this.i);
        this.i++;
        return out;
      }
      if (c === 0x5c) {
        out += this.s.slice(chunk, this.i);
        this.i++;
        if (this.i >= this.s.length) this.fail();
        const e = this.s[this.i];
        this.i++;
        if (e === '"') out += '"';
        else if (e === "\\") out += "\\";
        else if (e === "/") out += "/";
        else if (e === "b") out += "\b";
        else if (e === "f") out += "\f";
        else if (e === "n") out += "\n";
        else if (e === "r") out += "\r";
        else if (e === "t") out += "\t";
        else if (e === "u") {
          const hex = this.s.slice(this.i, this.i + 4);
          if (hex.length < 4 || !HEX4_RE.test(hex)) this.fail();
          this.i += 4;
          const cu = parseInt(hex, 16);
          if (cu >= 0xd800 && cu <= 0xdbff && this.s[this.i] === "\\" && this.s[this.i + 1] === "u") {
            const hex2 = this.s.slice(this.i + 2, this.i + 6);
            if (hex2.length === 4 && HEX4_RE.test(hex2)) {
              const cu2 = parseInt(hex2, 16);
              if (cu2 >= 0xdc00 && cu2 <= 0xdfff) {
                this.i += 6;
                out += String.fromCharCode(cu, cu2);
                chunk = this.i;
                continue;
              }
            }
          }
          out += String.fromCharCode(cu);
        } else {
          this.fail();
        }
        chunk = this.i;
        continue;
      }
      this.i++;
    }
  }
}

/**
 * 官方 _parse_arguments_object：只解一层；非字符串值保留**原始 JSON 字面量**，
 * 字符串值用解码后的文本；右花括号之后的内容忽略。失败抛 ArgParseError。
 */
export function parseArgumentsObject(s: string): ArgTriple[] {
  const sc = new RawScanner(s);
  sc.ws();
  if (sc.nextChar() !== "{") throw new ArgParseError("JSON arguments must be an object");
  sc.ws();
  if (sc.i >= s.length) throw new ArgParseError("Unexpected end of JSON object");
  if (s[sc.i] === "}") return [];
  const out: ArgTriple[] = [];
  for (;;) {
    const k = sc.value();
    if (k.type !== "string" || k.decoded === null) {
      throw new ArgParseError("JSON object key must be a string");
    }
    sc.ws();
    if (sc.nextChar() !== ":") throw new ArgParseError("Expects ':' after " + k.decoded);
    sc.ws();
    const vStart = sc.i;
    const v = sc.value();
    const vEnd = sc.i;
    const text = v.type === "string" ? (v.decoded as string) : s.slice(vStart, vEnd);
    out.push([k.decoded, v.type, text]);
    sc.ws();
    const c = sc.nextChar();
    sc.ws();
    if (c === "}") break;
    if (c === ",") continue;
    throw new ArgParseError("Expect '}' or ','");
  }
  return out;
}

/** 官方 normalize_tool_arguments 抛 TypeError 的情形（参数既不是 dict 也不是字符串） */
export class XtmlArgTypeError extends Error {}

export interface NormalizedArgs {
  args: ArgTriple[];
  /** 非 null ⇒ 整块 <json type="object"> 原文 */
  jsonBlock: string | null;
}

export function normalizeToolArguments(a: PyVal): NormalizedArgs {
  if (a === null) return { args: [], jsonBlock: null };
  if (a instanceof PyDict) {
    const out: ArgTriple[] = [];
    for (const k of a.keys) {
      const v = a.map.get(k) as PyVal;
      out.push([k, xtmlType(v), xtmlValue(v)]);
    }
    return { args: out, jsonBlock: null };
  }
  if (typeof a === "string") {
    if (a === "") return { args: [], jsonBlock: null };
    try {
      return { args: parseArgumentsObject(a), jsonBlock: null };
    } catch (e) {
      if (e instanceof ArgParseError) return { args: [], jsonBlock: a };
      throw e;
    }
  }
  throw new XtmlArgTypeError("Kimi K3 tool call arguments must be a dict or a JSON object string.");
}

// ── 工具结果重排（官方 normalize_xtml_tool_result_messages）───────────────

function roleStr(m: PyVal): string {
  if (!(m instanceof PyDict)) return "";
  const r = m.get("role");
  return pyTruthy(r) ? pyStr(r as PyVal) : "";
}

/** 官方 _tool_call_id_index：id → (1-based 位置, 函数名)；重复 id 取首次 */
export function toolCallIdIndex(toolCalls: PyVal): Map<string, [number, string | null]> {
  const idx = new Map<string, [number, string | null]>();
  if (!Array.isArray(toolCalls)) return idx;
  let position = 0;
  for (const tc of toolCalls) {
    position += 1; // ⚠️ 官方：每个条目都推进位置（没有 id 的也算）
    if (!(tc instanceof PyDict)) continue;
    const id = tc.get("id");
    if (id === null) continue;
    const key = pyStr(id);
    if (idx.has(key)) continue;
    const fn = tc.get("function");
    const nameV = fn instanceof PyDict ? fn.get("name") : tc.get("name");
    idx.set(key, [position, nameV === null ? null : pyStr(nameV)]);
  }
  return idx;
}

export interface ReorderResult {
  msgs: PyVal[];
  /** 被对齐过 tool/name 的消息条数（留痕用） */
  aligned: number;
}

/** 官方 normalize_xtml_tool_result_messages（无副作用：不改入参对象） */
export function normalizeToolResultMessages(messages: PyVal[]): ReorderResult {
  const out: PyVal[] = [];
  let current = new Map<string, [number, string | null]>();
  let aligned = 0;
  let i = 0;
  const n = messages.length;
  while (i < n) {
    const m = messages[i];
    const role = roleStr(m);
    if (m instanceof PyDict && role === "assistant") {
      const tcs = m.get("tool_calls");
      current = pyTruthy(tcs) ? toolCallIdIndex(tcs) : new Map();
      out.push(m);
      i += 1;
      continue;
    }
    if (!(m instanceof PyDict) || role !== "tool") {
      out.push(m);
      i += 1;
      continue;
    }
    const run: { pos: number | null; off: number; msg: PyDict; name: string | null }[] = [];
    let unresolved = false;
    let off = 0;
    while (i < n && messages[i] instanceof PyDict && roleStr(messages[i]) === "tool") {
      const tm = messages[i] as PyDict;
      // 官方：message.get("tool_call_id", message.get("id")) ⇒ 键存在但为 None 也算取不到
      const cid = tm.has("tool_call_id") ? tm.get("tool_call_id") : tm.get("id");
      const matched = cid === null ? undefined : current.get(pyStr(cid));
      if (matched === undefined) {
        unresolved = true;
        run.push({ pos: null, off: off, msg: tm, name: null });
      } else {
        run.push({ pos: matched[0], off: off, msg: tm, name: matched[1] });
      }
      off += 1;
      i += 1;
    }
    if (unresolved) {
      // 官方：整段匹配不全 ⇒ 原样不动
      for (const it of run) out.push(it.msg);
      continue;
    }
    run.sort((a, b) => ((a.pos as number) - (b.pos as number)) || (a.off - b.off));
    for (const it of run) {
      if (it.name === null) {
        out.push(it.msg);
        continue;
      }
      const d = new PyDict();
      for (const k of it.msg.keys) d.set(k, it.msg.get(k));
      d.set("tool", it.name);
      if (d.has("name")) d.set("name", it.name);
      out.push(d);
      aligned += 1;
    }
  }
  return { msgs: out, aligned: aligned };
}

// ── 正文 / 内容块 ────────────────────────────────────────────────────────

interface ContentOk {
  text: string;
}
interface ContentBad {
  unsupported: string;
}

function hasReasoning(m: PyDict): boolean {
  for (const k of ["reasoning_content", "reasoning"]) {
    const v = m.get(k);
    if (typeof v === "string" && v !== "") return true;
  }
  return false;
}

/** 官方 _render_content_segments（图片我们不支持 ⇒ 退回 legacy） */
function contentText(m: PyDict): ContentOk | ContentBad {
  const c = m.get("content");
  if (typeof c === "string") return { text: c };
  if (c === null) return { text: "" };
  if (!Array.isArray(c)) return { unsupported: "content_not_text" };
  const parts = c;
  for (const p of parts) {
    if (!(p instanceof PyDict)) return { unsupported: "content_part_not_dict" };
  }
  const allText = parts.every((p) => (p as PyDict).get("type") === "text");
  if (!hasReasoning(m) && allText) {
    // 官方：全是 text 段时**直接拼接**（允许跨段 BPE 合并），不是换行连接
    let s = "";
    for (const p of parts) s += pyStr((p as PyDict).get("text"));
    return { text: s };
  }
  let s = "";
  for (const p of parts) {
    const pd = p as PyDict;
    const t = pd.get("type");
    if (t === "image" || t === "image_url") return { unsupported: "image_content" };
    const txt = pd.get("text");
    if (typeof txt !== "string") return { unsupported: "content_part_without_text" };
    s += txt;
  }
  return { text: s };
}

interface ConvertResult {
  text: string;
  calls: Call[];
  /** 认出了协议块但派发不了 ⇒ **原样保留**（用户要求：不吞并） */
  broken: boolean;
}

/**
 * 历史 assistant 正文里的协议块 → 原生调用块。
 * ⚠️ 只有**全部块都能派发**时才转换；只要有拒派/截断的块，就整段原样保留并记 broken。
 */
function convertContentBlocks(text: string, allowed: string[], specs: ToolSpecs): ConvertResult {
  const d: Record<string, any> = {};
  const r = extractTagCalls(text, allowed, specs, d);
  if (r.calls.length && !r.blocked.length && !r.truncated) {
    return { text: stripSpans(text, r.spans), calls: r.calls, broken: false };
  }
  if (r.calls.length || r.blocked.length || r.truncated) {
    return { text: text, calls: [], broken: true };
  }
  const nv = extractNativeCalls(text, allowed, specs, d);
  if (nv.calls.length && !nv.blocked.length && !nv.truncated) {
    return { text: stripSpans(text, nv.spans), calls: nv.calls, broken: false };
  }
  if (nv.calls.length || nv.blocked.length || nv.truncated) {
    return { text: text, calls: [], broken: true };
  }
  return { text: text, calls: [], broken: false };
}

interface RenderCall {
  name: string;
  args: PyVal;
}

/** 官方 tools 块 */
export function renderToolsBlock(calls: RenderCall[]): string {
  if (!calls.length) return "";
  let s = openTag("tools");
  let index = 0;
  for (const c of calls) {
    index += 1;
    s += openTag("call", [["tool", c.name], ["index", String(index)]]);
    const na = normalizeToolArguments(c.args);
    if (na.jsonBlock !== null) {
      s += openTag("json", [["type", "object"]]) + appendText(na.jsonBlock) + closeTag("json");
    } else {
      for (const [k, t, txt] of na.args) {
        s += openTag("argument", [["key", k], ["type", t]]) + appendText(txt) + closeTag("argument");
      }
    }
    s += closeTag("call");
  }
  return s + closeTag("tools");
}

function structuredCalls(m: PyDict): { calls: RenderCall[] } | { bad: string } {
  const tcs = m.get("tool_calls");
  if (!pyTruthy(tcs)) return { calls: [] };
  if (!Array.isArray(tcs)) return { bad: "tool_calls_not_list" };
  const out: RenderCall[] = [];
  for (const tc of tcs) {
    if (!(tc instanceof PyDict)) return { bad: "tool_call_not_dict" };
    // 官方：tool_call.get("function", tool_call)
    const fn = tc.has("function") ? tc.get("function") : tc;
    if (!(fn instanceof PyDict)) return { bad: "tool_call_function_not_dict" };
    const name = fn.get("name");
    if (typeof name !== "string" || !name) return { bad: "tool_call_without_name" };
    out.push({ name: name, args: fn.get("arguments") });
  }
  return { calls: out };
}

/**
 * 渲染整段历史为原生 XTML 消息块（每条消息一块，调用方按块裁剪）。
 * 返回 null ⇒ 官方会抛异常的情形，本模块不抛：调用方必须退回 legacy 并看 diag。
 */
export function renderKimiNativeHistory(
  messages: PyVal[],
  lastUser: number,
  forwardSystem: boolean,
  allowed: string[],
  specs: ToolSpecs,
  diag: Record<string, unknown>,
  tools: PyVal = null,
): string[] | null {
  // ① 过滤：quest（最后一条 user）不进历史；system/developer 不转发时跳过（与 legacy 一致）
  const filtered: PyVal[] = [];
  for (let i = 0; i < messages.length; i++) {
    if (i === lastUser) continue;
    const m = messages[i];
    if (!(m instanceof PyDict)) {
      diag["kimi_hist_fallback"] = "message_not_dict";
      return null;
    }
    const role = roleStr(m);
    if ((role === "system" || role === "developer") && !forwardSystem) continue;
    filtered.push(m);
  }
  // ①b 官方 build_chat_segments：tools 先 deep_sort_dict，再**在所有消息之前**
  //     输出一条 role="system" type="tool-declare" 块（encoding_k3.py）。
  const decl = renderToolDeclare(tools);
  if (decl !== null) diag["kimi_tool_declare"] = 1;
  if (!filtered.length) return decl !== null ? [decl] : [];

  // ② 官方：先按 tool_call_id 重排工具结果
  const norm = normalizeToolResultMessages(filtered);
  diag["kimi_hist_aligned"] = norm.aligned;

  const blocks: string[] = decl !== null ? [decl] : [];
  let lastToolCalls: PyVal = null;
  let toolIndex = 0;
  let converted = 0;
  let broken = 0;
  let callCount = 0;

  for (const mv of norm.msgs) {
    const m = mv as PyDict;
    const role = roleStr(m);
    if (role === "user" || role === "system") {
      if (role === "system" && pyTruthy(m.get("tools"))) {
        diag["kimi_hist_fallback"] = "system_with_tools";
        return null;
      }
      const attrs: [string, string][] = [["role", role]];
      const nm = m.get("name");
      if (pyTruthy(nm)) attrs.push(["name", pyStr(nm)]);
      const c = contentText(m);
      if ("unsupported" in c) {
        diag["kimi_hist_fallback"] = c.unsupported;
        return null;
      }
      blocks.push(messageBlock(attrs, appendText(c.text)));
      continue;
    }
    if (role === "tool") {
      toolIndex += 1;
      // 官方：message.get("tool", message.get("name"))
      let toolName: PyVal = m.has("tool") ? m.get("tool") : m.get("name");
      if (toolName === null && lastToolCalls !== null && Array.isArray(lastToolCalls)
          && toolIndex <= lastToolCalls.length) {
        const tc = lastToolCalls[toolIndex - 1];
        if (tc instanceof PyDict) {
          const fn = tc.has("function") ? tc.get("function") : tc;
          if (fn instanceof PyDict) toolName = fn.get("name");
        }
      }
      if (toolName === null) {
        diag["kimi_hist_fallback"] = "tool_name_unresolvable";
        return null;
      }
      const c = contentText(m);
      if ("unsupported" in c) {
        diag["kimi_hist_fallback"] = c.unsupported;
        return null;
      }
      blocks.push(messageBlock(
        [["role", "tool"], ["tool", pyStr(toolName)], ["index", String(toolIndex)]],
        appendText(c.text),
      ));
      continue;
    }
    if (role === "assistant") {
      const tcs = m.get("tool_calls");
      lastToolCalls = tcs;
      toolIndex = 0;
      const attrs: [string, string][] = [["role", "assistant"]];
      const nm = m.get("name");
      if (pyTruthy(nm)) attrs.push(["name", pyStr(nm)]);

      // think 通道：官方 message.get("reasoning_content") or message.get("reasoning")
      const rc = m.get("reasoning_content");
      const r2 = m.get("reasoning");
      const reasoning: PyVal = pyTruthy(rc) ? rc : r2;
      let think = "";
      if (reasoning !== null && pyStr(reasoning) !== "") think = pyStr(reasoning);

      const c = contentText(m);
      if ("unsupported" in c) {
        diag["kimi_hist_fallback"] = c.unsupported;
        return null;
      }
      let body = c.text;
      const extra: RenderCall[] = [];
      if (body) {
        const cv = convertContentBlocks(body, allowed, specs);
        // ⚠️ 坏块时 cv.text **就是原文**（convertContentBlocks 保证）⇒ 这里无条件接管正文，
        //    「不吞并」这条不变量只由 convertContentBlocks 一处负责（判据 [14] 打的就是它）
        body = cv.text;
        for (const pair of cv.calls) extra.push({ name: pair[0], args: pair[1] });
        converted += cv.calls.length;
        if (cv.broken) broken += 1;
      }

      const sc = structuredCalls(m);
      if ("bad" in sc) {
        diag["kimi_hist_fallback"] = sc.bad;
        return null;
      }
      const calls = sc.calls.concat(extra);
      callCount += calls.length;

      let s = openTag("message", attrs);
      s += openTag("think") + appendText(think) + closeTag("think");
      s += openTag("response") + appendText(body) + closeTag("response");
      s += renderToolsBlock(calls);
      s += closeTag("message") + XTML_EOM;
      blocks.push(s);
      continue;
    }
    diag["kimi_hist_fallback"] = "unknown_role:" + role;
    return null;
  }

  // 工具声明块不算「消息块」（判据按消息数断言）
  diag["kimi_hist_blocks"] = blocks.length - (decl !== null ? 1 : 0);
  diag["kimi_hist_calls"] = callCount;
  diag["kimi_hist_converted"] = converted;
  diag["kimi_hist_broken"] = broken;
  return blocks;
}
