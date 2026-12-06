// ── 阶段 5c：显式选路（model 字段 → 课程 + 上游模型；课程 → 上游 target）──────────
//
// ⚠️ **范围（2026-12-06 用户拍板）**：只搬**显式选路**，**不做自动选择**
//    （auto_tier_mode / is_auto / resolve_auto / _lane_candidates /
//     _default_agent_course / agent 泳道接管 全部**不搬**）。
//    ⇒ 客户端发 auto 时 TS 侧与 Python 侧**行为分叉**（已知能力缺口，
//       在对拍判据里登记为 allowlist，见 docs/TS侧待修清单）。
//
//    ⭐ auto 的**自适应层**已经搬了但**没有消费方**：src/catalog/speed.ts
//       （阶段 5a，138 条对拍 + 123 条变异全红）—— 说明见该文件顶部。
//
//    ⚠️ **上生产前必须补（阶段 6 装配 Handler 时）**：现在客户端发 auto /
//       polymas/auto 会走到「把 auto 当课程名」⇒ resolve 失败 ⇒ **502**。
//       既然确定不做 auto，就要在网关层**显式 400 拒绝**并说明原因，
//       别让客户端拿到一个含义不明的 502。
//
// ⚠️ 逐字照搬 Python（polymas_openai.py 的 Gateway）：
//    · split_model / _match_model_code / alias_table / MODEL_ALIASES
//    · resolve 的**匹配**（courseId/全名精确 → 子串 → 字符覆盖率 >= 0.6）与**三条分支**的 target 构造
//    · catalog 的装配、upstream_model_codes 的并集与每课映射、upstream_models
//    ⛔ **不搬**：缓存 / 锁 / 线程 / stale-while-revalidate / TTL —— 那些是运行时行为，
//       离线对拍不了，留给阶段 6 影子对拍。

import { PyDict, PyNum, pyLower, pySorted, type PyVal } from "../protocol/pyjson.ts";
import {
  buildCombinedAliases, truthy, strOf, strOr, pyIter, CatalogPyError,
} from "../catalog/catalog.ts";

type SV = PyVal | undefined;

// ── 静态基线表（Python: COURSE_ALIAS_PREFIX 等；数组顺序 = dict 插入序）──────

export const COURSE_ALIAS_PREFIX: Array<[string, string]> = [
  ["网络空间安全导论", "netsec"],
  ["思想道德与法治", "ideology"],
  ["国家安全教育", "security"],
  ["职业生涯规划", "career"],
  ["程序设计基础", "cs"],
  ["高等数学I", "math"],
];

/** ⭐ 可切模型的课（= 4 门课代表）⇒ 图谱课不进这张表 */
export const SWITCHABLE_COURSE_ALIASES: Array<[string, string]> = [
  ["网络空间安全导论", "netsec"],
  ["思想道德与法治", "ideology"],
  ["国家安全教育", "security"],
  ["职业生涯规划", "career"],
];

export const COMBO_MODEL_ALIASES: Array<[string, string]> = [
  ["glm", "glm-5.3"],
  ["qwen", "qwen3.8-max"],
  ["qwen37", "qwen3.7-max"],
  ["doubao", "Doubao-Seed-2.1-pro"],
];

export const KG_COURSE_ALIASES: Array<[string, string]> = [
  ["程序设计基础", "cs"],
  ["高等数学I", "math"],
];

export const KG_COMBO_MODEL_ALIASES: Array<[string, string]> = [
  ["kimi", "kg-kimi"],
  ["doubao", "kg-doubao"],
  ["tongyi", "kg-tongyi"],
  ["wenxin", "kg-wenxin"],
  ["deepseek", "kg-deepseek"],
];

/** 网关模型码 → 上游 model 值（2026-12-03 逐个实测过的白名单） */
export const KG_ASSISTANT_MODELS: Array<[string, string]> = [
  ["kg-kimi", "KIMI"],
  ["kg-doubao", "豆包"],
  ["kg-tongyi", "通义千问"],
  ["kg-wenxin", "文心一言"],
  ["kg-deepseek", "DeepSeek"],
  ["kg-damingbai", "damingbai"],
  ["kg-bot", "bot"],
];

