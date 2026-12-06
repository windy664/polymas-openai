// tags.ts —— 协议 v2：<tool name="工具名"> 标签信封 + 自由文本参数（2026-12-06 换协议）
//
// ⭐ 为什么换掉 JSON 协议：
//    JSON 要求模型把**长内容**（bash 脚本、文件正文）塞进 JSON 字符串，
//    换行要写成 \n、引号要转义 ⇒ 实测 4.8% 的 tool_call 带**非法转义**（\'），
//    且转义让 token 膨胀、更容易撞上游输出上限（实测最长一条工具调用 2 万字）。
//    标签信封的边界是**局部**的（开/闭标签），参数体是**自由文本**（零转义）。
//
// ⚠️ 已知边界（标签协议的固有代价，openclaw-zero-token 同样如此）：
//    参数值里若出现 </arg> 或 </tool>，会被当成结束标签 ⇒ 那次调用解析不完整。
import { PyDict, PyNum, type PyVal, pyDumps, pyLoads, pyStrip } from "./pyjson.ts";

export type Call = [string, string];

/** 工具名 → (参数名 → JSON Schema 类型) */
export type ToolSpecs = Map<string, Map<string, string>>;

function fnOf(t: PyVal): PyDict {
  if (!(t instanceof PyDict)) return new PyDict();
  const f = t.get("function");
  return f instanceof PyDict ? f : t;
}

function propTypeOf(prop: PyVal): string {
  if (!(prop instanceof PyDict)) return "any";
  const t = prop.get("type");
  if (typeof t === "string" && t) return t;
  if (prop.has("properties")) return "object";
  if (prop.has("items")) return "array";
  return "any";
}

/** 从客户端下发的 tools 里取「参数名 → 类型」（解析时做类型转换用） */
export function toolSpecs(tools: PyVal): ToolSpecs {
  const out: ToolSpecs = new Map();
  if (!Array.isArray(tools)) return out;
  for (const t of tools.slice(0, 64)) {
    const f = fnOf(t);
    const n = f.get("name");
    if (typeof n !== "string" || !n) continue;
    const m = new Map<string, string>();
    const params = f.get("parameters");
    if (params instanceof PyDict) {
      const props = params.get("properties");
      if (props instanceof PyDict) {
        for (const k of props.keys) m.set(k, propTypeOf(props.map.get(k) as PyVal));
      }
    }
    if (!out.has(n)) out.set(n, m);
  }
  return out;
}

// ── 标签识别（容忍大小写 / 引号有无 / 属性顺序）────────────────────────

// ⚠️ 开标签必须在**行首**（前导只允许空白）⇒ 正文里「提到」标签不会被误判成调用，
//    也就不会把正常回答整段吃掉（2026-12-06 本地自检抓到的真问题）。
const OPEN_RE = new RegExp("^[ \\t]*<tool\\b([^>]*)>", "gim");
const NAME_RE = new RegExp("\\bname\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)'|([^\\s>]+))", "i");
const ARG_OPEN_RE = new RegExp("<arg\\b([^>]*)>", "gi");
const ARG_CLOSE_RE = new RegExp("</arg\\s*>", "i");
const CLOSE_RE = new RegExp("</tool\\s*>", "i");

function attrName(attrs: string): string {
  const m = NAME_RE.exec(attrs);
  if (!m) return "";
  return pyStrip(m[1] !== undefined ? m[1] : (m[2] !== undefined ? m[2] : (m[3] || "")));
}

/** 标签单独占一行时，去掉紧邻开/闭标签的那一个换行（保留其余缩进与内容） */
function trimTagValue(raw: string): string {
  let s = raw;
  if (s.startsWith("\r\n")) s = s.slice(2);
  else if (s.startsWith("\n")) s = s.slice(1);
  if (s.endsWith("\r\n")) s = s.slice(0, -2);
  else if (s.endsWith("\n")) s = s.slice(0, -1);
  return s;
}

function noteList(d: Record<string, any>, key: string, v: string): void {
  const cur = d[key];
  if (Array.isArray(cur)) { if (!cur.includes(v)) cur.push(v); }
  else d[key] = [v];
}

