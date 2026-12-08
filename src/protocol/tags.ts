// tags.ts —— 协议 v2：<tool name="工具名"> 标签信封 + 自由文本参数（2026-12-06 换协议）
//
// ⭐ 为什么换掉 JSON 协议：
//    JSON 要求模型把**长内容**（bash 脚本、文件正文）塞进 JSON 字符串，
//    换行要写成 \n、引号要转义 ⇒ 实测 4.8% 的 tool_call 带**非法转义**（\'），
//    且转义让 token 膨胀、更容易撞上游输出上限（实测最长一条工具调用 2 万字）。
//    标签信封的边界是**局部**的（开/闭标签），参数体是**自由文本**（零转义）。
//
// ⚠️ 已知边界（标签协议的固有代价，openclaw-zero-token 同样如此）：
//    参数值里若出现 </arg>（含 </argument> 这类变体）或 </tool>，会被当成结束标签
//    ⇒ 那次调用解析不完整。
//
// ⭐ 参数识别的**兜底顺序**（2026-12-06 真上游冒烟 A4 抓到后补）：
//    ① <tool> 标签上的属性（除 name 外）② <arg name="k">…</arg>（覆盖①）
//    ③ body 本身是 JSON 对象 ④ 工具有且仅有一个参数 ⑤ 工具有且仅有一个**必填**参数
//    实在判不出来才拒绝（arg_ambiguous）—— 宁可明说，也不要静默派发错的参数。
import { PyDict, PyNum, type PyVal, pyDumps, pyLoads, pyStrip } from "./pyjson.ts";

export type Call = [string, string];

export interface ToolSpec {
  /** 参数名 → JSON Schema 类型 */
  props: Map<string, string>;
  /** 必填参数名（只留 schema 里真的声明过的） */
  required: string[];
}

/** 工具名 → 参数规格 */
export type ToolSpecs = Map<string, ToolSpec>;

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

/** 从客户端下发的 tools 里取参数规格（类型转换 + 判「唯一必填参数」用） */
export function toolSpecs(tools: PyVal): ToolSpecs {
  const out: ToolSpecs = new Map();
  if (!Array.isArray(tools)) return out;
  for (const t of tools.slice(0, 64)) {
    const f = fnOf(t);
    const n = f.get("name");
    if (typeof n !== "string" || !n) continue;
    const props = new Map<string, string>();
    let required: string[] = [];
    const params = f.get("parameters");
    if (params instanceof PyDict) {
      const p = params.get("properties");
      if (p instanceof PyDict) {
        for (const k of p.keys) props.set(k, propTypeOf(p.map.get(k) as PyVal));
      }
      const rq = params.get("required");
      if (Array.isArray(rq)) {
        required = rq.filter((x): x is string => typeof x === "string" && props.has(x));
      }
    }
    if (!out.has(n)) out.set(n, { props: props, required: required });
  }
  return out;
}

// ── 标签识别（容忍大小写 / 引号有无 / 属性顺序）────────────────────────

// ⚠️ 开标签必须在**行首**（前导只允许空白）⇒ 正文里「提到」标签不会被误判成调用，
//    也就不会把正常回答整段吃掉（2026-12-06 本地自检抓到的真问题）。
const OPEN_SRC = "^[ \\t]*<tool\\b([^>]*)>";
const OPEN_RE = new RegExp(OPEN_SRC, "gim");
const ATTR_RE = new RegExp(
  "([A-Za-z_][A-Za-z0-9_.-]*)\\s*=\\s*(?:\"([^\"]*)\"|'([^']*)'|([^\\s>]+))",
  "g",
);
// ⭐ 2026-12-07 生产实证（kimi-k3.1-pro，00:16:39）：同一会话里它把参数标签从
//    <arg name="k"> 漂移成 <argument key="k">（XTML 味的属性名）⇒ 开标签必须容忍
//    <arg 后面跟任意小写字母；属性名 name / key 都认。
// ⚠️ 2026-12-07 08:45 又实证一种：参数**开标签**直接写成 <parameter name="k">（Qwen 味）
//    ⇒ 完整规则见下方 ARG_OPEN_ANY_RE（必须定义在 ZW 之后）。
// ⭐ 结束标签**容忍变体**（2026-12-06 full 冒烟 run 47653172287 抓到）：
//    真上游把 </arg> 写成了 </argument> ⇒ 严格匹配判 arg_unclosed、整次调用被丢，
//    客户端只拿到那句 36 字的说明（顾问扣分就来自这一条）。
//    ⇒ 现在 </arg 后面跟任意小写字母都算结束（</arg> / </args> / </argument>）。
const ARG_CLOSE_RE = new RegExp("</arg[a-z]*\\s*>", "i");
const CLOSE_RE = new RegExp("</tool\\s*>", "i");