// ── Python 语义小助手 ────────────────────────────────────────────────

function pyTypeName(v: PyVal): string {
  if (v === null) return "NoneType";
  if (typeof v === "string") return "str";
  if (typeof v === "boolean") return "bool";
  if (v instanceof PyNum) return v.isFloat ? "float" : "int";
  if (Array.isArray(v)) return "list";
  if (v instanceof PyDict) return "dict";
  return "object";
}

/** Python v.get(k) —— v 不是 dict 就抛 AttributeError（照搬，不兜底） */
function dictOf(v: PyVal): PyDict {
  if (v instanceof PyDict) return v;
  throw new CatalogPyError(
    "AttributeError",
    "'" + pyTypeName(v) + "' object has no attribute 'get'",
  );
}

/** Python d[k] —— 缺键抛 KeyError */
function pyIndexKey(d: PyDict, k: string): PyVal {
  if (!d.has(k)) throw new CatalogPyError("KeyError", k);
  return d.get(k);
}

/** Python str(d.get(k, "")) —— **缺键给空串**，键在但值是 None ⇒ "None" */
function getStrDefault(d: PyDict, k: string): string {
  return d.has(k) ? strOf(d.get(k)) : "";
}

function toNum(v: PyVal): number | null {
  if (v instanceof PyNum) return Number(v.raw);
  if (typeof v === "number") return v;
  if (v === true) return 1;
  if (v === false) return 0;
  return null;
}

/**
 * Python a == b。
 * ⚠️ 数字 / 布尔跨类型相等（1 == 1.0 == True），NaN != NaN；
 *    ⚠️ list / dict 的**结构**相等没有实现（本模块的比较点不涉及它们）。
 */
function pyEq(a: PyVal, b: PyVal): boolean {
  const na = toNum(a);
  const nb = toNum(b);
  if (na !== null && nb !== null) return na === nb;
  return a === b;
}

// ── 别名表 ──────────────────────────────────────────────────────────

/** Python: _build_model_aliases() ⇒ MODEL_ALIASES（插入序有意义） */
export function buildStaticAliases(): PyDict {
  const a = new PyDict();
  for (const [course, prefix] of COURSE_ALIAS_PREFIX) a.set(prefix, course);
  for (const [course, prefix] of SWITCHABLE_COURSE_ALIASES) {
    for (const [suffix, model] of COMBO_MODEL_ALIASES) {
      a.set(prefix + "-" + suffix, course + "/" + model);
    }
  }
  for (const [course, prefix] of KG_COURSE_ALIASES) {
    for (const [suffix, model] of KG_COMBO_MODEL_ALIASES) {
      a.set(prefix + "-" + suffix, course + "/" + model);
    }
  }
  return a;
}

/** Python: kg_assistant_models() */
export function kgAssistantModels(): PyVal[] {
  const out: PyVal[] = [];
  for (const [code, val] of KG_ASSISTANT_MODELS) {
    const d = new PyDict();
    d.set("modelCode", code);
    d.set("modelName", val + "（图谱课·AI 学伴路）");
    d.set("reasoningEffort", "");
    d.set("kind", "kg");
    out.push(d);
  }
  return out;
}

/**
 * Python: Gateway.alias_table()
 * ⚠️ 静态基线优先（setdefault）⇒ 旧配置里的别名永远不会失效；探测表只补新的。
 * ⚠️ 探测表不是 dict ⇒ Python 的 .items() 抛 AttributeError，被外层 except 吞掉
 *    ⇒ 只剩静态基线（这里照搬）。
 */
export function aliasTable(base: PyDict, catAliases: SV): PyDict {
  const tbl = new PyDict();
  for (const k of base.keys) tbl.set(k, base.get(k));
  if (!(catAliases instanceof PyDict)) return tbl;
  for (const k of catAliases.keys) {
    if (!tbl.has(k)) tbl.set(k, catAliases.get(k));
  }
  return tbl;
}

// ── 模型码匹配 / model 字段拆分 ─────────────────────────────────────

