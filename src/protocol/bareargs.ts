// bareargs.ts —— 「外壳丢失的裸参数块」⇒ 用工具 schema **签名反推**工具名，重建调用
//
// ⭐⭐ 2026-12-07 用户要求：**修转换层本身，不许逐个形状打补丁**。
//    生产实证（deepseek-v4.1-flash，12-07 15:13:55）：模型把 <tool name="run_code"> 外壳整个丢掉，
//    只剩一串裸参数块：
//      <arg key="description" string="true">…</arg>
//      <arg key="timeout_ms" string="true">180000</arg>
//      <arg key="code" string="true">…</arg>
//    ⇒ 旧链路认不出任何调用 ⇒ 判协议坏 ⇒ 重发还是同样形状 ⇒ **502，deepseek 直接不可用**。
//
// ⭐ 转换层的做法（协议层，不是形状补丁）：
//    外壳丢了，但**参数名集合还在**，而客户端下发的 tools 里每个工具都有 JSON Schema。
//    ⇒ 用「参数名集合」当签名去匹配 schema：
//       ① 全部 key 都在某工具的 properties 里；
//       ② 该工具的 required 全部都给了；
//       ③ 唯一命中 ⇒ 重建调用（工具名 = 命中者）。
//    命中多个 ⇒ ambiguous（不猜）；一个都不命中 ⇒ 判不出（保守，见下）。
//
// ⛔ 只在「认不出任何调用」的兜底路径上跑（见 index.ts 的 traceTagOf 分支），
//    <tool> 主路径一个字节都不改。
import { PyDict, pyDumps, type PyVal } from "./pyjson.ts";
import { coerce, type Call, type ToolSpecs } from "./tags.ts";

const OPEN_RE = /<(arg[a-z]*|parameter)\b([^>]*)>/gi;
const CLOSE_RE = /<\/(?:arg[a-z]*|parameter)\s*>/i;
const ATTR_RE = /([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g;

export interface BareRecover {
  /** 重建出来的调用（空 = 没重建出来） */
  calls: Call[];
  /** 裸参数块在原文里的区间（重建成功或 ambiguous 时用于剥掉） */
  spans: [number, number][];
  /** 收集到的参数名（按出现顺序，去重） */
  keys: string[];
  /** "" = 重建成功；否则是原因（no_args / ambiguous / no_schema_hit / arg_unclosed） */
  reason: string;
  /** 是否有至少一个工具的 properties 覆盖了全部 key（判定「确实是调用意图」） */
  matched: boolean;
}

function attrName(attrs: string): string {
  ATTR_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = ATTR_RE.exec(attrs)) !== null) {
    if (m[1] === "name" || m[1] === "key") {
      return m[2] !== undefined ? m[2] : (m[3] !== undefined ? m[3] : (m[4] || ""));
    }
  }
  return "";
}

/** 标签单独占一行时，去掉紧邻开/闭标签的那一个换行 */
function trimTagValue(raw: string): string {
  let s = raw;
  if (s.startsWith("\r\n")) s = s.slice(2);
  else if (s.startsWith("\n")) s = s.slice(1);
  if (s.endsWith("\r\n")) s = s.slice(0, -2);
  else if (s.endsWith("\n")) s = s.slice(0, -1);
  return s;
}

/** 留痕：孤儿闭合被当成哪个工具的哪个参数（纪律③：静默降级不许静默） */
function noteOrphan(d: Record<string, any>, tool: string, key: string): void {
  const v = tool + "." + key;
  const cur = d["bare_orphan_arg"];
  if (Array.isArray(cur)) { if (!cur.includes(v)) cur.push(v); }
  else d["bare_orphan_arg"] = [v];
}

interface RawArg {
  key: string;
  raw: string;
  span: [number, number];
}

/** 孤儿闭合：有 </arg> 却没有对应开标签（生产实证 12-08：首参开标签整行丢掉） */
interface Orphan {
  start: number;
  end: number;
}

/** 扫出全部裸参数块（一个参数没闭合 ⇒ 整体放弃，半截命令不许执行） */
function scanArgs(text: string): { args: RawArg[]; unclosed: boolean; orphans: Orphan[] } {
  const args: RawArg[] = [];
  const consumed = new Set<number>();
  OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = OPEN_RE.exec(text)) !== null) {
    const key = attrName(m[2] || "");
    const openEnd = m.index + m[0].length;
    const after = text.slice(openEnd);
    const cm = CLOSE_RE.exec(after);
    if (!cm) return { args: [], unclosed: true, orphans: [] };
    if (!key) return { args: [], unclosed: true, orphans: [] };
    const raw = trimTagValue(after.slice(0, cm.index));
    const closeStart = openEnd + cm.index;
    const closeEnd = closeStart + cm[0].length;
    args.push({ key: key, raw: raw, span: [m.index, closeEnd] });
    consumed.add(closeStart);
  }
  // ② 所有 </arg…> 里没被上面配对消耗掉的 = 孤儿闭合
  const orphans: Orphan[] = [];
  const ALL_CLOSE = /<\/(?:arg[a-z]*|parameter)\s*>/gi;
  let c2: RegExpExecArray | null;
  while ((c2 = ALL_CLOSE.exec(text)) !== null) {
    if (!consumed.has(c2.index)) orphans.push({ start: c2.index, end: c2.index + c2[0].length });
  }
  return { args: args, unclosed: false, orphans: orphans };
}

/**
 * 孤儿闭合前面的**裸文本**当参数值：从最近的空行之后切（正文一段、命令一段）。
 * ⚠️ 只给「唯一未填的必填字符串参数」用，且必须能唯一匹配到工具，否则不用。
 */
