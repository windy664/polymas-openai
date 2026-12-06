#!/usr/bin/env python3
"""tools/gen_select_cases.py —— 阶段 5c「显式选路」判据的用例生成器。

⚠️ 范围（2026-12-06 用户拍板）：只搬**显式选路**；**自动选择（auto / agent 泳道）不搬**
   ⇒ 判据里**没有** auto_tier_mode / is_auto / resolve_auto 的用例。

world 字段：
  courses      课程列表（courses() 的返回）
  agents       courseId -> agent_of_course 的返回（缺键 ⇒ None）
  mapinfo      courseId -> map_info 的返回（缺键 ⇒ {}）
  models       appCode  -> models 的返回（缺键 ⇒ []）
  codes        model_codes_cached 的返回（**null ⇒ 抛异常**）
  catalog_ret  catalog() 的返回（alias_table 用；缺省 {}）
  now          注入给 time.time() 的值（catalog 用）
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "select_cases.json")

CASES = []


def case(cid, ops, tags, world=None):
    w = dict(world or {})
    w.setdefault("now", NOW)
    CASES.append({"id": cid, "tags": tags, "world": w, "ops": ops})


# ── 世界 ────────────────────────────────────────────────────────────
COURSES = [
    {"courseId": "1001", "courseName": "网络空间安全导论", "courseType": "hikeAiCourse",
     "classId": "C1", "linkUrl": "L1"},
    {"courseId": "1002", "courseName": "思想道德与法治", "courseType": "hikeAiCourse",
     "classId": "C2", "linkUrl": "L2"},
    {"courseId": "1003", "courseName": "国家安全教育", "courseType": "hikeAiCourse",
     "classId": "C3", "linkUrl": "L3"},
    # ⚠️ 1004 故意不给 agent ⇒ 走「这门课没有 AI 学伴」KeyError
    {"courseId": "1004", "courseName": "职业生涯规划", "courseType": "hikeAiCourse",
     "classId": "C4", "linkUrl": "L4"},
    {"courseId": "2001", "courseName": "程序设计基础", "courseType": "mapCourse",
     "classId": "C5", "linkUrl": "L5"},
    {"courseId": "2002", "courseName": "高等数学I(理)", "courseType": "mapCourse",
     "classId": "C6", "linkUrl": "L6"},
    {"courseId": "3001", "courseName": "形势与政策", "courseType": "spocCourse",
     "classId": "C7", "linkUrl": "L7"},
    {"courseId": "3002", "courseName": "军事理论", "courseType": "spocCourse",
     "classId": "C8", "linkUrl": "L8"},
]

AGENTS = {
    "1001": {"appCode": "APP1", "appName": "网安课代表", "appType": 1,
             "isV5": True, "friendNid": "F1"},
    "1002": {"appCode": "APP2", "appName": "思政课代表"},
    "1003": {"appCode": "APP3", "appName": "国安课代表"},
}

M10 = [
    ("glm-5.3", "GLM-5.3"),
    ("glm-5.3-flash", "GLM-5.3-Flash"),
    ("qwen3.8-max", "Qwen3.8-Max"),
    ("qwen3.8-flash", "Qwen3.8-Flash"),
    ("qwen3.7-max", "Qwen3.7-Max"),
    ("deepseek-v4.1-flash", "DeepSeek-V4.1-Flash"),
    ("Doubao-Seed-2.1-pro", "豆包 Seed 2.1 Pro"),
    ("Doubao-Seed-2.1-turbo", "豆包 Seed 2.1 Turbo"),
    ("doubao-seed-evolving", "豆包 Seed Evolving"),
    ("Doubao-Seed-2.0-mini", "豆包 Seed 2.0 Mini"),
]

KG = [
    ("kg-kimi", "KIMI"),
    ("kg-doubao", "豆包"),
    ("kg-tongyi", "通义千问"),
    ("kg-wenxin", "文心一言"),
    ("kg-deepseek", "DeepSeek"),
    ("kg-damingbai", "damingbai"),
    ("kg-bot", "bot"),
]


def mkmodels(pairs):
    return [{"modelCode": c, "modelName": n, "reasoningEffort": ""} for c, n in pairs]


MODELS = {
    "APP1": mkmodels(M10),
    "APP2": mkmodels(M10[:3]),
    # ⚠️ 故意放「没有 modelCode」和「modelCode 是 None」两种脏数据
    "APP3": mkmodels(M10[:3]) + [{"modelName": "无码"}, {"modelCode": None, "modelName": "空码"}],
}

MAPINFO = {
    "2001": {"mapUid": "MU1", "scMapUid": "SC1", "mapName": "程序设计基础图谱",
             "mapCredit": 3.5, "mapClassHour": 48, "mapDesc": "D1"},
    "2002": {"mapUid": "MU2", "scMapUid": "SC2", "mapName": "高等数学图谱",
             "mapCredit": 4, "mapClassHour": 72, "mapDesc": "D2"},
}

CODES = [c for c, _ in M10] + [k for k, _ in KG]

NOW = 1700000000.5

BASE_WORLD = {
    "courses": COURSES,
    "agents": AGENTS,
    "mapinfo": MAPINFO,
    "models": MODELS,
    "codes": CODES,
    "catalog_ret": {},
    "now": NOW,
}

# ── A. 静态基线 / 图谱课模型表 ───────────────────────────────────────
case("static_aliases", [["static_aliases", None]], ["static_aliases"], BASE_WORLD)
case("kg_models", [["kg_models", None]], ["kg_models"], BASE_WORLD)

# ── B. alias_table（静态基线优先 + 探测表只补新）────────────────────
case("at_baseline", [["alias_table", None]], ["alias_table"], BASE_WORLD)
case("at_merge", [["alias_table", None]], ["alias_table", "at_merge"],
     dict(BASE_WORLD, catalog_ret={"aliases": {
         "netsec": "被覆盖的课程",          # 静态基线优先 ⇒ 不该被覆盖
         "cs-kimi": "被覆盖/kg-kimi",       # 同上
         "newalias": "新课程/glm-5.3",      # 新增
         "znew": "另一门新课",
     }}))
case("at_aliases_null", [["alias_table", None]], ["alias_table"],
     dict(BASE_WORLD, catalog_ret={"aliases": None}))
case("at_aliases_list", [["alias_table", None]], ["alias_table"],
     dict(BASE_WORLD, catalog_ret={"aliases": ["a", "b"]}))
case("at_catalog_nondict", [["alias_table", None]], ["alias_table"],
     dict(BASE_WORLD, catalog_ret="x"))
case("at_no_aliases_key", [["alias_table", None]], ["alias_table"],
     dict(BASE_WORLD, catalog_ret={"other": 1}))

# ── C. _match_model_code ────────────────────────────────────────────
MATCH_ARGS = [
    "glm-5.3", "GLM-5.3", "Glm-5.3", "qwen3.8-max", "Qwen3.8-Max",
    "kg-kimi", "KG-KIMI", "kg-damingbai", "doubao-seed-2.1-pro",
    "Doubao-Seed-2.1-Pro", "DOUBAO-SEED-2.1-PRO", "not-a-model", "", "glm",
    "glm-5.3 ", " kg-kimi", "安全", "x/y", "0", "None", "kg-bot",
]
case("match_all", [["match_model_code", s] for s in MATCH_ARGS],
     ["match_model_code"], BASE_WORLD)
case("match_nocodes", [["match_model_code", s] for s in MATCH_ARGS],
     ["match_model_code", "nocodes"], dict(BASE_WORLD, codes=None))
case("match_nonstr",
     [["match_model_code", v] for v in
      [None, 0, 5, 1.5, True, False, [], {}, ["glm-5.3"], {"a": 1}]],
     ["match_model_code", "nonstr"], BASE_WORLD)

# ── D. split_model ──────────────────────────────────────────────────
SPLIT_ARGS = [
    "polymas", "polymas/", "/", "//", "", "polymas-openai",
    "polymas/国家安全教育", "polymas/国家安全教育/glm-5.3",
    "国家安全教育", "国家安全教育/glm-5.3", "glm-5.3", "GLM-5.3",
    "netsec-glm", "NETSEC-GLM", "cs-kimi", "math-deepseek", "career-qwen37",
    "netsec", "cs", "math", "ideology-doubao",
    "polymas/auto", "auto", "polymas/auto/glm-5.3",
    "polymas/国家安全教育/GLM-5.3", "国家安全教育/kg-kimi",
    "课程/带/斜杠/glm-5.3", "polymas/polymas/glm-5.3",
    "polymas-openai/国家安全教育/qwen3.8-max",
    "不存在的别名", "netsec-glm/extra", "netsec-glm/glm-5.3",
    " ", "  glm-5.3  ", "glm-5.3/", "/glm-5.3",
]
case("split_all", [["split_model", s] for s in SPLIT_ARGS], ["split_model"], BASE_WORLD)
case("split_nocodes", [["split_model", s] for s in SPLIT_ARGS],
     ["split_model", "nocodes"], dict(BASE_WORLD, codes=None))
case("split_nonstr",
     [["split_model", v] for v in
      [None, 0, 5, 1.5, True, False, [], {}, ["glm-5.3"], {"a": 1}]],
     ["split_model", "nonstr"], BASE_WORLD)
case("split_alias_nonstr_target", [["split_model", "weird"]],
     ["split_model", "at_weird"],
     dict(BASE_WORLD, catalog_ret={"aliases": {"weird": 5}}))

# ── E. resolve ──────────────────────────────────────────────────────
RESOLVE_ARGS = [
    "", "网络空间安全导论", "国家安全教育", "国家安全", "网络安全", "网安",
    "1001", "1002", "2001", "2002", "3001", "3002",
    "高等数学I", "高等数学I(理)", "程序设计基础", "职业生涯规划",
    "思想道德与法治", "形势与政策", "军事理论",
    "不存在的课程", "xyz", "1", "1004",
    "网络空间安全导论2026年秋冬学期",
    "  国家安全教育  ", "国家安全教育 ", "国", "安全教育",
    # ⭐ 字符覆盖率阈值边界：0.6（刚好命中）与 0.667（0.6~0.9 之间）
    "网空安xy", "网安x", "网xyz安",
]
case("resolve_all", [["resolve", s] for s in RESOLVE_ARGS], ["resolve"], BASE_WORLD)
case("resolve_empty_courses", [["resolve", "x"], ["resolve", ""]],
     ["resolve", "empty"], dict(BASE_WORLD, courses=[]))
case("resolve_nondict_course", [["resolve", "x"]],
     ["resolve", "nondict"], dict(BASE_WORLD, courses=["abc"]))
case("resolve_no_courseid", [["resolve", "无id课"]],
     ["resolve", "noid"],
     dict(BASE_WORLD, courses=[{"courseName": "无id课", "courseType": "hikeAiCourse"}]))
case("resolve_coursename_none", [["resolve", "x"], ["resolve", ""]],
     ["resolve", "name_none"],
     dict(BASE_WORLD,
          courses=[{"courseId": "9", "courseName": None, "courseType": "hikeAiCourse"}],
          agents={"9": {"appCode": "APP9", "appName": "无名校课代表"}}))
case("resolve_coursename_missing", [["resolve", "x"], ["resolve", ""]],
     ["resolve", "name_missing"],
     dict(BASE_WORLD,
          courses=[{"courseId": "9", "courseType": "hikeAiCourse"}],
          agents={"9": {"appCode": "APP9"}}))
case("resolve_nonstr",
     [["resolve", v] for v in [5, 1.5, True, ["a"], {"a": 1}]],
     ["resolve", "nonstr"], BASE_WORLD)
case("resolve_mapinfo_missing", [["resolve", "程序设计基础"]],
     ["resolve", "mapinfo_missing"], dict(BASE_WORLD, mapinfo={}))
case("resolve_mapinfo_nondict", [["resolve", "程序设计基础"]],
     ["resolve", "mapinfo_nondict"], dict(BASE_WORLD, mapinfo={"2001": "notadict"}))
case("resolve_agent_nondict", [["resolve", "网络空间安全导论"]],
     ["resolve", "agent_nondict"], dict(BASE_WORLD, agents={"1001": "notadict"}))
case("resolve_agent_empty", [["resolve", "网络空间安全导论"]],
     ["resolve", "agent_empty"], dict(BASE_WORLD, agents={"1001": {}}))
case("resolve_cached",
     [["resolve_cached", "网络空间安全导论"], ["resolve_cached", "程序设计基础"],
      ["resolve_cached", "形势与政策"]],
     ["resolve", "cached"], BASE_WORLD)

# ── F. catalog 装配 ─────────────────────────────────────────────────
case("catalog_basic", [["catalog", None]], ["catalog"], BASE_WORLD)
case("catalog_nocodes", [["catalog", None]], ["catalog", "nocodes"],
     dict(BASE_WORLD, codes=None))
case("catalog_empty_courses", [["catalog", None]], ["catalog"],
     dict(BASE_WORLD, courses=[]))
case("catalog_nondict_courses", [["catalog", None]], ["catalog"],
     dict(BASE_WORLD, courses=5))

# ── G. upstream_model_codes / upstream_models ────────────────────────
case("umc_basic", [["upstream_model_codes", None]], ["upstream_model_codes"], BASE_WORLD)
case("umc_nondict_course", [["upstream_model_codes", None]],
     ["upstream_model_codes", "nondict"], dict(BASE_WORLD, courses=["abc"]))
case("umc_agent_no_appcode", [["upstream_model_codes", None]],
     ["upstream_model_codes", "no_appcode"],
     dict(BASE_WORLD, agents={"1001": {"appName": "x"}}))
case("umc_models_nondict", [["upstream_model_codes", None]],
     ["upstream_model_codes"], dict(BASE_WORLD, models={"APP1": ["notadict"]}))
case("umc_no_courses", [["upstream_model_codes", None]],
     ["upstream_model_codes"], dict(BASE_WORLD, courses=[]))
# ⚠️ courseName 是 None ⇒ Python str(c.get("courseName") or "") 给 ""（不进 per 映射）
case("umc_coursename_none", [["upstream_model_codes", None]],
     ["upstream_model_codes", "name_none"],
     dict(BASE_WORLD,
          courses=[{"courseId": "1001", "courseName": None, "courseType": "hikeAiCourse"}],
          agents={"1001": {"appCode": "APP1"}}))

UM_ARGS = ["", "网络空间安全导论", "程序设计基础", "形势与政策", "不存在的课", "1004"]
case("um_all", [["upstream_models", s] for s in UM_ARGS], ["upstream_models"], BASE_WORLD)
case("um_nocourses", [["upstream_models", ""]], ["upstream_models"],
     dict(BASE_WORLD, courses=[]))
case("um_models_nondict", [["upstream_models", ""]], ["upstream_models"],
     dict(BASE_WORLD, models={"APP1": ["notadict"]}))



# ── H. 消逃逸补的地形（2026-12-06 CI 变异报告：63 个里 6 个逃逸）──────────────
#    每一条都对应一个具体的变异点；期望值**独立硬编码**在 diff_select_ts_py.py 里。

# H1. 只靠 courseName **精确**命中：前面先放一门「子串也能命中」的课
#     ⇒ 全名精确那一半条件被去掉时，结果会从 9002 变成 9001（专杀 rm_exact_no_name）
COURSES_NAME_ORDER = [
    {"courseId": "9001", "courseName": "安全教育", "courseType": "hikeAiCourse",
     "classId": "N1", "linkUrl": "LN1"},
    {"courseId": "9002", "courseName": "国家安全教育", "courseType": "hikeAiCourse",
     "classId": "N2", "linkUrl": "LN2"},
]
AGENTS_NAME_ORDER = {
    "9001": {"appCode": "APP1", "appName": "课代表9001"},
    "9002": {"appCode": "APP2", "appName": "课代表9002"},
}
case("resolve_name_exact_order",
     [["resolve", "国家安全教育"], ["resolve", "安全教育"]],
     ["resolve", "name_exact_order"],
     dict(BASE_WORLD, courses=COURSES_NAME_ORDER, agents=AGENTS_NAME_ORDER))

# H2. 字符覆盖率**同分**（两门课都拿 1.0）⇒ 严格大于 ⇒ **第一门**胜出
#     ⇒ > 改成 >= 时会变成第二门（专杀 rm_score_ge）
#     ⚠️ 课程名故意让 "网安" 既不是它们的子串、也不是它们的超串 ⇒ 走不到子串那一档
COURSES_SCORE_TIE = [
    {"courseId": "9101", "courseName": "网X安Y", "courseType": "hikeAiCourse",
     "classId": "T1", "linkUrl": "LT1"},
    {"courseId": "9102", "courseName": "安Y网X", "courseType": "hikeAiCourse",
     "classId": "T2", "linkUrl": "LT2"},
]
AGENTS_SCORE_TIE = {
    "9101": {"appCode": "APP1", "appName": "课代表9101"},
    "9102": {"appCode": "APP2", "appName": "课代表9102"},
}
case("resolve_score_tie", [["resolve", "网安"]],
     ["resolve", "score_tie"],
     dict(BASE_WORLD, courses=COURSES_SCORE_TIE, agents=AGENTS_SCORE_TIE))

# H3. 课程**缺 courseId**，且桩里恰好有一个键叫 "None" 的 agent
#     ⇒ Python 在 str(hit["courseId"]) 抛 KeyError；若改成 .get() 则 cid 变成 "None"
#       ⇒ 反而查到 agent、**成功**返回 target ⇒ 「异常只比类名」也拦得住（专杀 rm_cid_no_keyerror）
case("resolve_noid_agent_none", [["resolve", "无id课2"]],
     ["resolve", "noid_agent_none"],
     dict(BASE_WORLD,
          courses=[{"courseName": "无id课2", "courseType": "hikeAiCourse",
                    "classId": "Z1", "linkUrl": "LZ1"}],
          agents={"None": {"appCode": "APP1", "appName": "None键课代表"}}))

# H4. spocCourse **带 agent** ⇒ upstream_model_codes / upstream_models 只跳过 mapCourse
#     ⇒ 把跳过条件改成 spocCourse 时，这门课的模型会凭空消失（专杀 umc_skip_spoc / um_skip_spoc）
COURSES_SPOC_AGENT = [
    {"courseId": "7001", "courseName": "有助教的翻转课", "courseType": "spocCourse",
     "classId": "S1", "linkUrl": "LS1"},
    {"courseId": "7002", "courseName": "图谱课", "courseType": "mapCourse",
     "classId": "S2", "linkUrl": "LS2"},
]
case("spoc_with_agent",
     [["upstream_model_codes", None], ["upstream_models", ""]],
     ["upstream_model_codes", "upstream_models", "spoc_agent"],
     dict(BASE_WORLD,
          courses=COURSES_SPOC_AGENT,
          agents={"7001": {"appCode": "APPS", "appName": "翻转课助教"}},
          models={"APPS": mkmodels([("spoc-only-x", "SPOC 独有模型")])}))


def main() -> int:
    n_ops = sum(len(c["ops"]) for c in CASES)
    with io.open(OUT, "w", encoding="utf-8") as f:
        json.dump({"cases": CASES}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print("已写 %s：%d 条用例 / %d 个 op" % (OUT, len(CASES), n_ops))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
