#!/usr/bin/env python3
"""test_map_path.py —— 图谱课（mapCourse）路径的**离线**回归自检。

⭐ 为什么单独有一个（2026-12-01 抓出来的真 bug）：
   `_ask_map()` 里一行 `{"course": course, "model": model}` 引用了
   该函数**没有**的两个形参 ⇒ 上游给出**好答案**时 NameError
   ⇒ **图谱课非流式路径 100% 失效**。

   ⭐ 这个 bug 阴险在哪：
     · 上游**报错**走 except 分支（不经过那行）⇒ 看着像"上游崩了"；
     · 上游**正常**才触发 ⇒ 「一切正常时反而挂」。
   ⇒ 串行跑测**测不出来**（当时恰好所有用例都在上游报错那一支）。

   所以这里用**打桩的上游**跑一遍图谱课路径：
   上游返回**好答案** ⇒ 必须正常返回，不能抛异常。

跑法：
    python3 tools/test_map_path.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _fake_target() -> dict:
    return {"kind": "mapCourse", "courseId": "1", "courseName": "程序设计基础",
            "mapUid": "2039169827987841024", "scMapUid": "2116067647779602432"}


def test_map_nonstream_returns_good_answer() -> None:
    """上游给**好答案** ⇒ 图谱课非流式必须正常返回（这正是踩坑的触发条件）。"""
    print("\n[1] 图谱课非流式：上游给好答案 ⇒ 不许抛异常")
    cfg = P.Config()
    cfg.cookie = "x=1"
    cfg.token = "t"
    cfg.zhsuid = "u"
    cfg.cas_token = "c"
    gw = P.Gateway(cfg)

    calls: list[str] = []

    def fake_chat(map_uid, sc_map_uid, question, *a, **kw):
        calls.append(question)
        return ("《程序设计基础》里循环结构的三个关键字是 for、while、do-while。",
                "conv-1", ["message"])

    real_chat = P.MapCourse.chat
    P.MapCourse.chat = fake_chat
    real_resolve = P.Gateway.resolve
    P.Gateway.resolve = lambda self, course: _fake_target()
    try:
        answer, reasoning = gw.ask("程序设计基础", "循环怎么写？")
        check("没抛异常", True)
        check("答案原样返回", "for" in answer, f"answer={answer[:40]!r}")
        check("确实调到了上游", len(calls) == 1, f"calls={calls}")
    except Exception as e:  # noqa: BLE001
        check("没抛异常", False, f"{type(e).__name__}: {e}")
    finally:
        P.MapCourse.chat = real_chat
        P.Gateway.resolve = real_resolve


def test_map_nonstream_bad_answer_retries() -> None:
    """上游给**坏答案** ⇒ 走重试分支，也不能抛 NameError。"""
    print("\n[2] 图谱课非流式：上游给坏答案 ⇒ 走重试分支，也不许 NameError")
    cfg = P.Config()
    cfg.cookie = "x=1"
    cfg.token = "t"
    cfg.zhsuid = "u"
    cfg.cas_token = "c"
    gw = P.Gateway(cfg)

    n = {"i": 0}

    def fake_chat(map_uid, sc_map_uid, question, *a, **kw):
        n["i"] += 1
        if n["i"] == 1:
            return ("", "c", [])           # 空答案 ⇒ 坏
        return ("正常的课程回答：递归的三要素是基例、递推式、终止条件。", "c", ["message"])

    real_chat = P.MapCourse.chat
    P.MapCourse.chat = fake_chat
    real_resolve = P.Gateway.resolve
    P.Gateway.resolve = lambda self, course: _fake_target()
    try:
        answer, _ = gw.ask("程序设计基础", "什么是递归？")
        check("没抛异常", True)
        check("重试后拿到好答案", "递归" in answer, f"answer={answer[:40]!r}")
        check("确实重试了一次", n["i"] == 2, f"calls={n['i']}")
    except Exception as e:  # noqa: BLE001
        check("没抛异常", False, f"{type(e).__name__}: {e}")
    finally:
        P.MapCourse.chat = real_chat
        P.Gateway.resolve = real_resolve


def test_no_undefined_names_in_source() -> None:
    """静态兜底：整个模块不许有「用了不存在的变量」。"""
    print("\n[3] 静态：模块内无未定义名")
    import subprocess
    r = subprocess.run([sys.executable,
                        os.path.join(REPO, "tools", "check_undefined_names.py"),
                        os.path.join(REPO, "polymas_openai.py")],
                       capture_output=True, text=True)
    check("check_undefined_names 通过", r.returncode == 0,
          (r.stdout or r.stderr).strip().splitlines()[-1] if r.stdout else "")


def main() -> int:
    print("=" * 60)
    print("polymas-openai 图谱课路径回归自检")
    print("=" * 60)
    test_map_nonstream_returns_good_answer()
    test_map_nonstream_bad_answer_retries()
    test_no_undefined_names_in_source()
    print("\n" + "=" * 60)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