// ⭐⭐ 2026-12-07 生产实证（kimi-k3.1-pro 长会话，11 条 truncated_tag）：
//    模型把四家协议**混着写** —— 开 <tool name="…">（我们教的）+ 参数用 <argument key="…">
//    （XTML 味）+ 收尾却是 </parameter> / </invoke> / </function> / </tool_call>
//    （标签名里还夹零宽字符 U+200B）。
//    旧解析器只认 </tool> 与 </arg…> ⇒ 整块判 truncated_tag 剥掉 ⇒ 客户端拿不到调用
//    ⇒ 用户看到「写着写着不执行了，但它明明有行动趋势」。
//
// ⇒ 容忍范围**只按实证来**（不许瞎加）：
//    · 块收尾：</tool> 找不到时，认 </invoke> / </function> / </tool_call>（零宽容忍）；
//      且**只在下一个 <tool 开标签之前**找（不许跨块吞）。
//    · 参数收尾：</arg…> 找不到时，认 </parameter>。
//    ⛔ 仍然拒派：一个参数都收不了尾（真截断）/ 块完全没有收尾 / 参数开标签写坏
//       （半截命令不许执行）。
const ZW = "[\\u200b-\\u200d\\ufeff]*";
// ⭐⭐ 2026-12-07 生产实证（deepseek-v4.1-flash，16:02 那批）：模型把 <tool name="run_code">
//    与 DSML 参数标签**混着写** ⇒ <｜DSML｜ parameter name="description">…</｜DSML｜ parameter>
//    ⇒ 参数表认不出来 ⇒ arg_ambiguous 拒派 ⇒ 用户看到「说一半停住了」。
// ⇒ 参数开/闭标签允许 **DSML 前缀**。
// ⚠️ 分隔符只认官方**单竖线** `｜DSML｜`（dsml_token = "｜DSML｜"）：
//    双竖线是我们**教错过**的形状（用户指示：历史不用管，清空一次上下文）⇒ 不兼容。
const DSMLP = "(?:[｜|]{1,2}\\s*DSML\\s*[｜|]{1,2}\\s*)?";
const FOREIGN_BLOCK_CLOSE_RE = new RegExp(
  "</" + ZW + "(?:invoke|function|tool_call)" + ZW + "\\s*>", "i");
//: ⛔ 只按实证放宽：DSML 前缀（官方单竖线）+ 零宽字符。
const FOREIGN_ARG_CLOSE_RE = new RegExp(
  "</" + ZW + "(?:" + DSMLP + "parameter|parameter)" + ZW + "\\s*>", "i");
// ⭐⭐ 2026-12-07 08:45:01 生产实证（kimi-k3.1-pro，A/B 的 a 臂）：模型写的是
//    <tool name="write"> + <parameter name="path">…</parameter> + <parameter name="content">…</parameter>
//    旧规则只认 <arg…> ⇒ 参数表解析成空 ⇒ arg_ambiguous **拒派** ⇒ 客户端只拿到 161 字正文
//    ⇒ 用户看到「opencode 又说一半停住了」（上游给了完整调用，是投递层丢的）。
//    ⇒ 容忍范围**只按实证**：<arg…> / <argument…> / <parameter …>；属性名仍是 name / key。
//    ⛔ 不放宽收尾：参数仍必须以 </arg…> 或 </parameter> 收尾，否则 arg_unclosed 拒派。

const ARG_OPEN_ANY_RE = new RegExp(
  "<(?:" + ZW + "arg[a-z]*|" + ZW + "parameter|" + DSMLP + "(?:arg[a-z]*|parameter))\\b([^>]*)>", "gi");
//: 块收尾之后紧跟的外来标签残片（</function> / </tool_call> / <tool_call> …）⇒ 一并剥掉
const JUNK_RE = new RegExp(
  "(?:\\s*</?" + ZW + "(?:tool_call|function_call|function|invoke|calls|parameter|argument|arg)\\b[^>\\n]*>"
  + "|\\s*</" + ZW + "tool\\s*>)+", "g");

