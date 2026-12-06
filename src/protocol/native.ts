// native.ts —— 各家模型的**原生工具调用信封**兜底识别（2026-12-07）
//
// ⭐ 为什么需要（真实事故取证）：
//    2026-12-06 23:34:03 deepseek-v4.1-flash 自发吐了 DeepSeek 原生 DSML 信封
//    （<｜｜DSML｜｜ calls> / invoke name=… / parameter name=… string="true"），
//    网关只认 <tool name="…"> ⇒ 判成纯文本（tool_calls=0、proto_broken=0，静默）
//    ⇒ 原样回给客户端 ⇒ 客户端存进历史 ⇒ 下一轮作为 [助手] 再喂回上游
//    （trace 23:34:04 / 23:35:30 两条 question 里都有它）⇒ 自我强化。
//
// ⭐ 只做**解析侧兜底**：<tool> 标签协议一个字节不改（2026-12-07 五家真实探针：
//    deepseek / kimi / glm / qwen / doubao 全部 finish=tool_calls、tool_calls=1）。
//    只有在**没解析出任何 <tool> 调用**时才认原生信封。
//    ⛔ 不在提示词里教模型吐原生信封：JSON 类信封（Qwen / GLM）要求把长内容转义，
//    正是协议 v2 换掉 JSON 的原因（实测 4.8% 非法转义、最长一条工具调用 2 万字）。
//
// ⚠️ 误伤防线：只有「结构完整且认得出工具名」才当信封；正文里提到 <tool_call> 这类字样
//    不会命中（要求 JSON 分支同时有 name + arguments/parameters；arg_key 分支要求有
//    至少一对 <arg_key>/<arg_value> 或工具名在白名单里；Kimi/DSML 用的是专用 token）。
//    认出来却派发不了（白名单外 / 参数坏了 / 截断）⇒ 记 blocked，绝不静默当正文。
import { PyDict, pyDumps, pyLoads, pyStrip, type PyVal } from "./pyjson.ts";
import { coerce, type Call, type ToolSpecs } from "./tags.ts";

/** 一个认出来的原生调用块 */
interface RawBlock {
  family: string;
  name: string;
  span: [number, number];
  /** JSON 形态的参数表（Qwen / Kimi / GLM-JSON） */
  args: PyDict | null;
  /** 文本形态的键值（DSML parameter / GLM arg_key-arg_value）：[键, 原文, 是否字符串] */
  kv: [string, string, string][] | null;
  /** 认出来了但不能用（截断 / 参数坏） */
  reason: string;
}

interface Scan {
  blocks: RawBlock[];
  spans: [number, number][];
  truncated: boolean;
  families: string[];
}

function newScan(): Scan {
  return { blocks: [], spans: [], truncated: false, families: [] };
}

function noteFamily(out: Scan, f: string): void {
  if (!out.families.includes(f)) out.families.push(f);
}

const ATTR_RE = /([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g;

function attrOf(s: string, key: string): string {
  ATTR_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ATTR_RE.exec(s)) !== null) {
    if (m[1] === key) return m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || ""));
  }
  return "";
}

/** 去掉紧邻开/闭标签的那一个换行（保留其余缩进与内容） */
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

// ── ① DeepSeek DSML ─────────────────────────────────────────────────────
//
// 实测字节（trace 2026-12-06 23:34:03）：
//   <｜｜DSML｜｜ calls>
//   <｜｜DSML｜｜ invoke name="run_code">
//   <｜｜DSML｜｜ parameter name="code" string="true">…</｜｜DSML｜｜ parameter>
//   </｜｜DSML｜｜ invoke>
//   </｜｜DSML｜｜ calls>
// 同时容忍官方的单竖线写法 <｜DSML｜function_calls> / <｜DSML｜invoke …>。
const DSML_TAG_RE = /<(\/?)[｜|]{1,2}\s*DSML\s*[｜|]{1,2}\s*([A-Za-z_][A-Za-z0-9_]*)([^>]*)>/g;

function scanDsml(src: string, out: Scan): void {
  DSML_TAG_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  let outerStart = -1;
  let outerEnd = -1;
  let inv: { name: string; start: number; kv: [string, string, string][] } | null = null;
  let pOpen: { k: string; strFlag: string; start: number } | null = null;
  let seen = false;
  while ((m = DSML_TAG_RE.exec(src)) !== null) {
    seen = true;
    const closing = m[1] === "/";
    const tag = m[2].toLowerCase();
    const attrs = m[3] || "";
    const tagEnd = m.index + m[0].length;
    if (tag === "calls" || tag === "function_calls") {
      if (!closing) { if (outerStart < 0) outerStart = m.index; }
      else outerEnd = tagEnd;
      continue;
    }
    if (tag === "invoke" || tag === "function_call") {
      if (!closing) {
        if (inv) {
          // 上一个 invoke 没闭合 ⇒ 截断
          out.truncated = true;
          out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, src.length], args: null, kv: null, reason: "native_truncated" });
          inv = null;
        }
        inv = { name: attrOf(attrs, "name"), start: m.index, kv: [] };
        pOpen = null;
      } else if (inv) {
        out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, tagEnd], args: null, kv: inv.kv, reason: inv.name ? "" : "native_no_name" });
        inv = null;
        pOpen = null;
      }
      continue;
    }
    if (tag === "parameter") {
      if (!closing) {
        pOpen = { k: attrOf(attrs, "name"), strFlag: attrOf(attrs, "string"), start: tagEnd };
      } else if (pOpen && inv) {
        inv.kv.push([pOpen.k, trimTagValue(src.slice(pOpen.start, m.index)), pOpen.strFlag]);
        pOpen = null;
      }
      continue;
    }
  }
  if (!seen) return;
  noteFamily(out, "dsml");
  if (inv) {
    out.truncated = true;
    out.blocks.push({ family: "dsml", name: inv.name || "?", span: [inv.start, src.length], args: null, kv: null, reason: "native_truncated" });
  }
  if (outerStart >= 0) {
    if (outerEnd > outerStart) out.spans.push([outerStart, outerEnd]);
    else { out.truncated = true; out.spans.push([outerStart, src.length]); }
  }
}

