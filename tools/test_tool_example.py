#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_tool_example.py —— POLYMAS_TOOL_EXAMPLE_FAKE 的离线判据（不打上游、不碰 8402）。

⭐ 依据：arXiv:2407.04997 + openclaw-zero-token（★5.2k）的做法 ——
   教学示例用**假工具**（plus_one），避免模型把示例当成真能调的工具。
   我们原来拿 names[0]（真实工具）举例。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。

跑法：python3 tools/test_tool_example.py
"""
from __future__ import annotations

import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_tool_example_probe.mjs")

Q = chr(34)
# ── 硬编码期望（纪律①）──
REAL_LINE = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", " + Q + "tool" + Q + ": "
             + Q + "shell" + Q + ", " + Q + "arguments" + Q + ": {...}}")
FAKE_LINE = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", " + Q + "tool" + Q + ": "
             + Q + "plus_one" + Q + ", " + Q + "arguments" + Q + ": {" + Q + "number" + Q + ": "
             + Q + "5" + Q + "}}")
FAKE_NOTE = "plus_one 只是例子"
PLAIN_WORD = "不调工具 ⇒ **直接写回答正文**。"
LISTING_HEAD = "可用工具："
TOOL_SHELL_LINE = "- shell:"
POINTER = "清单里的真实工具名"

# 生产同款开关（只多一个被测开关）
BASE = {
    "POLYMAS_PLAIN_FINAL": "1",
    "POLYMAS_TOOL_ORDER": "head",
    "POLYMAS_TOOL_WORDING": "plain",
    "POLYMAS_AGENT_TOOL_HINT": "0",
    "POLYMAS_TOOL_FENCE": "0",
}
ENV_KEY = "POLYMAS_TOOL_EXAMPLE_FAKE"

FAILED: list[str] = []


def render(extra: dict) -> str:
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("POLYMAS_"):
            env.pop(k)
    env.update(BASE)
    env.update(extra)
    p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, env=env, timeout=120)
    if p.returncode != 0:
        print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
        sys.exit(3)
    return p.stdout.decode("utf-8", "replace")


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:200])
    if not cond:
        FAILED.append(name)


off = render({})
on = render({ENV_KEY: "1"})

print("[1] 缺省关 ⇒ 与现状逐字一致（真实工具名举例）")
check("1.1 关：示例用真实工具名 shell", REAL_LINE in off, repr(off[:160]))
check("1.2 关：全文没有 plus_one", "plus_one" not in off)

print("[2] 开 ⇒ 示例换成假工具 plus_one")
check("2.1 开：出现假工具示例行", FAKE_LINE in on, repr(on[:200]))
check("2.2 开：写明它不是真实工具", FAKE_NOTE in on)
check("2.3 开：真实工具名示例行消失", REAL_LINE not in on, repr(on[:200]))
check("2.4 开：仍写明不调工具就直接写正文", PLAIN_WORD in on)
check("2.5 开：工具清单仍在", LISTING_HEAD in on and TOOL_SHELL_LINE in on)
check("2.6 开：指向真实清单", POINTER in on)

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")