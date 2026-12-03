#!/usr/bin/env python3
"""test_auto_tier.py —— **两条泳道的档位分流**（2026-12-03 用户拍板）的离线自检。

⭐ 判据：
  ① 档位划分正确（max/pro/旗舰 ⇒ 强；flash/mini/evolving/turbo ⇒ 快）；
  ② off 模式 ⇒ **行为与现在一模一样**（普通问答=写死的 DEFAULT_MODEL）；
  ③ quality 模式 ⇒ 只有普通问答被限制在强档；agent 不变；
  ④ split 模式 ⇒ agent 只剩快档、普通问答只剩强档；
  ⑤ 某一档没候选 ⇒ 退回全部候选（不能没模型可用）；
  ⑥ 工具调用率门槛能降级「快但不合规」的模型。
"""
from __future__ import annotations

import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_TMP = tempfile.mkdtemp(prefix="polymas-tier-")
os.environ["POLYMAS_SPEED_FILE"] = os.path.join(_TMP, "speed.json")

import polymas_catalog as CAT  # noqa: E402
import polymas_openai as P  # noqa: E402
import polymas_speed as SPEED  # noqa: E402

CODES = ["deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
         "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini",
         "doubao-seed-evolving", "Doubao-Seed-2.1-turbo",
         "glm-5.3-flash", "glm-5.3", "qwen3.7-max"]
#: ⭐⭐⭐ **2026-12-03 用户给的事实**（曾按名字猜 max/pro ⇒ 被当场纠正）：
#:    「qwen 不是傻模型吗？聪明的是 glm5.3 和 deepseek」
STRONG = {"glm-5.3", "deepseek-v4.1-flash"}
FAST = set(CODES) - STRONG

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


class _FakeGW(P.Gateway):
    def __init__(self):
        self._codes = set(CODES)
        self._course_models = {"网络空间安全导论": list(CODES)}
        self._courses = [{"courseName": "网络空间安全导论",
                          "courseType": "hikeAiCourse"}]

    def alias_table(self):
        return {}

    def _match_model_code(self, s):
        return s if s in self._codes else ""

    def model_codes_cached(self):
        return set(self._codes)

    def _course_model_codes(self, course):
        return set(self._course_models.get(course, []))

    def courses(self):
        return list(self._courses)

    def _default_agent_course(self):
        return "网络空间安全导论"


def main() -> int:
    gw = _FakeGW()

    # ── ① 档位划分（按**用户给的事实**，不是按名字猜）──
    strong, fast = CAT.split_by_tier(CODES)
    check_("聪明档 = glm-5.3 + deepseek（用户事实）",
           set(strong) == STRONG, str(strong))
    check_("其余都算快档（含 qwen 系列）", set(fast) == FAST, str(fast))
    check_("未知模型默认算快档（保守）",
           CAT.model_tier("brand-new-model") == "fast")
    # 档位**文件**可改 ⇒ 不用重启就能换档
    import json as _json
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td2:
        fp = os.path.join(td2, "tiers.json")
        with open(fp, "w", encoding="utf-8") as f:
            _json.dump({"smart": ["qwen3.7-max"], "fast": ["glm-5.3"]}, f)
        os.environ["POLYMAS_TIER_FILE"] = fp
        s2, f2 = CAT.split_by_tier(CODES)
        check_("档位文件生效（smart 换成 qwen3.7-max）",
               s2 == ["qwen3.7-max"], str(s2))
        check_("档位文件生效（glm 被强制快档）",
               "glm-5.3" in f2, str(f2))
        os.environ.pop("POLYMAS_TIER_FILE", None)

    # ── ② off：行为与现在一模一样 ──
    os.environ["POLYMAS_AUTO_TIER"] = "off"
    check_("off ⇒ agent 候选不筛", set(gw._lane_candidates(CODES, True)) == set(CODES))
    check_("off ⇒ 普通问答候选不筛", set(gw._lane_candidates(CODES, False)) == set(CODES))
    _c, _m = gw.resolve_auto("auto", agent_mode=False)
    check_("off ⇒ 普通问答仍是写死的 DEFAULT_MODEL（flash 档）",
           _m == P.DEFAULT_MODEL, _m)

    # ── ③ quality：只改普通问答 ──
    os.environ["POLYMAS_AUTO_TIER"] = "quality"
    check_("quality ⇒ agent 候选不筛",
           set(gw._lane_candidates(CODES, True)) == set(CODES))
    check_("quality ⇒ 普通问答只剩强档",
           set(gw._lane_candidates(CODES, False)) == STRONG)
    _c, _m = gw.resolve_auto("auto", agent_mode=False)
    check_("quality ⇒ 普通问答选到强档模型", _m in STRONG, _m)

    # ── ④ split：两条泳道换过来 ──
    os.environ["POLYMAS_AUTO_TIER"] = "split"
    check_("split ⇒ agent 只剩快档",
           set(gw._lane_candidates(CODES, True)) == FAST)
    check_("split ⇒ 普通问答只剩强档",
           set(gw._lane_candidates(CODES, False)) == STRONG)
    _c, _m = gw.resolve_auto("auto", agent_mode=False)
    check_("split ⇒ 普通问答选到强档模型", _m in STRONG, _m)
    _c2, _m2 = gw.resolve_auto("auto", agent_mode=True)
    check_("split ⇒ agent 选到快档模型", _m2 in FAST, _m2)

    # ── ⑤ 某档没候选 ⇒ 退回全部 ──
    check_("强档一个都没有 ⇒ 退回全部候选",
           set(gw._lane_candidates(["qwen3.8-flash"], agent_mode=False))
           == {"qwen3.8-flash"})
    check_("快档一个都没有 ⇒ 退回全部候选",
           set(gw._lane_candidates(["glm-5.3"], agent_mode=True)) == {"glm-5.3"})

    # ── ⑥ 工具调用率门槛 ──
    with tempfile.TemporaryDirectory() as td:
        reg = SPEED.SpeedRegistry(path=os.path.join(td, "s.json"))
        for _ in range(4):
            reg.record("Doubao-Seed-2.0-mini", 1.9, ok=True, tool_ok=False,
                       prompt_chars=6254)
            reg.record("qwen3.8-flash", 2.7, ok=True, tool_ok=True,
                       prompt_chars=6254)
        ranked = reg.rank(CODES, CAT.MODEL_PRIORITY, prompt_chars=6254)
        check_("没有门槛 ⇒ 最快的 mini 排第一",
               ranked[0] == "Doubao-Seed-2.0-mini", str(ranked[:3]))
        reg.tool_floor = 0.7
        ranked2 = reg.rank(CODES, CAT.MODEL_PRIORITY, prompt_chars=6254)
        check_("门槛 0.7 ⇒ 不合规的 mini 被降级",
               ranked2[0] == "qwen3.8-flash", str(ranked2[:3]))

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