// ── ② Qwen / GLM：<tool_call> 块 ────────────────────────────────────────
//
// Qwen3：<tool_call>{"name": "x", "arguments": {…}}</tool_call>
// GLM-4.5：<tool_call>x <arg_key>k</arg_key> <arg_value>v</arg_value> </tool_call>
const TC_OPEN_RE = /<tool_call\s*>/gi;
const TC_CLOSE_RE = /<\/tool_call\s*>/i;
const ARG_PAIR_RE = /<arg_key\s*>([\s\S]*?)<\/arg_key\s*>\s*<arg_value\s*>([\s\S]*?)<\/arg_value\s*>/g;

function scanToolCallBlocks(src: string, out: Scan): void {
  TC_OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = TC_OPEN_RE.exec(src)) !== null) {
    const openStart = m.index;
    const openEnd = openStart + m[0].length;
    const rest = src.slice(openEnd);
    const cm = TC_CLOSE_RE.exec(rest);
    const body = cm ? rest.slice(0, cm.index) : rest;
    const blockEnd = cm ? openEnd + cm.index + cm[0].length : src.length;
    const raw = pyStrip(body);

    let name = "";
    let args: PyDict | null = null;
    let kv: [string, string, string][] | null = null;
    let reason = "";
    let recognized = false;
    let family = "";

    if (raw.startsWith("{")) {
      const jr = pyLoads(raw);
      if (jr.ok && jr.value instanceof PyDict) {
        const n = jr.value.get("name");
        const hasArgs = jr.value.has("arguments") || jr.value.has("parameters");
        if (typeof n === "string" && n && hasArgs) {
          recognized = true;
          family = "qwen";
          name = n;
          const a = jr.value.has("arguments") ? jr.value.get("arguments") : jr.value.get("parameters");
          if (a instanceof PyDict) args = a;
          else if (typeof a === "string") {
            const r2 = pyLoads(pyStrip(a));
            if (r2.ok && r2.value instanceof PyDict) args = r2.value;
            else reason = "native_bad_args";
          } else if (a === null) args = new PyDict();
          else reason = "native_bad_args";
        }
      }
    } else {
      const nm = /^([A-Za-z0-9_.\-:]+)/.exec(raw);
      const pairs: [string, string, string][] = [];
      ARG_PAIR_RE.lastIndex = 0;
      let pm: RegExpExecArray | null;
      while ((pm = ARG_PAIR_RE.exec(raw)) !== null) {
        pairs.push([pyStrip(pm[1]), trimTagValue(pm[2]), "true"]);
      }
      const nmName = nm ? nm[1] : "";
      // ⛔ 必须有至少一对 <arg_key>/<arg_value>：只凭「工具名在白名单」认信封，
      //    正文里写一句「用 <tool_call>run_code 调用」就会把后文整段吃掉（误伤）。
      if (pairs.length) {
        recognized = true;
        family = "glm";
        name = nmName;
        kv = pairs;
        if (!name) reason = "native_no_name";
      }
    }

    if (!recognized) continue; // 正文里只是提到 <tool_call> ⇒ 不当信封，一个字节都不动
    noteFamily(out, family);
    if (!cm) {
      out.truncated = true;
      out.blocks.push({ family: family, name: name || "?", span: [openStart, src.length], args: null, kv: null, reason: "native_truncated" });
      break;
    }
    out.blocks.push({ family: family, name: name || "?", span: [openStart, blockEnd], args: args, kv: kv, reason: reason });
  }
}

// ── ③ Kimi：special token 段 ────────────────────────────────────────────
//
// Kimi K2：<|tool_calls_section_begin|>
//          <|tool_call_begin|>functions.name:0<|tool_call_argument_begin|>{json}<|tool_call_end|>
//          <|tool_calls_section_end|>
const KIMI_CALL_RE =
  /<\|tool_call_begin\|>\s*([\s\S]*?)<\|tool_call_argument_begin\|>\s*([\s\S]*?)<\|tool_call_end\|>/g;
const KIMI_BEGIN_RE = /<\|tool_call_begin\|>/g;
const KIMI_SECTION_RE = /<\|tool_calls_section_(?:begin|end)\|>/g;

