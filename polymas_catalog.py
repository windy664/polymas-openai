#!/usr/bin/env python3
"""polymas_catalog.py —— **自动探测**课程与上游模型，生成**跨学期稳定**的别名。

⭐ 为什么需要这个（2026-12-01 晚，用户提问驱动）：
   「下学期的课程名字啥的可能会变」⇒ 原来那张**硬编码**的别名表
   （`COURSE_ALIAS_PREFIX` / `COMBO_MODEL_ALIASES`）会**整体失效**。
   ⇒ 别名必须能**从上游实时探测**出来。

⭐⭐ 三个设计要点：

① **课程 id 必须跨学期稳定**
   实测课程名带学期尾巴：
       「程序设计基础**2026年秋冬学期**」   ← 下学期会变成 2027…
       「**26-27-1**思想道德与法治」        ← 下学期会变成 27-28-1
   ⇒ 先**剥掉学期前后缀**（「程序设计基础」）⇒ 再派生 id
   ⇒ ⇒ **同一门课，下学期 id 不变**（这才是「自动探测」的意义）。

② **别名要可读** ⇒ 用**拼音首字母**（GB2312 一级汉字按拼音排序 ⇒ 区位码二分）
   ⇒ 零第三方依赖（环境里没有 pypinyin）
   ⇒ 「网络空间安全导论」⇒ `wlkjaqdl`（安=ā 全=quán）
   ⚠️ 只给**有 AI 学伴的课**生成别名（翻转课 spocCourse 没有 AI ⇒ 排除）
   ⇒ 顺带解决「思想道德与法治」和「26-27（1）思想道德与法治」剥后同名的冲突。

③ **模型短名要先保「旧名」**
   现有 opencode 配置里已经在用 `netsec-glm` / `netsec-qwen` / `netsec-doubao`
   ⇒ **这三个短名不能变** ⇒ 用一张优先表锁定，其余自动派生。
"""
from __future__ import annotations

import bisect
import json
import os
from typing import Any
import hashlib
import re
from typing import Any

# ── 拼音首字母（GB2312 一级汉字按拼音排序 ⇒ 区位码二分）────────────────
# ⚠️ 参照字**必须是一级字**（区位码 ≤ 8794）：二级字（如「啊」「芭」）码值巨大
#    ⇒ 会破坏排序 ⇒ 二分结果全错（2026-12-01 实测踩过：「间」被算成 A）。
_FIRST_TABLE = [
    ("A", "阿"), ("B", "八"), ("C", "擦"), ("D", "搭"), ("E", "蛾"),
    ("F", "发"), ("G", "噶"), ("H", "哈"), ("J", "击"), ("K", "喀"),
    ("L", "垃"), ("M", "妈"), ("N", "拿"), ("O", "哦"), ("P", "啪"),
    ("Q", "期"), ("R", "然"), ("S", "撒"), ("T", "塌"), ("W", "挖"),
    ("X", "昔"), ("Y", "压"), ("Z", "匝"),
]


def _gb_code(ch: str) -> int | None:
    b = ch.encode("gb2312", errors="ignore")
    if len(b) != 2:
        return None
    return (b[0] - 0xA0) * 100 + (b[1] - 0xA0)


_BOUND = sorted((_gb_code(c), L) for L, c in _FIRST_TABLE if _gb_code(c))
_BOUND_KEYS = [k for k, _ in _BOUND]


def pinyin_initial(ch: str) -> str:
    """单字的首字母（未知字 ⇒ 空串）。"""
    if ch.isascii():
        return ch.upper() if ch.isalnum() else ""
    c = _gb_code(ch)
    if c is None:
        return ""
    i = bisect.bisect_right(_BOUND_KEYS, c) - 1
    return _BOUND[i][1] if i >= 0 else ""


def pinyin_initials(s: str) -> str:
    return "".join(pinyin_initial(ch) for ch in s).lower()