/**
 * Python: Gateway._match_model_code
 * ⚠️ codes 传 null = 「拿不到模型码集合」⇒ Python 侧 model_codes_cached 抛异常 ⇒ 返回 ""。
 * ⚠️ Python 遍历的是 **set**（哈希序）⇒ 若集合里有两个只差大小写的码，返回哪个**不可复现**；
 *    判据里不许造这种输入（已知缺口，见 docs）。
 */
export function matchModelCode(s: SV, codes: Set<string> | null): string {
  if (!truthy(s)) return "";
  if (codes === null) return "";
  if (typeof s !== "string") {
    // ⚠️ Python 先做 `s in codes`（codes 是 **set**）⇒ list / dict 在这一步就抛
    //    **TypeError: unhashable type**（不是 AttributeError）；其余不可哈希以外的类型
    //    （int / float / bool / PyNum）过得了 `in`（为假）⇒ 接着 s.lower() ⇒ AttributeError。
    if (Array.isArray(s) || s instanceof PyDict) {
      throw new CatalogPyError("TypeError", "unhashable type: '" + pyTypeName(s as PyVal) + "'");
    }
    throw new CatalogPyError(
      "AttributeError",
      "'" + pyTypeName(s as PyVal) + "' object has no attribute 'lower'",
    );
  }
  if (codes.has(s)) return s;
  const low = pyLower(s);
  for (const c of codes) {
    if (pyLower(c) === low) return c;
  }
  return "";
}

/**
 * Python: Gateway.split_model ⇒ [课程, 上游模型]
 *
 * 支持的写法：
 *   polymas / polymas/国家安全教育 / polymas/国家安全教育/glm-5.3
 *   国家安全教育 / 国家安全教育/glm-5.3
 *   glm-5.3（裸模型码 ⇒ 课程留空，用默认课程）
 *   netsec-glm（扁平别名 ⇒ 展开成「课程/模型」）
 */
export function splitModel(modelStr: SV, tbl: PyDict, codes: Set<string> | null): [string, string] {
  let parts = strOr(modelStr).split("/").filter((p) => p !== "");
  if (parts.length > 0) {
    const h = pyLower(parts[0]);
    if (h === "polymas" || h === "polymas-openai") parts = parts.slice(1);
  }
  if (parts.length === 1) {
    const key = pyLower(parts[0]);
    if (tbl.has(key)) {
      const target = tbl.get(key);
      if (typeof target !== "string") {
        throw new CatalogPyError(
          "AttributeError",
          "'" + pyTypeName(target) + "' object has no attribute 'split'",
        );
      }
      parts = target.split("/").filter((p) => p !== "");
    }
  }
  let upModel = "";
  if (parts.length >= 2) {
    const hit = matchModelCode(parts[parts.length - 1], codes);
    if (hit !== "") {
      upModel = hit;
      parts = parts.slice(0, parts.length - 1);
    }
  } else if (parts.length === 1) {
    const hit = matchModelCode(parts[0], codes);
    if (hit !== "") {
      upModel = hit;
      parts = [];
    }
  }
  return [parts.join("/"), upModel];
}

// ── 课程匹配 ────────────────────────────────────────────────────────

export interface MatchResult {
  hit: PyVal;
  cid: string;
}

/**
 * Python: Gateway.resolve 的**匹配**部分（不含 target 构造）。
 * ⚠️ 顺序与 Python 逐字一致：空课程取第一门 hikeAiCourse → courseId/全名精确 →
 *    子串（双向）→ 字符覆盖率最高且 >= 0.6（严格大于才替换 ⇒ 第一个最高分胜出）。
 */