function orphanValueOf(text: string, o: Orphan): { key: string | null; span: [number, number] | null } {
  const head = text.slice(0, o.start);
  const cut = head.lastIndexOf("\n\n");
  const from = cut >= 0 ? cut + 2 : 0;
  const val = head.slice(from).trim();
  if (!val) return { key: null, span: null };
  // 顺带把紧跟其后的裸 </tool> 也算残片（开标签早就丢了）
  let end = o.end;
  const tail = /^[ \t\r\n]*<\/tool\s*>/i.exec(text.slice(o.end));
  if (tail) end = o.end + tail[0].length;
  return { key: val, span: [from, end] };
}

/**
 * 尾部「裸 </tool>」区间（开标签早就丢了）。只在 matched 时由调用方采用 ⇒
 * 正文里正常提到 </tool> 的不会被剥（那边 matched=false）。
 */
function tailToolSpan(text: string): [number, number] | null {
  const m = /<\/tool\s*>[ \t\r\n]*$/.exec(text);
  if (!m) return null;
  const start = m.index;
  // 开标签存在（<tool …> 在它前面）⇒ 不是裸的，不动
  if (/<tool\b[^>]*>/i.test(text.slice(0, start))) return null;
  return [start, start + m[0].length];
}

/**
 * 裸参数块 ⇒ 重建调用。
 * @param allowed 客户端这轮允许的工具名
 * @param specs   工具名 → 参数规格（来自 incoming.tools）
 */
export function recoverBareCalls(
  text: string,
  allowed: string[],
  specs: ToolSpecs,
  d: Record<string, any>,
): BareRecover {
  const out: BareRecover = { calls: [], spans: [], keys: [], reason: "", matched: false };
  if (!text) {
    out.reason = "no_args";
    return out;
  }
  const scan = scanArgs(text);
  if (scan.unclosed) {
    out.reason = "arg_unclosed";
    return out;
  }
  if (!scan.args.length) {
    out.reason = "no_args";
    return out;
  }
  const keys: string[] = [];
  for (const a of scan.args) if (!keys.includes(a.key)) keys.push(a.key);
  out.keys = keys;

  // ⭐ 孤儿闭合 ⇒ 首参开标签丢了。先把它当候选值（正文切掉、只留空行后一段）。
  let orphan: { key: string | null; span: [number, number] | null } = { key: null, span: null };
  if (scan.orphans.length) orphan = orphanValueOf(text, scan.orphans[scan.orphans.length - 1]);

  // ⭐ 签名匹配：全部 key ∈ properties，且 required 全给
  const hits: string[] = [];
  const loose: string[] = [];
  for (const name of allowed || []) {
    const spec = specs.get(name);
    if (!spec || spec.props.size === 0) continue; // 没 schema 的工具不参与反推（不许瞎猜）
    const allKnown = keys.every((k) => spec.props.has(k));
    if (!allKnown) continue;
    loose.push(name);
    const requiredOk = spec.required.every((r) => keys.includes(r));
    if (requiredOk) hits.push(name);
  }
  out.matched = loose.length > 0;

  // ⭐⭐ 孤儿闭合补缺：命名参数已对上某个工具、但它**恰好只差一个必填字符串参数**，
  //    且孤儿值存在 ⇒ 把那段裸文本当该参数（生产实证 12-08 08:29：shell 的 command 开标签被吞）。
  //    约束：只补 1 个、只补 string/any 类型、必须唯一命中 —— 不满足就不猜。
  let orphanKey = "";
  if (hits.length === 0 && loose.length === 1 && orphan.key !== null) {
    const nm = loose[0];
    const sp0 = specs.get(nm)!;
    const unfilled = sp0.required.filter((r) => !keys.includes(r));
    const ty = unfilled.length === 1 ? (sp0.props.get(unfilled[0]) || "any") : "";
    if (unfilled.length === 1 && (ty === "string" || ty === "any")) {
      hits.push(nm);
      orphanKey = unfilled[0];
    }
  }

  if (hits.length === 1) {
    const name = hits[0];
    const spec = specs.get(name)!;
    const args = new PyDict();
    for (const a of scan.args) {
      args.set(a.key, coerce(a.raw, spec.props.get(a.key) || "any", d, name + "." + a.key) as PyVal);
    }
    if (orphanKey && orphan.key !== null) {
      args.set(orphanKey, coerce(orphan.key, spec.props.get(orphanKey) || "any", d, name + "." + orphanKey) as PyVal);
      noteOrphan(d, name, orphanKey);
    }
    out.calls = [[name, pyDumps(args)]];
    out.spans = scan.args.map((a) => a.span);
    if (orphanKey && orphan.span) out.spans.push(orphan.span);
    const tailTool = tailToolSpan(text);
    if (tailTool) out.spans.push(tailTool);
    return out;
  }
  if (hits.length > 1 || loose.length > 1) {
    out.reason = "ambiguous";
    if (orphan.span) out.spans.push(orphan.span);
    const tt1 = tailToolSpan(text);
    if (tt1) out.spans.push(tt1);
    // ambiguous 也确认是调用意图 ⇒ 区间照给（剥掉残片，别把标签喂回历史）
    out.spans = scan.args.map((a) => a.span);
    return out;
  }
  if (loose.length === 1) {
    // 参数名对得上某个工具，但它的必填参数没给全 ⇒ 半截命令不许执行
    out.reason = "missing_required";
    if (orphan.span) out.spans.push(orphan.span);
    const tt2 = tailToolSpan(text);
    if (tt2) out.spans.push(tt2);
    out.spans = scan.args.map((a) => a.span);
    return out;
  }
  out.reason = "no_schema_hit";
  return out;
}