/** 标签上的全部属性 ⇒ [[名, 值]] */
function attrsOf(s: string): [string, string][] {
  const out: [string, string][] = [];
  ATTR_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ATTR_RE.exec(s)) !== null) {
    const v = m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || ""));
    out.push([m[1], v]);
  }
  return out;
}

function attrName(attrs: string): string {
  for (const [k, v] of attrsOf(attrs)) {
    if (k === "name" || k === "key") return pyStrip(v);
  }
  return "";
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
export function coerce(raw: string, type: string, d: Record<string, any>, where: string): PyVal {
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
  /** 认出了标签块但**不能派发**（白名单外 / 参数判不出来 / 截断） */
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
    const tagAttrs = attrsOf(m[1] || "");
    let name = "";
    for (const [k, v] of tagAttrs) {
      if (k === "name") { name = pyStrip(v); break; }
    }
    const rest = src.slice(openEnd);
    let cm = CLOSE_RE.exec(rest);
    if (!cm) {
      // ⭐ 2026-12-07：</tool> 缺失时认外来收尾（</invoke> / </function> / </tool_call>），
      //    且只在**下一个 <tool 开标签之前**找（不许跨块吞）
      const nx = new RegExp(OPEN_SRC, "gim").exec(rest);
      const scoped = nx ? rest.slice(0, nx.index) : rest;
      cm = FOREIGN_BLOCK_CLOSE_RE.exec(scoped);
    }
    if (!cm) {
      // ⚠️ 没闭合 ⇒ 上游输出被截断：整块**不派发**（半截命令不许执行）
      out.truncated = true;
      out.blocked.push({ name: name || "?", reason: "truncated_tag" });
      out.spans.push([openStart, src.length]);
      break;
    }
    const body = rest.slice(0, cm.index);
    let blockEnd = openEnd + cm.index + cm[0].length;
    // ⭐ 收尾之后紧跟的外来标签残片一并剥掉（不许漏进正文）
    JUNK_RE.lastIndex = blockEnd;
    const jm = JUNK_RE.exec(src);
    if (jm !== null && jm.index === blockEnd) blockEnd += jm[0].length;
    out.spans.push([openStart, blockEnd]);
    if (!name) {
      out.blocked.push({ name: "?", reason: "no_name" });
      continue;
    }
    if (!(allowed || []).includes(name)) {
      out.blocked.push({ name: name, reason: "name_rejected" });
      continue;
    }
    const spec = specs.get(name) || { props: new Map<string, string>(), required: [] as string[] };
    const args = new PyDict();

    // ① <tool> 标签上的属性（除 name 外）当参数
    for (const [k, v] of tagAttrs) {
      if (k === "name") continue;
      args.set(k, coerce(v, spec.props.get(k) || "any", d, name + "." + k));
    }

    // ② <arg name="k">…</arg>（覆盖同名属性）
    let bad = "";
    ARG_OPEN_ANY_RE.lastIndex = 0;
    let am: RegExpExecArray | null;
    while ((am = ARG_OPEN_ANY_RE.exec(body)) !== null) {
      const k = attrName(am[1] || "");
      const after = body.slice(am.index + am[0].length);
      let ac = ARG_CLOSE_RE.exec(after);
      // ⭐ 2026-12-07：参数用 </parameter> 收尾（模型混写）也认
      if (!ac) ac = FOREIGN_ARG_CLOSE_RE.exec(after);
      if (!ac) { bad = "arg_unclosed"; break; }
      if (!k) { bad = "arg_no_name"; break; }
      const raw = trimTagValue(after.slice(0, ac.index));
      args.set(k, coerce(raw, spec.props.get(k) || "any", d, name + "." + k));
    }
    if (bad) {
      out.blocked.push({ name: name, reason: bad });
      continue;
    }

    if (!args.keys.length) {
      const raw = pyStrip(body);
      // ③ body 本身是 JSON 对象 ⇒ 当参数表（键必须在 schema 里，否则明说）
      let handled = false;
      if (raw) {
        const jr = pyLoads(raw);
        if (jr.ok && jr.value instanceof PyDict) {
          const keys = jr.value.keys;
          const unknown = keys.filter((k) => spec.props.size > 0 && !spec.props.has(k));
          if (unknown.length) {
            out.blocked.push({ name: name, reason: "arg_unknown_keys" });
            continue;
          }
          for (const k of keys) args.set(k, (jr.value as PyDict).map.get(k) as PyVal);
          noteList(d, "args_json_body", name);
          handled = true;
        }
      }
      if (!handled) {
        // ④ 工具有且仅有一个参数 ⑤ 有且仅有一个必填参数
        if (spec.props.size === 1) {
          const k = Array.from(spec.props.keys())[0];
          args.set(k, coerce(raw, spec.props.get(k) || "any", d, name + "." + k));
        } else if (spec.required.length === 1) {
          const k = spec.required[0];
          args.set(k, coerce(raw, spec.props.get(k) || "any", d, name + "." + k));
          noteList(d, "args_single_required", name);
        } else {
          out.blocked.push({ name: name, reason: "arg_ambiguous" });
          continue;
        }
      }
    }
    out.calls.push([name, pyDumps(args)]);
  }
  return out;
}