# ── 学期前后缀剥离 ───────────────────────────────────────────────────
#: 尾部：2026年秋冬学期 / 2026-2027-1
_TERM_TAIL = [
    re.compile(r"\s*\d{4}\s*年[\s一-鿿]*学期.*$"),
    re.compile(r"\s*\d{4}-\d{4}-\d+.*$"),
    re.compile(r"\s*\d{4}/\d{4}.*$"),
]
#: 头部：26-27-1 / 26-27（1）/ 26-27
_TERM_HEAD = [
    re.compile(r"^\s*\d{2}-\d{2}\s*[（(]\s*\d+\s*[）)]\s*"),
    re.compile(r"^\s*\d{2}-\d{2}(-\d+)?\s*[-－]?\s*"),
    re.compile(r"^\s*\d{2}\s*[-－]\s*\d{2}\s*"),
]


def strip_term(name: str) -> str:
    """剥掉课程名里的**学期前后缀** ⇒ 得到「跨学期稳定的课名」。"""
    s = str(name or "").strip()
    for rx in _TERM_TAIL:
        s = rx.sub("", s)
    for rx in _TERM_HEAD:
        s = rx.sub("", s)
    # ⚠️ 只剥空白和连字符，**不能剥括号**（「高等数学I(理)」的括号要留着）
    return s.strip(" -－") or str(name or "").strip()


def course_stable_key(name: str) -> str:
    """课程的**跨学期稳定**短键（拼音首字母）。"""
    base = strip_term(name)
    key = pinyin_initials(base)
    # 只剩 ASCII 数字/字母时直接用（英文课名）
    ascii_part = re.sub(r"[^A-Za-z0-9]+", "", base)
    if ascii_part and not key:
        key = ascii_part.lower()
    return key or ("c" + hashlib.sha1(base.encode("utf-8")).hexdigest()[:6])


# ── 课程别名 ─────────────────────────────────────────────────────────
#: 有 AI 学伴的课程类型（翻转课 spocCourse **没有** AI ⇒ 排除）
AI_COURSE_TYPES = ("hikeAiCourse", "mapCourse")


def _course_name(c: Any) -> str:
    if isinstance(c, dict):
        return str(c.get("courseName") or c.get("name") or "")
    return str(c or "")


def _course_items(courses: list[dict]) -> list[tuple[str, str, str]]:
    """⇒ `[(稳定键, 课程全名, courseId)]`，**只含有 AI 学伴**的课。

    ⚠️ 这里是**唯一**的过滤点（翻转课 spocCourse 没有 AI ⇒ 排除），
       别名表和索引表都从它派生 ⇒ 不会漂移。
    """
    items: list[tuple[str, str, str]] = []
    for c in courses or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("courseType") or "") not in AI_COURSE_TYPES:
            continue
        name = _course_name(c)
        if not name:
            continue
        items.append((course_stable_key(name), name,
                      str(c.get("courseId") or c.get("appCode") or "")))
    return items


def build_course_aliases(courses: list[dict]) -> dict[str, str]:
    """探测到的课程 ⇒ `{稳定别名: 课程全名}`。

    ⭐ 只给**有 AI 学伴**的课生成（翻转课排除 ⇒ 顺带解决剥学期后的同名冲突）。
    ⭐ 值是**课程全名**（带学期尾巴）⇒ 网关侧走精确匹配，稳。
    ⭐ 冲突时用 courseId 的短哈希消歧（跨学期不变）。
    """
    out: dict[str, str] = {}
    used: set[str] = set()
    items = _course_items(courses)
    # 稳定键相同 ⇒ 用 courseId 哈希消歧（保证**跨学期不变**）
    seen: dict[str, int] = {}
    for key, _name, _cid in items:
        seen[key] = seen.get(key, 0) + 1
    for key, name, cid in items:
        alias = key
        if seen.get(key, 0) > 1:
            h = hashlib.sha1((cid or name).encode("utf-8")).hexdigest()[:4]
            alias = f"{key}-{h}"
        base, i = alias, 2
        while alias in used:
            alias = f"{base}-{i}"
            i += 1
        used.add(alias)
        out[alias] = name
    return out


def build_course_index(courses: list[dict]) -> dict[str, str]:
    """课程全名 ⇒ 稳定别名。

    ⚠️ 与 `build_course_aliases` **同源**（都走 `_course_items`）
       ⇒ 不会出现「两张表对不上」的漂移。
    """
    return {name: alias for alias, name in build_course_aliases(courses).items()}


