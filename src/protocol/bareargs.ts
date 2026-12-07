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

interface RawArg {
  key: string;
  raw: string;
  span: [number, number];
}

/** 扫出全部裸参数块（一个参数没闭合 ⇒ 整体放弃，半截命令不许执行） */
function scanArgs(text: string): { args: RawArg[]; unclosed: boolean } {
  const args: RawArg[] = [];
  OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = OPEN_RE.exec(text)) !== null) {
    const key = attrName(m[2] || "");
    const openEnd = m.index + m[0].length;
    const after = text.slice(openEnd);
    const cm = CLOSE_RE.exec(after);
    if (!cm) return { args: [], unclosed: true };
    if (!key) return { args: [], unclosed: true };
    const raw = trimTagValue(after.slice(0, cm.index));
    args.push({ key: key, raw: raw, span: [m.index, openEnd + cm.index + cm[0].length] });
  }
  return { args: args, unclosed: false };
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

  if (hits.length === 1) {
    const name = hits[0];
    const spec = specs.get(name)!;
    const args = new PyDict();
    for (const a of scan.args) {
      args.set(a.key, coerce(a.raw, spec.props.get(a.key) || "any", d, name + "." + a.key) as PyVal);
    }
    out.calls = [[name, pyDumps(args)]];
    out.spans = scan.args.map((a) => a.span);
    return out;
  }
  if (hits.length > 1 || loose.length > 1) {
    out.reason = "ambiguous";
    // ambiguous 也确认是调用意图 ⇒ 区间照给（剥掉残片，别把标签喂回历史）
    out.spans = scan.args.map((a) => a.span);
    return out;
  }
  if (loose.length === 1) {
    // 参数名对得上某个工具，但它的必填参数没给全 ⇒ 半截命令不许执行
    out.reason = "missing_required";
    out.spans = scan.args.map((a) => a.span);
    return out;
  }
  out.reason = "no_schema_hit";
  return out;
}
