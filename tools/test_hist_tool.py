#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_hist_tool.py —— POLYMAS_HIST_TOOL_CHARS 的离线判据（不打上游、不碰 8402）。

⭐ 依据：2026-12-06 核到 —— 只有 build.ts 的 toolTail 那一条被截到 MAX_TOOL_RESULT_CHARS，
   历史里的 role=tool 消息是**全量渲染**的（真实 trace 单条 1~7 千字，一轮 8 条）。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。
"""
from __future__ import annotations

import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_hist_tool_probe.mjs")

# ── 硬编码期望（纪律①）──
LONG = "L" * 500
USER_LONG = "U" * 300
SHORT = "SHORT"
CAP = 200
MARK = "…（已截断，原 500 字）"
CALL_SUMMARY = "调用工具 read"

BASE = {
    "POLYMAS_QUEST_REAL_USER": "1",
    "POLYMAS_CONTEXT_HEAD_RATIO": "0.5",
}
ENV_KEY = "POLYMAS_HIST_TOOL_CHARS"

FAILED = []


def render(extra):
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


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:160])
    if not cond:
        FAILED.append(name)


off = render({})
on = render({ENV_KEY: str(CAP)})

print("[1] 缺省关 ⇒ 历史工具结果全量渲染（现状）")
check("1.1 关：500 字工具结果原样出现", LONG in off)
check("1.2 关：没有截断标记", "已截断" not in off)

print("[2] 开 ⇒ 逐条截断")
check("2.1 开：出现截断标记", MARK in on, on[:120])
check("2.2 开：500 字全文不再出现", LONG not in on)
check("2.3 开：保留前 200 字", ("L" * CAP) in on)

print("[3] 开 ⇒ 只动工具结果，别的不动")
check("3.1 开：短工具结果不变", SHORT in on)
check("3.2 开：user 长消息不受影响", USER_LONG in on)
check("3.3 开：助手工具调用摘要仍在", CALL_SUMMARY in on)
check("3.4 开：system 仍在（forwardSystem）", "SYS" in on)

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")