/** stripSpans：把区间从正文里剥掉（保持剩余文字顺序） */
/**
 * 剥掉「孤立残片」：没有配对开标签的闭合标签、没有配对闭合的开标签。
 * ⭐ 2026-12-08 真实语料回归（298 条）抓到：上游写残后残片会漏进正文给用户看到
 *   （例：嵌套 <tool name="a"><tool name="b">… 只派 b，a 的开标签留在正文里）。
 * ⚠️ **反引号内的提及不动**（正文里讨论 </parameter> 是合法的）。
 */
/**
 * 调用场景下**剥掉所有完整标签块**（含未被识别成调用的孤儿块）。
 * ⭐ 2026-12-08 真实语料抓到：一个答复派出了 1 个调用后，后面还有一段
 *   `<arg name="path">…</arg>`（没有 <tool> 外壳）⇒ 标签计数平衡 ⇒ 孤立残片规则剥不掉 ⇒ 漏给用户。
 * ⚠️ 只在**已确认是调用场景**时用（正文里不会出现完整标签块）。
 */
export function stripAllTagBlocks(text: string): string {
  if (!text) return text;
  let out = text;
  // 反复剥，直到不再变化（处理嵌套/连续块）
  for (let i = 0; i < 8; i++) {
    const before = out;
    // ⚠️ 闭合标签**不要求同名**：上游会混用（<arg name="content">…</parameter>）
    out = out.replace(/<(tool|arg|argument|parameter|invoke|calls|function|tool_call)\b[^>]*>[\s\S]*?<\/(?:tool|arg|argument|parameter|invoke|calls|function|tool_call)\s*>/gi, "");
    if (out === before) break;
  }
  return stripDanglingTags(out, true);
}

export function stripDanglingTags(text: string, aggressive: boolean = false): string {
  if (!text) return text;
  const keep: string[] = [];
  // aggressive=true（确认是调用场景）⇒ 不做反引号保护：参数内容里出现反引号时，
  //   保护会让标签计数错乱、残片剥不掉（2026-12-08 真实语料回归抓到 3 条）。
  const masked = aggressive ? text : text.replace(/`[^`]*`/g, (m) => {
    keep.push(m);
    return "\u0000" + String(keep.length - 1) + "\u0000";
  });
  let out = masked;
  const NAMES = ["tool", "arg", "argument", "parameter", "invoke", "calls", "function", "tool_call"];
  for (const n of NAMES) {
    const opensRe = new RegExp("<" + n + "\\b[^>]*>", "gi");
    const closesRe = new RegExp("</" + n + "\\s*>", "gi");
    const opens = (out.match(opensRe) || []).length;
    const closes = (out.match(closesRe) || []).length;
    if (closes > opens) {
      let extra = closes - opens;
      out = out.replace(closesRe, (m) => { if (extra > 0) { extra -= 1; return ""; } return m; });
    }
    if (opens > closes) {
      let extra = opens - closes;
      out = out.replace(opensRe, (m) => { if (extra > 0) { extra -= 1; return ""; } return m; });
    }
  }
  out = out.replace(/\u0000(\d+)\u0000/g, (_, i) => keep[Number(i)]);
  return out;
}

export function stripSpans(text: string, spans: [number, number][]): string {
  if (!spans.length) return text;
  const sorted = spans.slice().sort((a, b) => a[0] - b[0]);
  let out = "";
  let pos = 0;
  for (const [s, e] of sorted) {
    // 2026-12-08: tool block 与 bare invoke block 的区间会重叠；旧逻辑 continue 会整段跳过，残片漏进正文。
    // => 合并重叠（只延伸尾巴）。
    if (e <= pos) continue;
    if (s < pos) { pos = Math.max(pos, e); continue; }
    out += text.slice(pos, s);
    pos = e;
  }
  out += text.slice(pos);
  return pyStrip(out);
}