# ── 模型短名 ─────────────────────────────────────────────────────────
#: ⭐ **锁定旧短名**（opencode 配置里已在用 ⇒ 不能变）
PREFERRED_MODEL_SHORT = {
    "glm-5.3": "glm",
    "qwen3.8-max": "qwen",
    "doubao-seed-2.1-pro": "doubao",
}

#: agent 场景的**模型优先级**（= `auto` 的**冷启动先验**，按实测延迟排）
#:
#: ⚠️⚠️ **2026-12-02 晚重排**：原来这张表写的是「glm 3.2s < doubao 4.6s < qwen 6.8s」
#:    （**早期**的一次测量）⇒ 早就过时了：2026-12-02 同窗重测（10 模型、n=3/模型）
#:    把 glm-5.3 测成**最慢**（7.0s，表里排第 1 ⇒ 选中的就是它）；
#:    而**真实会话**更狠：glm-5.3 一轮**思考 2.5 万~12.5 万字、耗时 3~8 分钟**
#:    （实测 EMA **234 秒**）⇒ 用户体验就是「等好久才出结果」。
#:
#: ⇒ 现在的排序依据（两轮实测：10 模型 n=3/模型；候选 5 模型同窗交错 n=2/臂）：
#:       deepseek-v4.1-flash  2.4s / 5.5s  照做 3/3、2/2
#:       qwen3.8-flash        3.0s / 4.8s  照做 3/3、2/2
#:       qwen3.7-max          3.7s / 3.6s  照做 3/3、2/2
#:       doubao-seed-evolving 4.4s / 5.0s  照做 3/3、2/2
#:       Doubao-Seed-2.0-mini 2.5s / 2.8s  最快，但有**一轮没照做**（1/2）⇒ 往后放
#:       glm-5.3              7.0s / **234s** ⇒ 垫底
#:
#: ⚠️ 这是**离线量一次**写下来的（`tools/bench_agent_latency.py`），
#:    不是每次启动都测（启动即测 ⇒ 慢 + 污染账号历史）。
#: ⚠️ **短名别名不受影响**（`PREFERRED_MODEL_SHORT` 单独锁：
#:    `glm` ⇒ glm-5.3、`qwen` ⇒ qwen3.8-max、`doubao` ⇒ doubao-seed-2.1-pro）⇒ 改顺序不破坏旧配置。
MODEL_PRIORITY = [
    "deepseek-v4.1-flash", "qwen3.8-flash", "qwen3.7-max",
    "doubao-seed-evolving", "Doubao-Seed-2.0-mini", "glm-5.3-flash",
    "Doubao-Seed-2.1-turbo", "Doubao-Seed-2.1-pro", "qwen3.8-max",
    "glm-5.3",
]


def _split_model_code(code: str) -> tuple[str, str, str]:
    """⇒ (家族, 版本, 变体)。例：`qwen3.8-flash` ⇒ ('qwen','3.8','flash')

    ⚠️ **版本和变体必须分开**（2026-12-01 实测踩过）：
       原来的正则遇到 `glm-5.3-flash` 时**版本组匹配不上**
       （`glm` 后面是 `-`）⇒ 整串掉进「变体」组 ⇒ 变体变成 `5.3-flash`
       ⇒ 派生短名变成 `glm-5.3-flash`（难看且不稳）。
       ⇒ 改成「先切家族，再按 `-` 切剩余部分，**首段是数字就是版本**」。
    """
    s = str(code or "").lower().replace("seed-", "").replace("_", "-")
    m = re.match(r"^([a-z]+)(.*)$", s)
    if not m:
        return (s, "", "")
    fam, rest = m.group(1), m.group(2).lstrip("-")
    if not rest:
        return (fam, "", "")
    head, _, tail = rest.partition("-")
    if re.fullmatch(r"v?\d+(\.\d+)?", head):
        return (fam, head.lstrip("v"), tail)
    return (fam, "", rest)