/** 按 schema 声明的类型转换参数值；转不动就**原样保留字符串**并记 diag（不许静默丢） */
function coerce(raw: string, type: string, d: Record<string, any>, where: string): PyVal {
  const t = (type || "any").toLowerCase();
  if (t === "string" || t === "any" || !t) return raw;
  const s = pyStrip(raw);
  if (t === "integer" || t === "number") {
    const isInt = /^[+-]?\d+$/.test(s);
    const isFloat = /^[+-]?(\d+\.\d*|\.\d+)([eE][+-]?\d+)?$/.test(s);
    if (isInt || (t === "number" && isFloat)) return new PyNum(s);
    noteList(d, "arg_type_fallback", where);
    return raw;
  }
  if (t === "boolean") {
    const low = s.toLowerCase();
    if (low === "true") return true;
    if (low === "false") return false;
    noteList(d, "arg_type_fallback", where);
    return raw;
  }
  if (t === "object" || t === "array") {
    const r = pyLoads(s);
    if (r.ok) return r.value as PyVal;
    noteList(d, "arg_json_fallback", where);
    return raw;
  }
  return raw;
}

export interface TagParse {
  calls: Call[];
  /** 认出了标签块但**不能派发**（白名单外 / 参数歧义 / 截断） */
  blocked: { name: string; reason: string }[];
  truncated: boolean;
  /** 需要从正文里剥掉的区间 [start, end) */
  spans: [number, number][];
}

/** extractTagCalls：从正文里取 <tool> 调用（顺序保持；多个块 ⇒ 多个调用） */
export function extractTagCalls(
  text: string,
  allowed: string[],
  specs: ToolSpecs,
  d: Record<string, any>,
): TagParse {
  const out: TagParse = { calls: [], blocked: [], truncated: false, spans: [] };
  const src = text || "";
  if (!src) return out;
  OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = OPEN_RE.exec(src)) !== null) {
    const openStart = m.index;
    const openEnd = m.index + m[0].length;
    const name = attrName(m[1] || "");
    const rest = src.slice(openEnd);
    const cm = CLOSE_RE.exec(rest);
    if (!cm) {
      // ⚠️ 没闭合 ⇒ 上游输出被截断：整块**不派发**（半截命令不许执行）
      out.truncated = true;
      out.blocked.push({ name: name || "?", reason: "truncated_tag" });
      out.spans.push([openStart, src.length]);
      break;
    }
    const body = rest.slice(0, cm.index);
    const blockEnd = openEnd + cm.index + cm[0].length;
    out.spans.push([openStart, blockEnd]);
    if (!name) {
      out.blocked.push({ name: "?", reason: "no_name" });
      continue;
    }
    if (!(allowed || []).includes(name)) {
      out.blocked.push({ name: name, reason: "name_rejected" });
      continue;
    }
    const spec = specs.get(name) || new Map<string, string>();
    const args = new PyDict();
    let argCount = 0;
    ARG_OPEN_RE.lastIndex = 0;
    let am: RegExpExecArray | null;
    while ((am = ARG_OPEN_RE.exec(body)) !== null) {
      const k = attrName(am[1] || "");
      const after = body.slice(am.index + am[0].length);
      const ac = ARG_CLOSE_RE.exec(after);
      if (!ac) {
        // 参数没闭合 ⇒ 整次调用不派发
        out.blocked.push({ name: name, reason: "arg_unclosed" });
        argCount = -1;
        break;
      }
      if (!k) {
        out.blocked.push({ name: name, reason: "arg_no_name" });
        argCount = -1;
        break;
      }
      const raw = trimTagValue(after.slice(0, ac.index));
      args.set(k, coerce(raw, spec.get(k) || "any", d, name + "." + k));
      argCount += 1;
    }
    if (argCount < 0) continue;
    if (argCount === 0) {
      // ⭐ 没有 <arg> ⇒ 整个 body 就是**唯一参数**的值（零转义，最省事）
      const keys = Array.from(spec.keys());
      if (keys.length !== 1) {
        out.blocked.push({ name: name, reason: "arg_ambiguous" });
        continue;
      }
      const k = keys[0];
      args.set(k, coerce(pyStrip(body), spec.get(k) || "any", d, name + "." + k));
    }
    out.calls.push([name, pyDumps(args)]);
  }
  return out;
}

/** stripSpans：把区间从正文里剥掉（保持剩余文字顺序） */
export function stripSpans(text: string, spans: [number, number][]): string {
  if (!spans.length) return text;
  const sorted = spans.slice().sort((a, b) => a[0] - b[0]);
  let out = "";
  let pos = 0;
  for (const [s, e] of sorted) {
    if (s < pos) continue;
    out += text.slice(pos, s);
    pos = e;
  }
  out += text.slice(pos);
  return pyStrip(out);
}