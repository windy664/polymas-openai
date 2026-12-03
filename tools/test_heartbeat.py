#!/usr/bin/env python3
"""test_heartbeat.py —— **静默期心跳**的离线自检。

⭐ 判据：
  ① 关闭（interval<=0）⇒ **完全不改变**原迭代行为（逐字一致）；
  ② 开启 ⇒ 上游长时间不产出时，**心跳会被触发**（客户端的读计时器别到点）；
  ③ 上游异常要**原样传出去**（不能被心跳吞掉）；
  ④ 心跳只在**静默**时发（上游正常产出时不乱发）。
"""
from __future__ import annotations

import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    # ── ① 关闭 ⇒ 行为逐字不变 ──
    def g():
        yield "a"
        yield "b"

    seen = []
    for x in P._with_heartbeat(g(), lambda: seen.append(1), 0):
        seen.append(x)
    check_("关闭时 ⇒ 原样迭代（不插心跳）",
           seen == ["a", "b"], str(seen))

    # ── ② 静默期 ⇒ 心跳被触发 ──
    beats = []

    def slow():
        yield "first"
        time.sleep(1.2)          # 静默 1.2 秒
        yield "second"

    t0 = time.time()
    out = []
    for x in P._with_heartbeat(slow(), lambda: beats.append(time.time() - t0), 0.5):
        out.append(x)
    check_("静默期 ⇒ 心跳被触发", len(beats) >= 1, str(beats))
    check_("数据一个不少", out == ["first", "second"], str(out))

    # ── ③ 上游异常原样传出去 ──
    def boom():
        yield "x"
        raise RuntimeError("上游炸了")

    got = None
    try:
        for _ in P._with_heartbeat(boom(), lambda: None, 0.5):
            pass
    except Exception as e:
        got = e
    check_("上游异常原样传出去", isinstance(got, RuntimeError)
           and str(got) == "上游炸了", repr(got))

    # ── ④ 正常快速产出 ⇒ 不乱发心跳 ──
    beats2 = []

    def fast():
        for i in range(5):
            yield i

    for _ in P._with_heartbeat(fast(), lambda: beats2.append(1), 5.0):
        pass
    check_("上游连续产出 ⇒ 不发心跳（不刷屏）",
           len(beats2) == 0, str(beats2))

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