def build_model_aliases(model_codes: list[str]) -> dict[str, str]:
    """上游模型码 ⇒ `{短名: 模型码}`。

    ⭐ 优先表锁定的短名**不变**（向后兼容）；
    其余自动派生：家族唯一 ⇒ 家族名；多个 ⇒ 家族+变体；还冲突 ⇒ 加版本。
    """
    codes = [str(c) for c in model_codes if c]
    lower = {c.lower(): c for c in codes}
    out: dict[str, str] = {}
    used: set[str] = set()

    # ① 优先表先占坑
    for code_low, short in PREFERRED_MODEL_SHORT.items():
        real = lower.get(code_low)
        if real and short not in out:
            out[short] = real
            used.add(short)

    # ② 其余按家族聚合
    rest = [c for c in codes if c.lower() not in
            {k for k in PREFERRED_MODEL_SHORT if k in lower}]
    fams: dict[str, list[str]] = {}
    for c in rest:
        fam, _ver, _var = _split_model_code(c)
        fams.setdefault(fam, []).append(c)

    def _alloc(cand: str) -> str:
        alias, i = cand, 2
        while alias in used:
            alias = f"{cand}-{i}"
            i += 1
        used.add(alias)
        return alias

    def _first_free(cands: list[str]) -> str:
        """按候选顺序取第一个没被占用的；全占 ⇒ 最后一个 + 序号。"""
        free = [c for c in cands if c not in used]
        if free:
            return _alloc(free[0])
        return _alloc(cands[-1])

    for fam, group in fams.items():
        if len(group) == 1:
            c = group[0]
            _f, ver, var = _split_model_code(c)
            # ⚠️ 家族名可能被优先表占了（如 `glm`）⇒ 退回「家族+变体」
            cands = [fam]
            if var and not var.isdigit():
                cands.append(f"{fam}-{var}")
            if ver:
                cands.append(f"{fam}-{ver.replace('.', '')}"
                             + (f"-{var}" if var else ""))
            out[_first_free(cands)] = c
            continue
        for c in group:
            _f, ver, var = _split_model_code(c)
            cand = f"{fam}-{var}" if var and not var.isdigit() else fam
            if cand in used:
                cand = f"{fam}-{ver.replace('.', '')}" + (f"-{var}" if var else "")
            out[_alloc(cand)] = c

    return out


def build_combined_aliases(courses: list[dict],
                          model_codes: list[str]) -> dict[str, str]:
    """探测结果 ⇒ **合并别名表** `{别名: 目标}`。

    三类目标：
      · **课程名**       —— 课程别名（拼音首字母，跨学期稳定）
      · 「课程名/模型码」 —— 组合别名（**只有课代表课**能切模型）
      · **模型码**       —— 裸模型短名（`glm` ⇒ `glm-5.3`，默认课程）

    ⚠️ **只有课代表课（hikeAiCourse）才有组合别名**：
       图谱课（mapCourse）的 Dify workflow **固定** `kg-qa-deepseek-R1`
       ⇒ 给它配模型别名 = 骗客户端（实测确认切不动）。
    ⚠️ 翻转课（spocCourse）**没有 AI** ⇒ 连课程别名都不给。
    """
    out: dict[str, str] = {}
    index = build_course_index(courses)
    mal = build_model_aliases(model_codes)

    # ① 课程别名
    for name, alias in index.items():
        out.setdefault(alias, name)
    # ② 裸模型短名
    for short, code in mal.items():
        out.setdefault(short, code)
    # ③ 组合别名（课代表课 × 上游模型）
    for c in courses or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("courseType") or "") != "hikeAiCourse":
            continue
        name = _course_name(c)
        calias = index.get(name)
        if not calias:
            continue
        for short, code in mal.items():
            out.setdefault(f"{calias}-{short}", f"{name}/{code}")
    return out


