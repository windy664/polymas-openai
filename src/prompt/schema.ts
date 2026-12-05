// schema.ts —— 工具 schema 压缩（_tool_fn / declared_tool_names / _enum_suffix /
//   _prop_type / _param_desc / _prop_type_deep / compact_params）
//
// ⚠️ 语义坑：
//   ① JSON 键序必须保住（Python dict 插入序）⇒ 一切输入走 pyLoads 的 PyDict，
//      **不能用 JSON.parse**（它把「整数样式键」提前）
//   ② len()/切片数码点（enum 取值、参数截断）
//   ③ dict 覆盖已有键时**位置不变**（PyDict.set 已实现）
//   ④ json.dumps(separators=(",", ":")) 与默认分隔符不同 ⇒ 两个 dump 函数
//   ⑤ str(v) 对非字符串取值（数字/列表/字典）要按 Python repr
import { PyDict, PyNum, type PyVal, pyDumps, pyQuote } from "../protocol/pyjson.ts";
import { MAX_ENUM_VALUES, MAX_ENUM_VALUE_CHARS } from "./switches.ts";
import { pyLen, pySlice, pyRstrip, pySplitWs, pyStr, pyTruthy } from "./pystr.ts";

/** _tool_fn：容忍 OpenAI 形状与扁平形状 */
export function toolFn(t: PyVal): PyDict {
  if (!(t instanceof PyDict)) return new PyDict();
  const f = t.get("function");
  return f instanceof PyDict ? f : t;
}

/** declared_tool_names：客户端声明过的工具名（白名单） */
export function declaredToolNames(tools: PyVal): string[] {
  const out: string[] = [];
  if (!Array.isArray(tools)) return out;
  const lim = tools.slice(0, 64);
  for (const t of lim) {
    const f = toolFn(t);
    const n = f.get("name");
    if (typeof n === "string" && n && !out.includes(n)) out.push(n);
  }
  return out;
}

const ENUM_UNSAFE = ["|", "<", ">", ",", '"', "'", "\n", "\r", "\t"];

/** _enum_suffix ⇒ <a|b|c>（脏值回退成空串：宁可少给，不给会被误抄的错取值） */
export function enumSuffix(prop: PyVal): string {
  if (!(prop instanceof PyDict)) return "";
  const vals = prop.get("enum");
  if (!Array.isArray(vals) || vals.length === 0) return "";
  let out: string[] = [];
  for (const v of vals) {
    let s: string;
    if (v === true) s = "true";
    else if (v === false) s = "false";
    else if (v === null) s = "null";
    else s = pyStr(v);
    if (!s || pyLen(s) > MAX_ENUM_VALUE_CHARS) return "";
    if (ENUM_UNSAFE.some((c) => s.includes(c))) return "";
    out.push(s);
  }
  const extra = out.length - MAX_ENUM_VALUES;
  if (extra > 0) out = out.slice(0, MAX_ENUM_VALUES).concat(["…+" + String(extra)]);
  return "<" + out.join("|") + ">";
}

/** _prop_type：类型名 + enum 合法取值 */
export function propType(prop: PyVal): string {
  if (!(prop instanceof PyDict)) return "any";
  const t = prop.get("type");
  const es = enumSuffix(prop);
  if (typeof t === "string" && t) {
    if (t === "array") {
      const items = prop.get("items");
      const it = items instanceof PyDict ? propType(items) : "";
      const base = it && it !== "any" ? "array<" + it + ">" : "array";
      return base + es;
    }
    return t + es;
  }
  if (prop.has("enum")) return "enum" + es;
  if (prop.has("properties")) return "object";
  if (prop.has("items")) return "array";
  return "any";
}

/** _param_desc：必填参数的语义摘要（≤ limit 字） */
export function paramDesc(v: PyVal, limit: number = 40): string {
  if (!(v instanceof PyDict)) return "";
  const d = v.get("description");
  if (typeof d !== "string") return "";
  let s = pySplitWs(d).join(" ");
  if (!s) return "";
  if (pyLen(s) > limit) s = pyRstrip(pySlice(s, 0, limit)) + "…";
  return s;
}

/** _prop_type_deep：带子字段名 + 必填的类型（治「嵌套结构被压成 array<object>」） */
export function propTypeDeep(v: PyVal, depth: number = 0): string {
  if (!(v instanceof PyDict)) return "object";
  const t = v.get("type");
  if (t === "array") {
    const it = v.get("items");
    if (it instanceof PyDict) {
      const sub = it.get("properties");
      if (sub instanceof PyDict && sub.keys.length > 0 && depth < 2) {
        let inner = "";
        const parts: string[] = [];
        for (const k of sub.keys) parts.push(k + ":" + propTypeDeep(sub.map.get(k) as PyVal, depth + 1));
        inner = parts.join(",");
        // ⚠️ 必填列表在**元素对象**的 schema 上（= items），不在数组 schema 自己身上
        const req = it.get("required");
        if (Array.isArray(req) && req.length > 0) {
          const names = req.filter((r) => typeof r === "string").map((r) => pyStr(r));
          if (names.length) inner += "|" + names.join(",");
        }
        return "array<{" + inner + "}>";
      }
    }
    return propType(v);
  }
  return propType(v);
}

/** json.dumps(v, ensure_ascii=False, separators=(",", ":")) */
function pyDumpsCompact(v: PyVal): string {
  if (v === null) return "null";
  if (v === true) return "true";
  if (v === false) return "false";
  if (typeof v === "string") return pyQuote(v);
  if (v instanceof PyNum) return pyDumps(v);
  if (v instanceof PyDict) {
    const parts: string[] = [];
    for (const k of v.keys) parts.push(pyQuote(k) + ":" + pyDumpsCompact(v.map.get(k) as PyVal));
    return "{" + parts.join(",") + "}";
  }
  if (Array.isArray(v)) return "[" + v.map((x) => pyDumpsCompact(x)).join(",") + "]";
  throw new Error("pyDumpsCompact: 未知类型");
}

/** compact_params：把 JSON Schema 压成一行摘要 */
export function compactParams(params: PyVal, withSemantics: boolean = true): string {
  if (!(params instanceof PyDict)) return "";
  const props = params.get("properties");
  if (!(props instanceof PyDict) || props.keys.length === 0) return "";
  const items = new PyDict();
  for (const k of props.keys) items.set(k, propTypeDeep(props.map.get(k) as PyVal));
  if (items.keys.length === 0) return "";
  const req = params.get("required");
  let reqS: string[] = [];
  if (Array.isArray(req)) {
    reqS = req.filter((r): r is string => typeof r === "string" && items.has(r));
  }
  const out = new PyDict();
  for (const k of items.keys) out.set(k, items.map.get(k) as PyVal);
  // ⭐⭐ 必填参数补语义锚点（只在压缩路径补）
  if (withSemantics) {
    for (const r of reqS) {
      const d = paramDesc(props.get(r));
      if (d) out.set(r, (items.map.get(r) as string) + " | " + d);
    }
  }
  if (reqS.length) {
    // ⚠️ 保留字撞名：万一真有个参数就叫 `required` ⇒ 改挂 `*required`
    const rk = items.has("required") ? "*required" : "required";
    out.set(rk, reqS);
  }
  try {
    return pyDumpsCompact(out);
  } catch (e) {
    return "";
  }
}

/** tool_instructions 里「没有 schema 形状可用」时的兜底：json.dumps(params) 或 "" */
export function dumpParamsFallback(params: PyVal): string {
  if (!pyTruthy(params)) return "";
  try {
    return pyDumps(params);
  } catch (e) {
    return "";
  }
}
