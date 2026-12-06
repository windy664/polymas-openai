#!/usr/bin/env python3
"""tools/diff_select_ts_py.py —— 阶段 5c「显式选路」判据的对拍。

⚠️ 范围（2026-12-06 用户拍板）：只搬**显式选路**；自动选择（auto / agent 泳道）**不搬**
   ⇒ 本判据里**没有** auto 相关 op（缺口登记在 docs/TS侧待修清单）。

⭐ Python 侧是**黄金标准**：用 Gateway.__new__ 造半构造网关，把
   up / mapc / courses / model_codes_cached / catalog 换成注入的桩
   （**不打上游、不碰 8402、不读凭证**）。
⭐ 异常**只比类名**（两边文案不同是正常的）。
⭐ 比**序列化后的文本**（不是解析后的对象）⇒ dict 键序差异也能抓到。
"""
from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tools", "fixtures", "select_cases.json")
sys.path.insert(0, REPO)

import polymas_openai as G  # noqa: E402


class MockUp:
    def __init__(self, w):
        self.w = w
        self.agent_calls = 0
        self.models_calls = 0

    def list_courses(self):
        return copy.deepcopy(self.w.get("courses", []))

    def agent_of_course(self, cid):
        self.agent_calls += 1
        a = (self.w.get("agents") or {}).get(str(cid))
        return copy.deepcopy(a) if a is not None else None

    def models(self, app_code):
        self.models_calls += 1
        return copy.deepcopy((self.w.get("models") or {}).get(str(app_code), []))


class MockMap:
    def __init__(self, w):
        self.w = w
        self.map_calls = 0

    def map_info(self, cid):
        self.map_calls += 1
        return copy.deepcopy((self.w.get("mapinfo") or {}).get(str(cid), {}))


def _raise(*_a, **_k):
    raise RuntimeError("拿不到模型码")


def make_gw(w):
    gw = G.Gateway.__new__(G.Gateway)
    gw.up = MockUp(w)
    gw.mapc = MockMap(w)
    gw._agents = {}
    gw._lock = threading.Lock()
    gw._model_lock = threading.Lock()
    gw._catalog = None
    gw._catalog_at = 0.0
    gw._catalog_lock = threading.Lock()
    gw._probe_lock = threading.Lock()
    gw._course_models = {}
    gw.courses = lambda refresh=False: copy.deepcopy(w.get("courses", []))
    codes = w.get("codes")
    if codes is None:
        gw.model_codes_cached = _raise
    else:
        gw.model_codes_cached = lambda ttl=600: set(codes)
    gw.catalog = lambda refresh=False: copy.deepcopy(w.get("catalog_ret", {}))
    return gw


def run_op(gw, name, arg, w):
    if name == "static_aliases":
        return G.MODEL_ALIASES
    if name == "kg_models":
        return G.kg_assistant_models()
    if name == "alias_table":
        return gw.alias_table()
    if name == "match_model_code":
        return gw._match_model_code(arg)
    if name == "split_model":
        return list(gw.split_model(arg))
    if name == "resolve":
        gw._agents = {}
        return G.Gateway.resolve(gw, arg)
    if name == "resolve_cached":
        gw._agents = {}
        r1 = G.Gateway.resolve(gw, arg)
        r2 = G.Gateway.resolve(gw, arg)
        return {"r1": r1, "r2": r2,
                "agent_calls": gw.up.agent_calls,
                "map_calls": gw.mapc.map_calls,
                "models_calls": gw.up.models_calls}
    if name == "catalog":
        gw._catalog = None
        gw._catalog_at = 0.0
        real = G.time.time
        G.time.time = lambda: w.get("now", 0.0)
        try:
            return G.Gateway.catalog(gw)
        finally:
            G.time.time = real
    if name == "upstream_model_codes":
        out = gw.upstream_model_codes()
        return {"out": sorted(out), "per": gw._course_models}
    if name == "upstream_models":
        gw._agents = {}
        return gw.upstream_models(arg)
    raise ValueError("未知 op: %s" % name)


def norm(v):
    """异常只留类名（两边文案不同是正常的）。"""
    if isinstance(v, dict) and "__err__" in v:
        inner = v["__err__"]
        py = inner.get("py") if isinstance(inner, dict) else str(inner)
        return {"__err__": {"py": py}}
    return v