#: ⭐⭐⭐ **模型「聪明档」清单**（2026-12-03 **用户给的事实**，不再靠名字猜）
#:
#:   **smart（聪明）** ⇒ 给**普通问答**（知识问答：答案质量就是产品）
#:   **fast（其余）**   ⇒ 给 **agent**（格式合规够用，决策交给客户端循环；延迟要紧）
#:
#: ⚠️⚠️ **曾经按名字猜过（max/pro ⇒ 强）⇒ 被用户当场纠正**：
#:    「qwen 不是傻模型吗？聪明的是 glm5.3 和 deepseek」
#:    ⇒ **名字里的 max/pro/flash 不代表智能水平** ⇒ 改成**显式清单**。
#:
#: ⭐ 清单可以**改文件即时生效**（不用重启）：
#:    ~/.config/polymas-openai/model_tiers.json
#:      {"smart": ["glm-5.3", "deepseek-v4.1-flash"], "fast": []}
#:    （"fast" 省略 ⇒ 除 smart 之外都算快档；写了 ⇒ 强制快档）
DEFAULT_SMART_MODELS = ["glm-5.3", "deepseek-v4.1-flash"]
DEFAULT_FAST_MODELS: list[str] = []

#: 档位文件的环境变量（默认在 XDG 配置目录）
TIER_FILE_ENV = "POLYMAS_TIER_FILE"

_TIER_CACHE: dict[str, Any] = {"mtime": 0.0, "smart": None, "fast": None}


def tier_file_path() -> str:
    env = (os.environ.get(TIER_FILE_ENV) or "").strip()
    return env or os.path.expanduser("~/.config/polymas-openai/model_tiers.json")


def load_tiers() -> tuple[list[str], list[str]]:
    """⇒ (聪明档, 快档)；优先读档位文件（改了即时生效），否则用内置默认。"""
    path = tier_file_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        _TIER_CACHE.update({"mtime": 0.0,
                            "smart": list(DEFAULT_SMART_MODELS),
                            "fast": list(DEFAULT_FAST_MODELS)})
        return list(DEFAULT_SMART_MODELS), list(DEFAULT_FAST_MODELS)
    if _TIER_CACHE["mtime"] != mtime or _TIER_CACHE["smart"] is None:
        smart, fast = list(DEFAULT_SMART_MODELS), list(DEFAULT_FAST_MODELS)
        try:
            with open(path, encoding="utf-8") as f:
                j = json.load(f)
            if isinstance(j, dict):
                if isinstance(j.get("smart"), list):
                    smart = [str(x) for x in j["smart"]]
                if isinstance(j.get("fast"), list):
                    fast = [str(x) for x in j["fast"]]
        except Exception:
            pass
        _TIER_CACHE.update({"mtime": mtime, "smart": smart, "fast": fast})
    return list(_TIER_CACHE["smart"] or []), list(_TIER_CACHE["fast"] or [])


def model_tier(code: str) -> str:
    """⇒ 这个模型属于哪一档："smart" 或 "fast"。"""
    c = str(code or "").strip()
    if not c:
        return "fast"
    smart, fast = load_tiers()
    if c in smart:
        return "smart"
    if c in fast:
        return "fast"
    return "fast"          # 未知模型 ⇒ 保守算快档（聪明档只放**已确认**的）


def split_by_tier(codes: list[str]) -> tuple[list[str], list[str]]:
    """⇒ (聪明档列表, 快档列表)（保持传入顺序）。"""
    smart: list[str] = []
    fast: list[str] = []
    for c in codes or []:
        (smart if model_tier(c) == "smart" else fast).append(c)
    return smart, fast


def pick_model(model_codes: list[str], priority: list[str] | None = None) -> str:
    """按**优先级表**挑一个模型码（表里没有的 ⇒ 用探测到的第一个）。"""
    pri = priority if priority is not None else MODEL_PRIORITY
    lower = {str(c).lower(): c for c in model_codes}
    for p in pri:
        hit = lower.get(str(p).lower())
        if hit:
            return hit
    return str(model_codes[0]) if model_codes else ""

#: **旗舰模型**（质量最高的那一档）⇒ 知识问答泳道**优先选它**，不按速度挑 flash
#: ⚠️ 用户 2026-12-03 的事实：**glm-5.3 质量最高**（不是 qwen）
FLAGSHIP_MODELS = ["glm-5.3"]


