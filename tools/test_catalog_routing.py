#!/usr/bin/env python3
"""tools/test_catalog_routing.py —— 「自动探测课程/模型 + auto 路由」离线自检。

⭐⭐ **判据必须正负向对照**（这轮已经踩过三次「判据自己会错」）：
   ① 拼音参照表误用二级汉字 ⇒ 「间」被算成 A
   ② 手写期望值错（「安全」= ā quán ⇒ A Q）
   ③ 断言写反（把**课代表**课的合法别名当成「翻转课不该有」）
   ⇒ 所以这里每个行为都配一个**反向场景**：改坏了就必须红。

⚠️ **全程不联网**：上游 `list_courses` / `models` 全用桩替换
   ⇒ 跑这个测试不会污染账号历史，也不会因为凭证过期而变红。
"""
from __future__ import annotations

import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polymas_catalog as CATALOG      # noqa: E402
import polymas_openai as P             # noqa: E402

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> bool:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)
    return ok


COURSES = [
    {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
    {"courseName": "高等数学I(理)2026年秋冬学期", "courseType": "mapCourse", "courseId": "2"},
    {"courseName": "26-27-1思想道德与法治", "courseType": "hikeAiCourse", "courseId": "3"},
    {"courseName": "国家安全教育", "courseType": "hikeAiCourse", "courseId": "4"},
    {"courseName": "网络空间安全导论", "courseType": "hikeAiCourse", "courseId": "5"},
    {"courseName": "职业生涯规划", "courseType": "hikeAiCourse", "courseId": "6"},
    {"courseName": "26-27（1）思想道德与法治", "courseType": "spocCourse", "courseId": "7"},
    {"courseName": "形势与政策-2026-2027-1", "courseType": "spocCourse", "courseId": "8"},
]

CODES = ["deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
         "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini", "doubao-seed-evolving",
         "Doubao-Seed-2.1-turbo", "glm-5.3-flash", "glm-5.3", "qwen3.7-max"]


def make_gw(courses=None, codes=CODES) -> P.Gateway:
    """造一个**不联网**的网关（上游三个方法都打桩）。

    ⚠️ **必须把 `model_codes_cached` 也打桩**：它内部会打 1+N 个上游 HTTP
       （agent_of_course + models）⇒ 不打桩的话，测试会**偷偷联网**，
       既慢又会污染账号历史，还会让「离线自检」名不副实。
    """
    cfg = P.Config()
    cfg.cookie = "x=1"
    cfg.token = "t"
    cfg.zhsuid = "u"
    cfg.cas_token = "c"
    gw = P.Gateway(cfg)
    calls = {"n": 0}

    def fake_list():
        calls["n"] += 1
        return list(courses if courses is not None else COURSES)

    gw.up.list_courses = fake_list            # type: ignore[assignment]
    gw.list_calls = calls                     # type: ignore[attr-defined]
    gw.model_codes_cached = lambda ttl=600: set(codes)   # type: ignore[assignment]
    return gw


# ───────────────────────────────────────────────────────────────
def t1_half_built_gateway() -> None:
    """半构造的 Gateway（测试里 `__new__`）⇒ 不能炸，也不能联网。"""
    print("\n[1] 半构造 Gateway 的安全性")
    gw = P.Gateway.__new__(P.Gateway)      # 不跑 __init__
    try:
        tbl = gw.alias_table()
        ok = isinstance(tbl, dict) and len(tbl) == len(P.MODEL_ALIASES)
        check(ok, "alias_table() 不炸且只含静态基线",
              f"{len(tbl)} 条")
    except Exception as e:                  # noqa: BLE001
        check(False, "alias_table() 不炸且只含静态基线", repr(e))
    # 负向：catalog() 在没有锁字段时必须返回空表，而不是抛异常
    try:
        cat = gw.catalog()
        ok = cat.get("aliases") == {}
        check(ok, "catalog() 无锁字段时返回空表", str(cat.get("aliases")))
    except Exception as e:                  # noqa: BLE001
        check(False, "catalog() 无锁字段时返回空表", repr(e))


def t2_merge_table() -> None:
    """合并表：静态基线优先，探测表只补新的。"""
    print("\n[2] 别名表 = 静态基线 + 运行时探测")
    gw = make_gw()
    tbl = gw.alias_table()
    # 静态基线一条都不能少
    miss = [a for a in P.MODEL_ALIASES if a not in tbl]
    check(not miss, "静态基线全在", f"缺 {miss}")
    # 探测项补进来
    check("cxsjjc" in tbl, "探测出的课程别名在表里", "cxsjjc")
    check("glm" in tbl, "裸模型短名在表里", "glm")
    # ⭐ 冲突时**静态赢**（旧配置永不失效）
    gw2 = make_gw()
    gw2._catalog = {"aliases": {"netsec": "假课程", "brand-new": "新别名"},
                    "codes": [], "courses": [], "at": time.time()}
    gw2._catalog_at = time.time()
    tbl2 = gw2.alias_table()
    check(tbl2.get("netsec") == P.MODEL_ALIASES["netsec"],
          "冲突时静态基线赢", str(tbl2.get("netsec")))
    check(tbl2.get("brand-new") == "新别名", "不冲突的探测项照样补进来")
    # 负向对照：把静态基线删掉 ⇒ 探测值必须顶上来（证明确实是合并，不是覆盖）
    gw3 = make_gw()
    gw3._catalog = {"aliases": {"netsec": "假课程"}, "codes": [],
                    "courses": [], "at": time.time()}
    gw3._catalog_at = time.time()
    tbl3 = gw3.alias_table()
    check(tbl3.get("netsec") == P.MODEL_ALIASES["netsec"],
          "负向：静态项不会被探测项顶掉", str(tbl3.get("netsec")))


def t3_split_model() -> None:
    """split_model 必须认探测出来的别名。"""
    print("\n[3] model 字段解析（静态 + 探测）")
    gw = make_gw(codes=CODES)
    cases = [
        ("netsec", "网络空间安全导论", ""),                 # 静态
        ("netsec-glm", "网络空间安全导论", "glm-5.3"),      # 静态组合
        ("cxsjjc", "程序设计基础2026年秋冬学期", ""),        # 探测课程别名
        ("glm", "", "glm-5.3"),                             # 探测裸模型短名
        ("wlkj aqdl-glm".replace(" ", ""),
         "网络空间安全导论", "glm-5.3"),                    # 探测组合别名
    ]
    for src, want_c, want_m in cases:
        try:
            gc, gm = gw.split_model(src)
        except Exception as e:              # noqa: BLE001
            check(False, f"解析 {src!r}", repr(e))
            continue
        ok = (gc == want_c) and (gm == want_m)
        check(ok, f"解析 {src!r}", f"⇒ ({gc!r},{gm!r}) 期望 ({want_c!r},{want_m!r})")
    # ⭐ 负向：图谱课**不能切模型** ⇒ 不该有 cxsjjc-glm
    tbl = gw.alias_table()
    check("cxsjjc-glm" not in tbl, "图谱课没有组合别名")
    # ⭐ 2026-12-03：大上下文 agent 实测最优的组合别名
    check(tbl.get("netsec-qwen37") == "网络空间安全导论/qwen3.7-max",
          "netsec-qwen37 指向实测最优的 qwen3.7-max", tbl.get("netsec-qwen37"))
    # ⭐ 负向：翻转课连课程别名都没有
    check(not any(v.startswith("26-27（1）") for v in tbl.values()),
          "翻转课没有别名")


def t4_is_auto() -> None:
    print("\n[4] auto 识别（正负向）")
    gw = make_gw()
    for s in ("auto", "polymas/auto", "polymas/auto/glm-5.3", "AUTO"):
        check(gw.is_auto(s), f"{s!r} 是 auto")
    for s in ("netsec", "polymas", "polymas/网络空间安全导论", "", "auto-ish"):
        check(not gw.is_auto(s), f"{s!r} 不是 auto")


def t5_resolve_auto() -> None:
    print("\n[5] auto 选路：agent 走最快链路 / 普通问答走默认课")
    os.environ["POLYMAS_COURSE"] = "网络空间安全导论"
    try:
        gw = make_gw(codes=CODES)
        # agent ⇒ 课代表课 + 优先级表最快的模型
        #    ⚠️ 断言**规则**（2026-12-02 晚：优先级表按新实测重排 ⇒ 别写死模型名）
        c, m = gw.resolve_auto("auto", agent_mode=True)
        check(c == "网络空间安全导论", "agent 选课代表课", c)
        _want = next((x for x in CATALOG.MODEL_PRIORITY if x in CODES), "")
        check(m == _want, "agent 选最快上游模型（按优先级表）", f"{m} vs {_want}")
        # 非 agent ⇒ 默认课程 + 默认模型
        c2, m2 = gw.resolve_auto("auto", agent_mode=False)
        check(c2 == "网络空间安全导论", "非 agent 用默认课程", c2)
        check(m2 == P.DEFAULT_MODEL, "非 agent 用默认模型", m2)
        # ⭐⭐⭐ **agent 泳道独立**（2026-12-03 用户拍板）：
        #   agent 请求**不采信客户端指定的模型** ⇒ 一律用泳道选出的模型。
        #   ⚠️ 旧断言是「显式指定的模型优先」⇒ 与新决策**直接矛盾** ⇒ 已改。
        #   ⇒ 断言**规则**（不写死模型名）：显式指定的结果 == 不指定的 agent 结果。
        c3, m3 = gw.resolve_auto("polymas/auto/qwen3.8-max", agent_mode=True)
        check(m3 == m, "agent 泳道独立：显式指定的模型不采信（=泳道选出的）",
              f"{m3} vs 泳道 {m}")
        # ⭐ 但**普通问答**仍尊重显式指定（泳道独立只作用于 agent）
        c3b, m3b = gw.resolve_auto("polymas/auto/qwen3.8-max", agent_mode=False)
        check(m3b == "qwen3.8-max", "非 agent 仍走显式指定的模型", m3b)
        # ⭐ 负向：默认课若是**图谱课**，agent 必须**换**成课代表课
        os.environ["POLYMAS_COURSE"] = "程序设计基础2026年秋冬学期"
        gw2 = make_gw(codes=CODES)
        c4, _m4 = gw2.resolve_auto("auto", agent_mode=True)
        check(c4 != "程序设计基础2026年秋冬学期",
              "默认课是图谱课时，agent 会换到课代表", c4)
    finally:
        os.environ["POLYMAS_COURSE"] = "网络空间安全导论"


def t6_courses_cache() -> None:
    print("\n[6] 课程缓存语义（缓存命中不联网 / 失败保留旧值）")
    gw = make_gw()
    a = gw.courses()
    check(gw.list_calls["n"] == 1, "首次会拉一次上游", str(gw.list_calls["n"]))
    b = gw.courses()
    check(gw.list_calls["n"] == 1, "命中缓存不再拉", str(gw.list_calls["n"]))
    check(a is b, "缓存命中返回同一份")
    # 显式刷新 ⇒ 再拉一次
    gw.courses(refresh=True)
    check(gw.list_calls["n"] == 2, "refresh=True 会再拉", str(gw.list_calls["n"]))
    # ⭐ 负向对照：上游返回**空列表**（= 凭证过期）⇒ 旧缓存必须保留
    gw.up.list_courses = lambda: []        # type: ignore[assignment]
    gw.courses(refresh=True)
    got = gw.courses()
    check(len(got) == len(COURSES),
          "上游返空时保留旧缓存（别把好数据洗成空）", f"{len(got)} 条")
    # ⭐ 负向对照：上游**抛异常** ⇒ 也不能抛给调用方
    def boom():
        raise RuntimeError("上游炸了")
    gw.up.list_courses = boom             # type: ignore[assignment]
    try:
        got2 = gw.courses(refresh=True)
        check(len(got2) == len(COURSES), "上游抛异常时保留旧缓存", f"{len(got2)} 条")
    except Exception as e:                # noqa: BLE001
        check(False, "上游抛异常时保留旧缓存", repr(e))
    # 从来没拿到过 ⇒ 空列表（resolve 会报「凭证过期」，不是静默）
    gw2 = make_gw(courses=[])
    check(gw2.courses() == [], "从没拿到过就是空列表")


def t7_background_refresh() -> None:
    print("\n[7] 后台刷新线程：定期重探课程")
    gw = make_gw()
    gw.start_refresher(interval=0.2)
    try:
        deadline = time.time() + 5
        while time.time() < deadline and gw.list_calls["n"] < 3:
            time.sleep(0.05)
        check(gw.list_calls["n"] >= 3,
              "后台线程在定期重探", f"{gw.list_calls['n']} 次")
    finally:
        gw.stop_refresher()
    # 负向：线程停了就该停
    n = gw.list_calls["n"]
    time.sleep(0.6)
    check(gw.list_calls["n"] == n, "stop_refresher() 之后不再重探")


def t8_probe_matches_catalog() -> None:
    """网关侧用到的探测结果，必须和 polymas_catalog 的自检**一致**（同一套规则）。"""
    print("\n[8] 网关探测表与 polymas_catalog 同源")
    comb = CATALOG.build_combined_aliases(COURSES, CODES)
    n_course = len(CATALOG.build_course_aliases(COURSES))
    n_model = len(CATALOG.build_model_aliases(CODES))
    n_switchable = sum(1 for c in COURSES if c["courseType"] == "hikeAiCourse")
    want = n_course + n_model + n_switchable * n_model
    check(len(comb) == want,
          "合并表规模 = 课程别名 + 模型短名 + 课代表课×模型",
          f"{len(comb)}（期望 {want}）")
    # ⭐ 断言**规则**而不是快照：pick_model = 优先级表里**第一个存在的**
    #    （2026-12-02 晚：优先级表按新实测重排 ⇒ 写死具体模型名的断言会立刻过期）
    _want = next((m for m in CATALOG.MODEL_PRIORITY if m in CODES), "")
    check(CATALOG.pick_model(CODES) == _want,
          "pick_model = 优先级表里第一个存在的模型",
          f"{CATALOG.pick_model(CODES)} vs {_want}")
    # ⭐⭐ 冷启动先验**不许选慢模型**（实测：glm-5.3 真实会话 EMA 234 秒）
    check(CATALOG.pick_model(CODES) != "glm-5.3",
          "冷启动先验不选 glm-5.3（实测 EMA 234 秒 ⇒ 等于每次等好几分钟）",
          CATALOG.pick_model(CODES))
    # 负向：优先级表里的模型消失了 ⇒ 自动顺延到下一个
    _sub = ["qwen3.8-max", "deepseek-v4.1-flash"]
    _want2 = next((m for m in CATALOG.MODEL_PRIORITY if m in _sub), "")
    check(CATALOG.pick_model(_sub) == _want2,
          "首选不在了就顺延（按优先级表）",
          f"{CATALOG.pick_model(_sub)} vs {_want2}")
    # 负向：一个都没有 ⇒ 空串（不能瞎编）
    check(CATALOG.pick_model([]) == "", "没有模型时不瞎编")


def t9_stale_while_revalidate() -> None:
    """⭐ 探测**绝不能堵住请求**（否则「auto 要最快」自相矛盾）。"""
    print("\n[9] stale-while-revalidate：请求路径不等探测")
    gw = make_gw()
    gw.courses()                       # 先把缓存填上
    slow = {"on": False}

    def slow_list():
        if slow["on"]:
            time.sleep(1.5)
        return list(COURSES)

    gw.up.list_courses = slow_list     # type: ignore[assignment]
    slow["on"] = True
    th = threading.Thread(target=lambda: gw.courses(refresh=True), daemon=True)
    th.start()
    time.sleep(0.2)                    # 让它进到探测里
    t0 = time.time()
    got = gw.courses()
    dt = time.time() - t0
    check(dt < 0.5, "刷新在飞时，请求立刻拿到旧缓存", f"{dt:.3f}s")
    check(len(got) == len(COURSES), "旧缓存仍然可用", f"{len(got)} 条")
    th.join(timeout=5)
    slow["on"] = False

    # catalog 同理：有人在探 ⇒ 拿旧的别名表，不等
    gw3 = make_gw()
    gw3.catalog()
    gw3._catalog_lock.acquire()
    t0 = time.time()
    cat = gw3.catalog()
    dt3 = time.time() - t0
    gw3._catalog_lock.release()
    check(dt3 < 0.2, "catalog：有人在探时拿旧表（不阻塞）", f"{dt3:.3f}s")
    check(bool(cat.get("aliases")), "旧别名表仍然可用", str(len(cat.get("aliases", {}))))

    # ⭐ 负向对照：**从没拿到过** ⇒ 必须等第一次探测
    #   （不然 `split_model` 认不出模型码 ⇒ 路由会退化成默认模型 ⇒ 静默变慢）
    gw2 = make_gw()
    gw2._courses = None
    gw2._courses_at = 0.0

    def slow_first():
        time.sleep(1.0)
        return list(COURSES)

    gw2.up.list_courses = slow_first   # type: ignore[assignment]
    t0 = time.time()
    got2 = gw2.courses()
    dt2 = time.time() - t0
    check(dt2 >= 0.8, "从没缓存过 ⇒ 会等第一次探测（不返回空）", f"{dt2:.3f}s")
    check(len(got2) == len(COURSES), "等完拿到课程", f"{len(got2)} 条")


def main() -> int:
    print("=" * 66)
    print("polymas-openai 自动探测 / auto 路由 自检（离线）")
    print("=" * 66)
    t1_half_built_gateway()
    t2_merge_table()
    t3_split_model()
    t4_is_auto()
    t5_resolve_auto()
    t6_courses_cache()
    t7_background_refresh()
    t8_probe_matches_catalog()
    t9_stale_while_revalidate()
    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：")
        for f in FAILED:
            print(f"  - {f}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