REQUIRED_TAGS = [
    "static_aliases", "kg_models", "alias_table", "at_merge",
    "match_model_code", "nocodes", "nonstr",
    "split_model", "at_weird",
    "resolve", "empty", "nondict", "noid", "name_none", "name_missing",
    "mapinfo_missing", "mapinfo_nondict", "agent_nondict", "agent_empty", "cached",
    "catalog", "upstream_model_codes", "upstream_models",
    # 2026-12-06 消逃逸补的地形
    "name_exact_order", "score_tie", "noid_agent_none", "spoc_agent",
]


# ── 独立硬编码期望（纪律①：**不引用**被测模块的任何常量表）─────────────
#    值来自 2026-12-06 用真实 Python 逐条核对后写死；TS 侧改坏必须能被它们抓到。
EXPECT_STATIC_KEYS = [
    "netsec", "ideology", "security", "career", "cs", "math",
    "netsec-glm", "netsec-qwen", "netsec-qwen37", "netsec-doubao",
    "ideology-glm", "ideology-qwen", "ideology-qwen37", "ideology-doubao",
    "security-glm", "security-qwen", "security-qwen37", "security-doubao",
    "career-glm", "career-qwen", "career-qwen37", "career-doubao",
    "cs-kimi", "cs-doubao", "cs-tongyi", "cs-wenxin", "cs-deepseek",
    "math-kimi", "math-doubao", "math-tongyi", "math-wenxin", "math-deepseek",
]
EXPECT_STATIC_VALUES = {
    "netsec": "网络空间安全导论",
    "math": "高等数学I",
    "netsec-glm": "网络空间安全导论/glm-5.3",
    "netsec-qwen37": "网络空间安全导论/qwen3.7-max",
    "career-qwen37": "职业生涯规划/qwen3.7-max",
    "ideology-doubao": "思想道德与法治/Doubao-Seed-2.1-pro",
    "cs-kimi": "程序设计基础/kg-kimi",
    "math-deepseek": "高等数学I/kg-deepseek",
}
EXPECT_KG = [
    ("kg-kimi", "KIMI（图谱课·AI 学伴路）"),
    ("kg-doubao", "豆包（图谱课·AI 学伴路）"),
    ("kg-tongyi", "通义千问（图谱课·AI 学伴路）"),
    ("kg-wenxin", "文心一言（图谱课·AI 学伴路）"),
    ("kg-deepseek", "DeepSeek（图谱课·AI 学伴路）"),
    ("kg-damingbai", "damingbai（图谱课·AI 学伴路）"),
    ("kg-bot", "bot（图谱课·AI 学伴路）"),
]
EXPECT_MATCH = {
    "glm-5.3": "glm-5.3", "GLM-5.3": "glm-5.3", "Glm-5.3": "glm-5.3",
    "qwen3.8-max": "qwen3.8-max", "Qwen3.8-Max": "qwen3.8-max",
    "kg-kimi": "kg-kimi", "KG-KIMI": "kg-kimi", "kg-damingbai": "kg-damingbai",
    "kg-bot": "kg-bot",
    "doubao-seed-2.1-pro": "Doubao-Seed-2.1-pro",
    "Doubao-Seed-2.1-Pro": "Doubao-Seed-2.1-pro",
    "DOUBAO-SEED-2.1-PRO": "Doubao-Seed-2.1-pro",
    "not-a-model": "", "": "", "glm": "", "glm-5.3 ": "", " kg-kimi": "",
    "安全": "", "x/y": "", "0": "", "None": "",
}
EXPECT_SPLIT = {
    "polymas": ["", ""],
    "polymas/": ["", ""],
    "/": ["", ""],
    "": ["", ""],
    "polymas-openai": ["", ""],
    "polymas/国家安全教育": ["国家安全教育", ""],
    "polymas/国家安全教育/glm-5.3": ["国家安全教育", "glm-5.3"],
    "国家安全教育": ["国家安全教育", ""],
    "国家安全教育/glm-5.3": ["国家安全教育", "glm-5.3"],
    "glm-5.3": ["", "glm-5.3"],
    "GLM-5.3": ["", "glm-5.3"],
    "netsec-glm": ["网络空间安全导论", "glm-5.3"],
    "NETSEC-GLM": ["网络空间安全导论", "glm-5.3"],
    "cs-kimi": ["程序设计基础", "kg-kimi"],
    "math-deepseek": ["高等数学I", "kg-deepseek"],
    "career-qwen37": ["职业生涯规划", "qwen3.7-max"],
    "netsec": ["网络空间安全导论", ""],
    "cs": ["程序设计基础", ""],
    "math": ["高等数学I", ""],
    "ideology-doubao": ["思想道德与法治", "Doubao-Seed-2.1-pro"],
    # ⭐ auto 在这一层**不是**模型也不是别名 ⇒ 当成课程名（缺口在 Handler 层）
    "polymas/auto": ["auto", ""],
    "auto": ["auto", ""],
    "polymas/auto/glm-5.3": ["auto", "glm-5.3"],
    "polymas/国家安全教育/GLM-5.3": ["国家安全教育", "glm-5.3"],
    "国家安全教育/kg-kimi": ["国家安全教育", "kg-kimi"],
    "课程/带/斜杠/glm-5.3": ["课程/带/斜杠", "glm-5.3"],
    # ⚠️ 只剥**第一段** polymas 前缀
    "polymas/polymas/glm-5.3": ["polymas", "glm-5.3"],
    "polymas-openai/国家安全教育/qwen3.8-max": ["国家安全教育", "qwen3.8-max"],
    "不存在的别名": ["不存在的别名", ""],
    # ⚠️ 扁平别名**只在单段**时展开
    "netsec-glm/extra": ["netsec-glm/extra", ""],
    "netsec-glm/glm-5.3": ["netsec-glm", "glm-5.3"],
    # ⚠️ 不 strip 空白
    " ": [" ", ""],
    "  glm-5.3  ": ["  glm-5.3  ", ""],
    "glm-5.3/": ["", "glm-5.3"],
    "/glm-5.3": ["", "glm-5.3"],
}
EXPECT_RESOLVE = {
    "": ("hikeAiCourse", "1001"),
    "网络空间安全导论": ("hikeAiCourse", "1001"),
    "国家安全教育": ("hikeAiCourse", "1003"),
    "国家安全": ("hikeAiCourse", "1003"),
    "网络安全": ("hikeAiCourse", "1001"),
    "网安": ("hikeAiCourse", "1001"),
    "1001": ("hikeAiCourse", "1001"),
    "1002": ("hikeAiCourse", "1002"),
    "2001": ("mapCourse", "2001"),
    "2002": ("mapCourse", "2002"),
    "3001": ("spocCourse", "3001"),
    "3002": ("spocCourse", "3002"),
    "高等数学I": ("mapCourse", "2002"),
    "高等数学I(理)": ("mapCourse", "2002"),
    "程序设计基础": ("mapCourse", "2001"),
    "思想道德与法治": ("hikeAiCourse", "1002"),
    "形势与政策": ("spocCourse", "3001"),
    "军事理论": ("spocCourse", "3002"),
    "网络空间安全导论2026年秋冬学期": ("hikeAiCourse", "1001"),
    "  国家安全教育  ": ("hikeAiCourse", "1003"),
    "国家安全教育 ": ("hikeAiCourse", "1003"),
    "国": ("hikeAiCourse", "1003"),
    "安全教育": ("hikeAiCourse", "1003"),
    # ⭐ 字符覆盖率阈值：0.6 刚好命中 / 0.667 命中 / 0.4 不命中
    "网空安xy": ("hikeAiCourse", "1001"),
    "网安x": ("hikeAiCourse", "1001"),
}
EXPECT_RESOLVE_ERR = {
    "职业生涯规划": "KeyError",
    "不存在的课程": "KeyError",
    "xyz": "KeyError",
    "1": "KeyError",
    "1004": "KeyError",
}
#: resolve_cached 三个 op 累计的桩调用次数（缓存命中 ⇒ 第二次不再打上游）
EXPECT_CACHED_CALLS = {"agent_calls": 1, "map_calls": 1, "models_calls": 0}
EXPECT_UMC_OUT = [
    "Doubao-Seed-2.0-mini", "Doubao-Seed-2.1-pro", "Doubao-Seed-2.1-turbo",
    "deepseek-v4.1-flash", "doubao-seed-evolving", "glm-5.3", "glm-5.3-flash",
    "kg-bot", "kg-damingbai", "kg-deepseek", "kg-doubao", "kg-kimi",
    "kg-tongyi", "kg-wenxin", "qwen3.7-max", "qwen3.8-flash", "qwen3.8-max",
]
EXPECT_UMC_PER_KEYS = ["网络空间安全导论", "思想道德与法治", "国家安全教育"]
EXPECT_UM_LEN = {"": 17, "网络空间安全导论": 10, "程序设计基础": 7}
EXPECT_CATALOG_AT = 1700000000.5

