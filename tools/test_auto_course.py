#!/usr/bin/env python3
"""test_auto_course.py —— **auto 的课程选择 / 超时分档 / 熔断判别**的离线自检。

⭐ 全部**离线**：不发上游请求、不写生产 speed.json（POLYMAS_SPEED_FILE 指向临时文件）。

判据：
  ① **auto 必须尊重客户端在 model 串里写的课程**（旧行为：静默丢弃 ⇒
     「自动调度死盯着默认那门课」的真凶）；
  ② 课程**不是模型** ⇒ 不能把「polymas/auto/glm-5.3」当成课程；
  ③ 扁平别名（netsec / netsec-glm）也要能用；
  ④ 读超时**按 prompt 规模**给（大上下文要更长）；
  ⑤ 熔断把「超时」和「连不上」分开（慢 ≠ 挂）。
"""
from __future__ import annotations

import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

# ⚠️ 必须在 import 网关模块**之前**把状态文件指到临时目录
_TMP = tempfile.mkdtemp(prefix="polymas-autocourse-")
os.environ["POLYMAS_SPEED_FILE"] = os.path.join(_TMP, "speed.json")

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


class _FakeGW(P.Gateway):
    """只测解析逻辑 ⇒ 不跑 __init__（不碰网络/凭证）。"""

    def __init__(self, aliases: dict, codes: set, course_models: dict | None = None):
        self._aliases = aliases
        self._codes = codes
        self._course_models = course_models or {}

    def alias_table(self) -> dict:
        return self._aliases

    def _match_model_code(self, s: str) -> str:
        return s if s in self._codes else ""


def main() -> int:
    aliases = {"netsec": "网络空间安全导论",
               "netsec-glm": "网络空间安全导论/glm-5.3",
               "security": "国家安全教育"}
    codes = {"glm-5.3", "deepseek-v4.1-flash", "qwen3.7-max"}
    gw = _FakeGW(aliases, codes)

    # ── ① auto 的课程解析 ──
    check_("auto（无课程）⇒ 空",
           gw._split_course_only("auto") == "",
           gw._split_course_only("auto"))
    check_("polymas/auto ⇒ 空",
           gw._split_course_only("polymas/auto") == "",
           gw._split_course_only("polymas/auto"))
    check_("polymas/auto/国家安全教育 ⇒ 取到课程",
           gw._split_course_only("polymas/auto/国家安全教育") == "国家安全教育",
           gw._split_course_only("polymas/auto/国家安全教育"))
    check_("polymas/auto/国家安全教育/glm-5.3 ⇒ 取到课程（模型段被剥掉）",
           gw._split_course_only("polymas/auto/国家安全教育/glm-5.3") == "国家安全教育",
           gw._split_course_only("polymas/auto/国家安全教育/glm-5.3"))
    check_("polymas/auto/glm-5.3 ⇒ 空（那是模型，不是课程）",
           gw._split_course_only("polymas/auto/glm-5.3") == "",
           gw._split_course_only("polymas/auto/glm-5.3"))
    check_("扁平别名 netsec ⇒ 课程全名",
           gw._split_course_only("polymas/auto/netsec") == "网络空间安全导论",
           gw._split_course_only("polymas/auto/netsec"))
    check_("扁平别名 netsec-glm ⇒ 课程全名",
           gw._split_course_only("polymas/auto/netsec-glm") == "网络空间安全导论",
           gw._split_course_only("polymas/auto/netsec-glm"))
    check_("非 auto 的串也能取课程（兼容旧写法）",
           gw._split_course_only("polymas/国家安全教育/glm-5.3") == "国家安全教育",
           gw._split_course_only("polymas/国家安全教育/glm-5.3"))

    # ── ② 按课过滤候选 ──
    gw2 = _FakeGW(aliases, codes,
                  {"网络空间安全导论": ["glm-5.3"],
                   "国家安全教育": ["deepseek-v4.1-flash"]})
    check_("按课取模型码（精确）",
           gw2._course_model_codes("国家安全教育") == {"deepseek-v4.1-flash"},
           str(gw2._course_model_codes("国家安全教育")))
    check_("按课取模型码（容错：子串）",
           gw2._course_model_codes("国家安全") == {"deepseek-v4.1-flash"},
           str(gw2._course_model_codes("国家安全")))
    check_("没这门课 ⇒ 空（⇒ 调用方回退全局并集）",
           gw2._course_model_codes("不存在的课") == set())

    # ── ③ 超时按规模分档 ──
    cfg = P.Config.__new__(P.Config)
    cfg.timeout = 120
    cfg.timeout_long = 600
    cfg.timeout_long_chars = 60000
    check_("小上下文 ⇒ 120 秒", cfg.timeout_for(1_000) == 120,
           str(cfg.timeout_for(1_000)))
    check_("小上下文（压测规模 6254）⇒ 120 秒",
           cfg.timeout_for(6254) == 120, str(cfg.timeout_for(6254)))
    check_("大上下文（18 万字）⇒ 600 秒",
           cfg.timeout_for(186510) == 600, str(cfg.timeout_for(186510)))
    check_("边界：恰好 6 万字 ⇒ 600 秒",
           cfg.timeout_for(60000) == 600, str(cfg.timeout_for(60000)))

    # ── ④ 熔断：长上下文的「慢」≠ 短上下文的「挂了」──
    #   （传输层都是 socket 读超时 ⇒ 只能靠上下文规模区分）
    gb = P.Gateway.__new__(P.Gateway)
    gb._up_fails = 0
    gb._up_timeouts = 0
    gb._up_fail_at = 0.0
    for _ in range(3):
        gb._breaker_fail(timeout=True, soft=True)     # 长上下文 ⇒ 算「慢」
    check_("长上下文连续 3 次超时 ⇒ **不开闸**（上游慢 ≠ 挂了）",
           not gb._breaker_open(), "up_fails=%s" % gb._up_fails)
    for _ in range(3):
        gb._breaker_fail(timeout=True, soft=False)    # 短上下文 ⇒ 硬失败
    check_("短上下文连续 3 次超时 ⇒ 开闸（多半是挂了）",
           gb._breaker_open(), "")
    gb._breaker_ok()
    check_("成功一次 ⇒ 计数清零（不开闸）", not gb._breaker_open(), "")

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
