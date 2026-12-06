#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_desc_trigger.py —— POLYMAS_DESC_KEEP_TRIGGER 的离线判据（不打上游、不碰 8402）。

⭐ 依据：2026-12-06 full 层真上游冒烟（run 47629567392）抓到 O5/O6/O7 全红 ——
   question 596→71 字、todowrite 512→54 字，压完只剩一句 lead，
   「什么时候该用」整句被砍 ⇒ 模型不会选它们。
   openclaw-zero-token 敢把描述压到 3 个词，是因为它的 6 个工具语义自明；我们的不是。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。
"""
from __future__ import annotations

import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_desc_trigger_probe.mjs")

# ── 硬编码期望（纪律①）──
TODO_TRIGGER = "Use it proactively when a task has 3 or more distinct steps"
QUESTION_TRIGGER = "Clarify ambiguous instructions"
TODO_LEAD = "Create and update a todo list for the current session."

# 压缩预算故意压小 ⇒ 强制走「lead 优先、约束层被砍」那条真实路径
BASE = {
    "POLYMAS_DESC_COMPRESS": "1",
    "POLYMAS_DESC_BUDGET": "300",
    "POLYMAS_PLAIN_FINAL": "1",
    "POLYMAS_TOOL_ORDER": "head",
    "POLYMAS_TOOL_WORDING": "plain",
    "POLYMAS_AGENT_TOOL_HINT": "0",
    "POLYMAS_TOOL_FENCE": "0",
    "POLYMAS_TOOL_PROTO_FENCE": "0",
    "POLYMAS_TOOL_EXAMPLE_FAKE": "0",
}
ENV_KEY = "POLYMAS_DESC_KEEP_TRIGGER"
#: 上限 = 3 个工具 × DESC_MIN_CHARS(220) + 协议文案余量 ⇒ 不是把原文全塞回去
BLOCK_MAX = 1500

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


def line_of(text, tool):
    for ln in text.split("\n"):
        if ln.startswith("- " + tool + ":"):
            return ln
    return ""


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:200])
    if not cond:
        FAILED.append(name)


off = render({})
on = render({ENV_KEY: "1"})

print("[1] 缺省关 ⇒ 压缩后触发条件被砍（这就是 full 冒烟 O5/O6/O7 的现场）")
check("1.1 关：todowrite 行没有触发句", TODO_TRIGGER not in line_of(off, "todowrite"), line_of(off, "todowrite"))
check("1.2 关：question 行没有 Clarify ambiguous instructions", QUESTION_TRIGGER not in line_of(off, "question"), line_of(off, "question"))

print("[2] 开 ⇒ 触发条件补回")
check("2.1 开：todowrite 行有触发句", TODO_TRIGGER in line_of(on, "todowrite"), line_of(on, "todowrite"))
check("2.2 开：question 行有 Clarify ambiguous instructions", QUESTION_TRIGGER in line_of(on, "question"), line_of(on, "question"))

print("[3] 开 ⇒ 不重复、不乱改")
check("3.1 开：todowrite 的 lead 只出现一次", line_of(on, "todowrite").count(TODO_LEAD) == 1, line_of(on, "todowrite"))
check("3.2 开：read（短描述）原样不动", line_of(on, "read") == line_of(off, "read"), line_of(on, "read"))
check("3.3 开：三个工具行都在", all(line_of(on, t) for t in ("todowrite", "question", "read")))

print("[4] 开 ⇒ 总量有上限（不是把原文全塞回去）")
check("4.1 开：协议块总长 < 硬编码上限", len(on) < BLOCK_MAX, "len=" + str(len(on)))
check("4.2 开：比关长（确实补了东西）", len(on) > len(off), "off=" + str(len(off)) + " on=" + str(len(on)))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")