#: H1 —— 只靠 courseName 精确命中（先「子串也能命中」的课，后全名相同的课）
EXPECT_NAME_EXACT_ORDER = {
    "国家安全教育": ("hikeAiCourse", "9002"),
    "安全教育": ("hikeAiCourse", "9001"),
}
#: H2 —— 字符覆盖率同分 ⇒ 严格大于 ⇒ 第一门胜出
EXPECT_SCORE_TIE = {"网安": ("hikeAiCourse", "9101")}
#: H3 —— 课程缺 courseId ⇒ **必须**抛 KeyError（不能因为 "None" 恰好有 agent 而成功）
EXPECT_NOID_AGENT_NONE = "KeyError"
#: H4 —— spocCourse 带 agent ⇒ 只跳过 mapCourse（并集 / 每课映射 / 列表长度）
EXPECT_SPOC_UMC_OUT = [
    "kg-bot", "kg-damingbai", "kg-deepseek", "kg-doubao", "kg-kimi",
    "kg-tongyi", "kg-wenxin", "spoc-only-x",
]
EXPECT_SPOC_UMC_PER = {"有助教的翻转课": ["spoc-only-x"]}
EXPECT_SPOC_UM_LEN = 8


def main(argv):
    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]

    proc = subprocess.run(["node", "src/cli.ts", "--select-cases", FIX],
                          cwd=REPO, capture_output=True)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:3000])
        return 1
    try:
        ts = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception as e:
        print("✗ TS 侧输出不是合法 JSON: %s" % e)
        print(proc.stdout.decode("utf-8", "replace")[:1500])
        return 1

    bad = 0
    indep_bad = 0
    n_ops = 0
    cover = set()
    # ⚠️ 期望**按用例取**：不同 world（codes=None / 非 dict 课程）会撞同一个参数键，
    #    用全局 dict 收集会被后面的用例覆盖 ⇒ 假失败。
    case_out = {}
    case_ops = {c["id"]: c["ops"] for c in cases}
    for c in cases:
        cid = c["id"]
        w = c.get("world") or {}
        gw = make_gw(w)
        outs = []
        for op in c["ops"]:
            name = op[0]
            arg = op[1] if len(op) > 1 else None
            n_ops += 1
            try:
                outs.append(norm(run_op(gw, name, arg, w)))
            except Exception as e:
                outs.append({"__err__": {"py": type(e).__name__}})
        for t in c.get("tags", []):
            cover.add(t)
        case_out[cid] = outs

        ts_ops = (ts.get(cid) or {}).get("ops")
        if ts_ops is None:
            bad += 1
            print("✗ TS 侧缺用例 %s" % cid)
            continue
        if len(ts_ops) != len(outs):
            bad += 1
            print("✗ op 数不符 %s: PY=%d TS=%d" % (cid, len(outs), len(ts_ops)))
            continue
        for i, (a, b) in enumerate(zip(outs, ts_ops)):
            ta = json.dumps(a, ensure_ascii=True)
            tb = json.dumps(norm(b), ensure_ascii=True)
            if ta != tb:
                bad += 1
                print("✗ 不一致 %s op#%d (%s)" % (cid, i, c["ops"][i][0]))
                print("   PY=%s" % ta[:500])
                print("   TS=%s" % tb[:500])

    for t in REQUIRED_TAGS:
        if t not in cover:
            bad += 1
            print("✗ 覆盖标签缺失: %s" % t)

    # ── 独立硬编码期望 ──
    def arg_of(cid, i):
        op = (case_ops.get(cid) or [])[i]
        return op[1] if len(op) > 1 else None

    def pairs(cid, opname):
        outs_ = case_out.get(cid) or []
        return [(arg_of(cid, i), outs_[i])
                for i, op in enumerate(case_ops.get(cid) or [])
                if op[0] == opname and i < len(outs_)]

    def got_of(cid, i):
        outs_ = case_out.get(cid) or []
        return outs_[i] if i < len(outs_) else None

    static_seen = got_of("static_aliases", 0)
    kg_seen = got_of("kg_models", 0)
    catalog_seen = got_of("catalog_basic", 0)
    umc_seen = got_of("umc_basic", 0)
    match_seen = dict((a, g) for a, g in pairs("match_all", "match_model_code"))
    split_seen = dict((a, g) for a, g in pairs("split_all", "split_model"))
    resolve_seen = dict((a, g) for a, g in pairs("resolve_all", "resolve"))
    um_seen = pairs("um_all", "upstream_models")
    cached_seen = [case_out["resolve_cached"][-1]] if case_out.get("resolve_cached") else []

    if static_seen is None or list(static_seen.keys()) != EXPECT_STATIC_KEYS:
        indep_bad += 1
        print("✗ 硬编码静态别名**键序**不符")
        print("   期望 %r" % (EXPECT_STATIC_KEYS,))
        print("   实际 %r" % (list(static_seen.keys()) if static_seen else None,))
    else:
        for k, want in EXPECT_STATIC_VALUES.items():
            if static_seen.get(k) != want:
                indep_bad += 1
                print("✗ 硬编码静态别名 %r 不符: 期望 %r 实际 %r"
                      % (k, want, static_seen.get(k)))
    got_kg = [(x.get("modelCode"), x.get("modelName")) for x in (kg_seen or [])
              if isinstance(x, dict)]
    if got_kg != EXPECT_KG:
        indep_bad += 1
        print("✗ 硬编码 kg_assistant_models 不符")
        print("   期望 %r" % (EXPECT_KG,))
        print("   实际 %r" % (got_kg,))
    for s, want in EXPECT_MATCH.items():
        if s in match_seen and match_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 match_model_code(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, match_seen[s]))
    for s, want in EXPECT_SPLIT.items():
        if s in split_seen and split_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 split_model(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, split_seen[s]))
    for s, want in EXPECT_RESOLVE.items():
        got = resolve_seen.get(s)
        if got is None:
            continue
        if not isinstance(got, dict) or "__err__" in got:
            indep_bad += 1
            print("✗ 硬编码 resolve(%r) 应成功，实际 %r" % (s, got))
        elif (got.get("kind"), got.get("courseId")) != want:
            indep_bad += 1
            print("✗ 硬编码 resolve(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, (got.get("kind"), got.get("courseId"))))
    for s, want in EXPECT_RESOLVE_ERR.items():
        got = resolve_seen.get(s)
        if got is None:
            continue
        if not (isinstance(got, dict) and got.get("__err__", {}).get("py") == want):
            indep_bad += 1
            print("✗ 硬编码 resolve(%r) 应抛 %s，实际 %r" % (s, want, got))
    if cached_seen:
        last = cached_seen[-1]
        for k, want in EXPECT_CACHED_CALLS.items():
            if last.get(k) != want:
                indep_bad += 1
                print("✗ 硬编码 resolve_cached %s 不符: 期望 %r 实际 %r"
                      % (k, want, last.get(k)))
    if umc_seen is None or umc_seen.get("out") != EXPECT_UMC_OUT:
        indep_bad += 1
        print("✗ 硬编码 upstream_model_codes 并集不符")
        print("   期望 %r" % (EXPECT_UMC_OUT,))
        print("   实际 %r" % (umc_seen.get("out") if umc_seen else None,))
    elif sorted(umc_seen.get("per", {}).keys()) != sorted(EXPECT_UMC_PER_KEYS):
        indep_bad += 1
        print("✗ 硬编码 upstream_model_codes 每课映射键不符: %r"
              % (sorted(umc_seen.get("per", {}).keys()),))
    for arg, got in um_seen:
        if arg in EXPECT_UM_LEN:
            if not isinstance(got, list) or len(got) != EXPECT_UM_LEN[arg]:
                indep_bad += 1
                print("✗ 硬编码 upstream_models(%r) 长度不符: 期望 %d 实际 %r"
                      % (arg, EXPECT_UM_LEN[arg],
                         len(got) if isinstance(got, list) else got))
    if catalog_seen is None or catalog_seen.get("at") != EXPECT_CATALOG_AT:
        indep_bad += 1
        print("✗ 硬编码 catalog at 不符: 期望 %r 实际 %r"
              % (EXPECT_CATALOG_AT, catalog_seen.get("at") if catalog_seen else None))

    # ── H. 消逃逸补的地形（独立硬编码期望）──
    for cid, table, label in (
            ("resolve_name_exact_order", EXPECT_NAME_EXACT_ORDER, "name_exact_order"),
            ("resolve_score_tie", EXPECT_SCORE_TIE, "score_tie")):
        seen = dict((a, g) for a, g in pairs(cid, "resolve"))
        if not seen:
            indep_bad += 1
            print("✗ %s 用例根本没跑到" % label)
        for s, want in table.items():
            got = seen.get(s)
            if not isinstance(got, dict) or "__err__" in got:
                indep_bad += 1
                print("✗ 硬编码 %s resolve(%r) 应成功，实际 %r" % (label, s, got))
            elif (got.get("kind"), got.get("courseId")) != want:
                indep_bad += 1
                print("✗ 硬编码 %s resolve(%r) 不符: 期望 %r 实际 %r"
                      % (label, s, want, (got.get("kind"), got.get("courseId"))))
    noid = got_of("resolve_noid_agent_none", 0)
    if not (isinstance(noid, dict)
            and noid.get("__err__", {}).get("py") == EXPECT_NOID_AGENT_NONE):
        indep_bad += 1
        print("✗ 硬编码 resolve_noid_agent_none 应抛 %s，实际 %r"
              % (EXPECT_NOID_AGENT_NONE, noid))
    spoc_umc = got_of("spoc_with_agent", 0)
    spoc_um = got_of("spoc_with_agent", 1)
    if not isinstance(spoc_umc, dict) or spoc_umc.get("out") != EXPECT_SPOC_UMC_OUT:
        indep_bad += 1
        print("✗ 硬编码 spoc upstream_model_codes 并集不符")
        print("   期望 %r" % (EXPECT_SPOC_UMC_OUT,))
        print("   实际 %r" % (spoc_umc.get("out") if isinstance(spoc_umc, dict) else spoc_umc,))
    elif spoc_umc.get("per") != EXPECT_SPOC_UMC_PER:
        indep_bad += 1
        print("✗ 硬编码 spoc upstream_model_codes 每课映射不符: 期望 %r 实际 %r"
              % (EXPECT_SPOC_UMC_PER, spoc_umc.get("per")))
    if not isinstance(spoc_um, list) or len(spoc_um) != EXPECT_SPOC_UM_LEN:
        indep_bad += 1
        print("✗ 硬编码 spoc upstream_models('') 长度不符: 期望 %d 实际 %r"
              % (EXPECT_SPOC_UM_LEN,
                 len(spoc_um) if isinstance(spoc_um, list) else spoc_um))

    # ⚠️ 防「断言根本没跑」的假绿：每张期望表都必须真的命中过至少一条
    for label, table, seen in (
            ("EXPECT_MATCH", EXPECT_MATCH, match_seen),
            ("EXPECT_SPLIT", EXPECT_SPLIT, split_seen),
            ("EXPECT_RESOLVE", EXPECT_RESOLVE, resolve_seen),
            ("EXPECT_RESOLVE_ERR", EXPECT_RESOLVE_ERR, resolve_seen)):
        hit = sum(1 for k in table if k in seen)
        if hit == 0:
            indep_bad += 1
            print("✗ %s 一条都没命中 ⇒ 判据没牙齿" % label)

    print()
    print("对拍 %d 条 / %d 个 op | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), n_ops, bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