export function resolveMatch(course: SV, cs: SV): MatchResult {
  const list = pyIter(cs);
  if (list.length === 0) {
    throw new CatalogPyError("RuntimeError", "拿不到课程列表（凭证可能已过期）。");
  }
  let hit: PyVal = null;
  if (!truthy(course)) {
    for (const c of list) {
      const d = dictOf(c);
      if (pyEq(d.get("courseType"), "hikeAiCourse")) {
        hit = c;
        break;
      }
    }
  }
  if (hit === null) {
    const courseStr = strOf(course);
    for (const c of list) {
      const d = dictOf(c);
      if (strOf(d.get("courseId")) === courseStr || pyEq(d.get("courseName"), course as PyVal)) {
        hit = c;
        break;
      }
    }
  }
  if (hit === null && truthy(course)) {
    if (typeof course !== "string") {
      throw new CatalogPyError(
        "TypeError",
        "'in <string>' requires string as left operand, not " + pyTypeName(course as PyVal),
      );
    }
    for (const c of list) {
      const d = dictOf(c);
      const name = getStrDefault(d, "courseName");
      if (name.includes(course) || course.includes(name)) {
        hit = c;
        break;
      }
    }
  }
  if (hit === null && truthy(course)) {
    const chars = new Set(Array.from(course as string));
    let best: PyVal = null;
    let bestScore = 0;
    for (const c of list) {
      const d = dictOf(c);
      const name = getStrDefault(d, "courseName");
      if (name === "") continue;
      let common = 0;
      for (const ch of chars) if (name.includes(ch)) common++;
      const score = common / Math.max(1, chars.size);
      if (score > bestScore) {
        best = c;
        bestScore = score;
      }
    }
    if (bestScore >= 0.6) hit = best;
  }
  const cid = hit === null
    ? strOf(course)
    : strOf(pyIndexKey(dictOf(hit), "courseId"));
  return { hit, cid };
}

// ── target 构造 ─────────────────────────────────────────────────────

export interface SelectIo {
  /** Python: Upstream.agent_of_course(course_id) */
  agentOfCourse(cid: string): PyVal;
  /** Python: MapCourse.map_info(course_id) */
  mapInfo(cid: string): PyVal;
  /** Python: Upstream.models(app_code) */
  models(appCode: PyVal): PyVal;
}

/**
 * Python: Gateway.resolve ⇒ target dict
 * ⚠️ _agents 缓存照搬：同一个 courseId 第二次进来**不再打上游**（判据用调用次数钉住）。
 */
export function resolveTarget(
  course: SV, cs: SV, agents: Map<string, PyDict>, io: SelectIo,
): PyDict {
  const { hit, cid } = resolveMatch(course, cs);
  const cached = agents.get(cid);
  if (cached !== undefined) return cached;
  const hd = hit === null ? null : dictOf(hit);

  if (hd !== null && pyEq(hd.get("courseType"), "mapCourse")) {
    const m = dictOf(io.mapInfo(cid));
    const info = new PyDict();
    info.set("kind", "mapCourse");
    info.set("courseId", cid);
    info.set("courseName", hd.get("courseName"));
    info.set("classId", hd.get("classId"));
    info.set("mapUid", m.get("mapUid"));
    info.set("scMapUid", m.get("scMapUid"));
    info.set("mapName", m.get("mapName"));
    info.set("mapCredit", m.get("mapCredit"));
    info.set("mapClassHour", m.get("mapClassHour"));
    info.set("mapDesc", m.get("mapDesc"));
    agents.set(cid, info);
    return info;
  }

  if (hd !== null && pyEq(hd.get("courseType"), "spocCourse")) {
    const info = new PyDict();
    info.set("kind", "spocCourse");
    info.set("courseId", cid);
    info.set("courseName", hd.get("courseName"));
    info.set("linkUrl", hd.get("linkUrl"));
    info.set(
      "note",
      "翻转课的 AI 在上游平台主站（wenda.upstream.example.com）那侧，"
      + "polymas 云端没有它的 AI 学伴；本账号实测该课也没有"
      + "配置 AI 助教（findRepresentative 返回空）⇒ 暂不可用",
    );
    agents.set(cid, info);
    return info;
  }

  const agent = io.agentOfCourse(cid);
  if (!truthy(agent)) {
    throw new CatalogPyError("KeyError", "这门课没有 AI 学伴：" + strOf(course));
  }
  // ⚠️ Python 是 `agent["kind"] = ...`（**下标赋值**）⇒ 非 dict 抛 **TypeError**
  //    （'str' object does not support item assignment），不是 AttributeError。
  if (!(agent instanceof PyDict)) {
    throw new CatalogPyError(
      "TypeError",
      "'" + pyTypeName(agent) + "' object does not support item assignment",
    );
  }
  const ad = agent;
  ad.set("kind", "hikeAiCourse");
  ad.set("courseId", cid);
  ad.set("courseName", hd === null ? null : hd.get("courseName"));
  agents.set(cid, ad);
  return ad;
}