function kimiName(id: string): string {
  let s = pyStrip(id);
  if (s.startsWith("functions.")) s = s.slice("functions.".length);
  const i = s.lastIndexOf(":");
  if (i > 0 && /^\d+$/.test(s.slice(i + 1))) s = s.slice(0, i);
  return pyStrip(s);
}

function scanKimi(src: string, out: Scan): void {
  let seen = false;
  KIMI_CALL_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = KIMI_CALL_RE.exec(src)) !== null) {
    seen = true;
    const name = kimiName(m[1]);
    const span: [number, number] = [m.index, m.index + m[0].length];
    let args: PyDict | null = null;
    let reason = "";
    if (!name) reason = "native_no_name";
    else {
      const r = pyLoads(pyStrip(m[2]));
      if (r.ok && r.value instanceof PyDict) args = r.value;
      else reason = "native_bad_args";
    }
    out.blocks.push({ family: "kimi", name: name || "?", span: span, args: args, kv: null, reason: reason });
  }
  // 段标记 / 半截的 begin ⇒ 也要从正文里剥掉（不然残片会进客户端历史）
  KIMI_BEGIN_RE.lastIndex = 0;
  let b: RegExpExecArray | null;
  while ((b = KIMI_BEGIN_RE.exec(src)) !== null) {
    seen = true;
    // 已被完整块覆盖的 begin 不重复处理
    if (out.blocks.some((x) => b !== null && x.span[0] <= (b as RegExpExecArray).index && (b as RegExpExecArray).index < x.span[1])) continue;
    out.truncated = true;
    out.spans.push([b.index, src.length]);
    out.blocks.push({ family: "kimi", name: "?", span: [b.index, src.length], args: null, kv: null, reason: "native_truncated" });
    break;
  }
  KIMI_SECTION_RE.lastIndex = 0;
  let s: RegExpExecArray | null;
  while ((s = KIMI_SECTION_RE.exec(src)) !== null) {
    seen = true;
    out.spans.push([s.index, s.index + s[0].length]);
  }
  if (seen) noteFamily(out, "kimi");
}

function scanAll(src: string): Scan {
  const out = newScan();
  if (!src) return out;
  if (src.includes("DSML")) scanDsml(src, out);
  if (/<tool_call/i.test(src)) scanToolCallBlocks(src, out);
  if (src.includes("<|tool_call")) scanKimi(src, out);
  return out;
}

/**
 * extractNativeCalls：把认出来的原生信封变成可派发的调用。
 * 认出来却派发不了 ⇒ blocked（调用方必须记 proto_broken，不许静默当正文）。
 */
export function extractNativeCalls(
  text: string,
  allowed: string[],
  specs: ToolSpecs,
  d: Record<string, any>,
): { calls: Call[]; blocked: { name: string; reason: string }[]; truncated: boolean; spans: [number, number][]; families: string[] } {
  const sc = scanAll(text || "");
  const calls: Call[] = [];
  const blocked: { name: string; reason: string }[] = [];
  const spans: [number, number][] = sc.spans.slice();
  const allow = allowed || [];
  for (const b of sc.blocks) {
    spans.push(b.span);
    if (b.reason) { blocked.push({ name: b.name, reason: b.reason }); continue; }
    if (!allow.includes(b.name)) { blocked.push({ name: b.name, reason: "name_rejected" }); continue; }
    const spec = specs.get(b.name) || { props: new Map<string, string>(), required: [] as string[] };
    let args: PyDict;
    if (b.args) {
      args = b.args;
    } else {
      args = new PyDict();
      for (const [k, raw, strFlag] of b.kv || []) {
        if (!k) { blocked.push({ name: b.name, reason: "native_no_arg_name" }); args = new PyDict(); break; }
        if (strFlag === "false") {
          const r = pyLoads(pyStrip(raw));
          args.set(k, (r.ok ? (r.value as PyVal) : raw) as PyVal);
        } else {
          args.set(k, coerce(raw, spec.props.get(k) || "any", d, b.name + "." + k));
        }
      }
    }
    calls.push([b.name, pyDumps(args)]);
  }
  return { calls: calls, blocked: blocked, truncated: sc.truncated, spans: spans, families: sc.families };
}

/**
 * stripNativeEnvelopes：只剥不派发（入站历史清洗用）。
 * ⛔ 纪律③：吞掉必须留痕 ⇒ 返回 n，调用方记进请求日志。
 */
export function stripNativeEnvelopes(text: string): { out: string; n: number } {
  if (!text) return { out: text, n: 0 };
  const sc = scanAll(text);
  if (!sc.spans.length && !sc.blocks.length) return { out: text, n: 0 };
  const spans = sc.spans.concat(sc.blocks.map((b) => b.span));
  const sorted = spans.slice().sort((a, b) => a[0] - b[0]);
  let out = "";
  let pos = 0;
  for (const [s, e] of sorted) {
    if (s < pos) continue;
    out += text.slice(pos, s);
    pos = e;
  }
  out += text.slice(pos);
  return { out: out, n: spans.length };
}
