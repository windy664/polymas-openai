#!/usr/bin/env python3
'''test_desc_budget.py —— 工具描述预算（POLYMAS_DESC_BUDGET）的离线自检（不触网）。

⭐ 为什么要有这条判据（2026-12-04 实测）：
   opencode 把 13 个工具的完整描述（合计 6929 字）发过来，网关按预算压到 4234 字
   ⇒ 砍掉的正好是「什么时候该用」：
     · todowrite 丢「任务有 3 步以上就用」「每次发全量列表（会替换）」
     · shell 丢「后台命令立即返回，完成时会通知你」「OPENCODE_SESSION_ID」
     · subagent 丢「用 sessionID 续聊」
   ⇒ 今天 124 轮里 todowrite / subagent / execute / question 全部 0 次调用。
   预算调到 7000 后这些句子全部回来（描述 6161 字，清单 8610 字，prompt +0.94%）。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块取期望）。
   · 两臂对照：A 臂预算 7000（修复后）必须有这些句子；B 臂预算 4600（修复前）
     必须没有 ⇒ 证明判据能区分两种状态（纪律⑧：判据要能红）。
   · 载荷用固化的真实工具（tools/fixtures/opencode_tools_20261204.json），
     不依赖 trace（trace 只留当天）。

跑法：python3 tools/test_desc_budget.py
'''
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_agent as AGENT  # noqa: E402

FIX = os.path.join(REPO, "tools", "fixtures", "opencode_tools_20261204.json")

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAILED.append(name)


def note(text: str) -> None:
    print("  NOTE " + text)


# ── 硬编码的期望（不从被测模块取）──────────────────────────────────────
MUST_HAVE = [
    "3 or more distinct steps",
    "Send the full list on every call",
    "Skip it for a single simple task",
    "Background commands return immediately",
    "OPENCODE_SESSION_ID",
    "full result is saved to a file",
    "Pass the returned sessionID to continue",
]
BUDGET_NEW = "7000"
BUDGET_OLD = "4600"
DESC_TOTAL_NEW = (6100, 6200)
DESC_TOTAL_OLD = (4150, 4300)
#: ⚠️ 2026-12-05：参数 schema 上限 200 → 400（question/edit/subagent 的 required
#:   原来被切在半路）⇒ 清单**变长** ⇒ 区间上界放宽。
#:   参数是否完整由 tools/test_plan_ask_hint.py 第 [4] 节负责（那里钉死 400 完整 / 200 截断）。
LISTING_NEW = (8500, 8800)
LISTING_OLD = (6600, 6850)
TOOL_COUNT = 13

tools = json.load(open(FIX, encoding="utf-8"))
check("F1 fixture 是 13 个工具", len(tools) == TOOL_COUNT, str(len(tools)))


def render(budget: str):
    os.environ["POLYMAS_DESC_COMPRESS"] = "1"
    os.environ["POLYMAS_DESC_BUDGET"] = budget
    listing = AGENT.tool_instructions(tools)
    descs = AGENT._render_descs(tools)
    return listing, sum(len(d) for _, d, _ in descs)


print("[A] 预算 7000（修复后）⇒ 「什么时候该用」必须全部回来")
listing_new, desc_new = render(BUDGET_NEW)
for s in MUST_HAVE:
    check("A1 含「" + s + "」", s in listing_new)
check("A2 描述合计落在硬编码区间", DESC_TOTAL_NEW[0] <= desc_new <= DESC_TOTAL_NEW[1], str(desc_new))
check("A3 清单总长落在硬编码区间", LISTING_NEW[0] <= len(listing_new) <= LISTING_NEW[1], str(len(listing_new)))
check("A4 shell 的 background 参数还在", chr(34) + "background" + chr(34) in listing_new)
check("A5 子代理名字还在", "Available subagents" in listing_new)

print("[B] 预算 4600（修复前）⇒ 同样的句子必须都不在（证明判据能区分）")
listing_old, desc_old = render(BUDGET_OLD)
for s in MUST_HAVE:
    check("B1 不含「" + s + "」", s not in listing_old)
check("B2 描述合计落在硬编码区间", DESC_TOTAL_OLD[0] <= desc_old <= DESC_TOTAL_OLD[1], str(desc_old))
check("B3 清单总长落在硬编码区间", LISTING_OLD[0] <= len(listing_old) <= LISTING_OLD[1], str(len(listing_old)))
check("B4 shell 的 background 参数也还在（参数表没被压掉）",
      chr(34) + "background" + chr(34) in listing_old)

print("[C] 已知局限（不做断言，只记一笔）")
if "Fast agent specialized for exploring codebases" not in listing_new:
    note("subagent 的 explore / general 用途说明仍然被丢（list_body 是结构性排除，与预算无关）")

print("")
if FAILED:
    print("FAILED: " + ", ".join(FAILED))
    sys.exit(1)
print("ALL OK")