// ── 探测装配 ────────────────────────────────────────────────────────

/**
 * Python: Gateway.catalog 的装配部分（不含锁 / TTL）。
 * ⚠️ 三处 try/except 照搬：codes 拿不到 ⇒ []；build_combined_aliases 抛 ⇒ {}；
 *    courses 本身**原样**进结果（判据里 courses() 是注入的，不会抛）。
 */
export function catalogAssemble(
  courses: SV, codes: Iterable<string> | null, now: number,
): PyDict {
  const rawCourses: PyVal = courses === undefined ? null : courses;
  let sorted: string[];
  try {
    sorted = codes === null ? [] : pySorted(Array.from(codes));
  } catch (err) {
    sorted = [];
  }
  let aliases: PyVal = new PyDict();
  try {
    aliases = buildCombinedAliases(rawCourses as unknown as SV, sorted as unknown as SV);
  } catch (err) {
    aliases = new PyDict();
  }
  const cat = new PyDict();
  cat.set("aliases", aliases);
  cat.set("codes", sorted as unknown as PyVal);
  cat.set("courses", rawCourses);
  cat.set("at", new PyNum(String(now)));
  return cat;
}

/** Python: Gateway.upstream_model_codes ⇒ {并集, 每课映射} */
export function upstreamModelCodes(
  courses: SV, io: SelectIo,
): { out: Set<string>; per: Map<string, string[]> } {
  const out = new Set<string>();
  const per = new Map<string, string[]>();
  for (const c of pyIter(courses)) {
    const d = dictOf(c);
    if (pyEq(d.get("courseType"), "mapCourse")) continue;
    const name = strOr(d.get("courseName"));
    const agent = io.agentOfCourse(strOf(d.get("courseId")));
    if (!truthy(agent)) continue;
    const appCode = pyIndexKey(dictOf(agent), "appCode");
    for (const m of pyIter(io.models(appCode))) {
      const md = dictOf(m);
      const code = md.get("modelCode");
      if (!truthy(code)) continue;
      const s = strOf(code);
      out.add(s);
      if (name !== "") {
        const arr = per.get(name);
        if (arr === undefined) per.set(name, [s]);
        else arr.push(s);
      }
    }
  }
  for (const [code] of KG_ASSISTANT_MODELS) out.add(code);
  return { out, per };
}

/** Python: Gateway.upstream_models */
export function upstreamModels(
  course: SV, cs: SV, agents: Map<string, PyDict>, io: SelectIo,
): PyVal[] {
  if (truthy(course)) {
    const target = resolveTarget(course, cs, agents, io);
    if (pyEq(target.get("kind"), "mapCourse")) return kgAssistantModels();
    return pyIter(io.models(pyIndexKey(target, "appCode")));
  }
  const out: PyVal[] = [];
  const seen = new Set<PyVal>();
  for (const c of pyIter(cs)) {
    const d = dictOf(c);
    if (pyEq(d.get("courseType"), "mapCourse")) continue;
    const agent = io.agentOfCourse(strOf(d.get("courseId")));
    if (!truthy(agent)) continue;
    const appCode = pyIndexKey(dictOf(agent), "appCode");
    for (const m of pyIter(io.models(appCode))) {
      const md = dictOf(m);
      const code = md.get("modelCode");
      if (truthy(code) && !seen.has(code)) {
        seen.add(code);
        out.push(m);
      }
    }
  }
  for (const m of kgAssistantModels()) {
    const code = (m as PyDict).get("modelCode");
    if (!seen.has(code)) {
      seen.add(code);
      out.push(m);
    }
  }
  return out;
}