def pick_flagship(model_codes: list[str]) -> str:
    """
    候选里有没有**旗舰**（质量最高）⇒ 有就返回它。

    ⭐ 为什么单独拎出来（2026-12-03）：
      档位分流把「聪明档」筛出来了，但选路器 SPEED.pick **按速度**排
      ⇒ MODEL_PRIORITY 里 flash 在前、glm-5.3 在**最后**
      ⇒ 实测：聪明档 = [glm-5.3, deepseek-v4.1-flash]，
        SPEED.pick 在 2 千 / 6 万 / 20 万字三个规模下**全都**选 deepseek-v4.1-flash
      ⇒ **glm-5.3 一次都没被选中**
      ⇒ 与「知识问答答案质量就是产品、该用最强模型」相反。

    ⚠️ 只在**普通问答泳道**用（agent 泳道要的是延迟，不是质量）。
    """
    lower = {str(c).lower(): c for c in model_codes}
    for f in FLAGSHIP_MODELS:
        hit = lower.get(str(f).lower())
        if hit:
            return hit
    return ""

# ── 自检 ─────────────────────────────────────────────────────────────
def _selftest() -> None:
    """离线自检（不需要网络）⇒ 断言必须钉死。"""
    # 拼音首字母
    assert pinyin_initial("网") == "W", pinyin_initial("网")
    assert pinyin_initial("间") == "J", pinyin_initial("间")   # 踩过二级字表的坑
    assert pinyin_initial("论") == "L"
    # ⚠️ 「安全」= ān quán ⇒ A Q（我第一次把期望值写成 wlkjqdl ⇒ 判据自己错了）
    assert pinyin_initials("网络空间安全导论") == "wlkj**aq**dl".replace("*", ""), \
        pinyin_initials("网络空间安全导论")
    # 学期剥离 ⇒ 跨学期稳定
    assert strip_term("程序设计基础2026年秋冬学期") == "程序设计基础"
    assert strip_term("高等数学I(理)2026年秋冬学期") == "高等数学I(理)"
    assert strip_term("26-27-1思想道德与法治") == "思想道德与法治"
    assert strip_term("形势与政策-2026-2027-1") == "形势与政策"
    assert strip_term("网络空间安全导论") == "网络空间安全导论"
    # ⭐ 跨学期**同一个 key**
    assert course_stable_key("程序设计基础2026年秋冬学期") == \
        course_stable_key("程序设计基础2027年秋冬学期")
    assert course_stable_key("程序设计基础2026年秋冬学期") == "cxsjjc", \
        course_stable_key("程序设计基础2026年秋冬学期")
    # 课程别名
    courses = [
        {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse",
         "courseId": "1"},
        {"courseName": "高等数学I(理)2026年秋冬学期", "courseType": "mapCourse",
         "courseId": "2"},
        {"courseName": "26-27-1思想道德与法治", "courseType": "hikeAiCourse",
         "courseId": "3"},
        {"courseName": "国家安全教育", "courseType": "hikeAiCourse",
         "courseId": "4"},
        {"courseName": "网络空间安全导论", "courseType": "hikeAiCourse",
         "courseId": "5"},
        {"courseName": "职业生涯规划", "courseType": "hikeAiCourse",
         "courseId": "6"},
        {"courseName": "26-27（1）思想道德与法治", "courseType": "spocCourse",
         "courseId": "7"},
        {"courseName": "形势与政策-2026-2027-1", "courseType": "spocCourse",
         "courseId": "8"},
    ]
    al = build_course_aliases(courses)
    assert "cxsjjc" in al, al
    assert "sxddyfz" in al, al            # 翻转课那个同名的不应生成
    assert len(al) == 6, al               # 8 门 - 2 门翻转课
    # 模型别名：旧短名必须不变
    codes = ["deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
             "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini", "doubao-seed-evolving",
             "Doubao-Seed-2.1-turbo", "glm-5.3-flash", "glm-5.3", "qwen3.7-max"]
    ma = build_model_aliases(codes)
    assert ma.get("glm") == "glm-5.3", ma
    assert ma.get("qwen") == "qwen3.8-max", ma
    assert ma.get("doubao") == "Doubao-Seed-2.1-pro", ma
    assert len(ma) == len(codes), (len(ma), ma)
    assert len(set(ma.values())) == len(codes), "短名不能撞车"
    # ⚠️ 版本/变体必须分开（踩过：`glm-5.3-flash` 的变体被当成 `5.3-flash`）
    assert _split_model_code("glm-5.3-flash") == ("glm", "5.3", "flash"), \
        _split_model_code("glm-5.3-flash")
    assert _split_model_code("qwen3.8-max") == ("qwen", "3.8", "max"), \
        _split_model_code("qwen3.8-max")
    assert _split_model_code("Doubao-Seed-2.1-pro") == ("doubao", "2.1", "pro"), \
        _split_model_code("Doubao-Seed-2.1-pro")
    assert _split_model_code("deepseek-v4.1-flash") == ("deepseek", "4.1", "flash"), \
        _split_model_code("deepseek-v4.1-flash")
    assert ma.get("glm-flash") == "glm-5.3-flash", ma
    # 优先级挑选
    # ⭐⭐ **断言规则，不断言具体模型名**（2026-12-02 夜：优先级表重排过
    #   ⇒ 写死「glm-5.3」会随表变动而假失败 ⇒ 改为「表里第一个存在的」）
    assert pick_model(codes) == next(c for c in MODEL_PRIORITY if c in codes), \
        pick_model(codes)
    # 优先级表里没有的模型 ⇒ 退回第一个探测到的
    assert pick_model(["brand-new-model"]) == "brand-new-model"
    assert pick_model([]) == ""
    # ── 合并别名表 ──
    comb = build_combined_aliases(courses, codes)
    # ① 课程别名
    assert comb["cxsjjc"] == "程序设计基础2026年秋冬学期", comb.get("cxsjjc")
    # ② 裸模型短名
    assert comb["glm"] == "glm-5.3", comb.get("glm")
    # ③ 组合别名：**只有课代表课**有
    assert comb["wlkj aqdl".replace(" ", "") + "-glm"] == \
        "网络空间安全导论/glm-5.3", comb.get("wlkj" + "aqdl" + "-glm")
    assert "cxsjjc-glm" not in comb, "图谱课不能切模型 ⇒ 不该有组合别名"
    # ④ 翻转课**连课程别名都没有**
    #    ⚠️ 这里我第一次把期望值写错了：`sxddyfz` 是**课代表**那门
    #    「思想道德与法治」的合法别名（该被排除的是**翻转课**的课程全名）。
    assert "26-27（1）思想道德与法治" not in comb.values(), comb
    assert "形势与政策-2026-2027-1" not in comb.values(), comb
    assert comb["sxddyfz"] == "26-27-1思想道德与法治", comb.get("sxddyfz")
    # ⑤ 课程索引与别名表**同源**（不能漂移）
    idx = build_course_index(courses)
    assert idx["网络空间安全导论"] == "wlkj" + "aqdl", idx
    assert set(idx.values()) == set(build_course_aliases(courses).keys())
    # ⑥ 跨学期：换掉学期尾巴 ⇒ **别名不变**
    nxt = [dict(c) for c in courses]
    for c in nxt:
        c["courseName"] = str(c["courseName"]).replace("2026", "2027").replace("26-27", "27-28")
    comb2 = build_combined_aliases(nxt, codes)
    assert "cxsjjc" in comb2, sorted(comb2)[:10]
    # ⭐ 跨学期：**别名不变**，但**目标课程名跟着换**（网关每次都取最新全名）
    assert "程序设计基础" in comb2["cxsjjc"], comb2["cxsjjc"]
    assert comb2["cxsjjc"] != comb["cxsjjc"], "目标名应随学期更新"


if __name__ == "__main__":
    _selftest()
    print("✅ polymas_catalog 自检通过")
    codes = ["deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
             "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini", "doubao-seed-evolving",
             "Doubao-Seed-2.1-turbo", "glm-5.3-flash", "glm-5.3", "qwen3.7-max"]
    print("\n模型短名：")
    for k, v in build_model_aliases(codes).items():
        print(f"  {k:<18} → {v}")
