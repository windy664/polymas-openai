#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_hist_tool.py —— 历史渲染「尊重原生消息」的离线判据（不打上游、不碰 8402）。

⭐ 2026-12-06 用户要求：除了不得不的拍平，**不要静默吞 opencode 的原生消息**。
   原来有四处静默丢弃：
     ① 历史里 assistant 的 tool_calls 参数**无条件**砍到 200 字
        （生产实测 27 条摘要里 22 条是半截 JSON ⇒ 模型看不到自己上一步 edit 的完整参数）
     ② 一条消息里只取前 4 个 tool_calls
     ③ assistant 同时有正文和 tool_calls 时，tool_calls 被丢掉
     ④ 上一步工具返回（toolTail）硬砍 2000 字且**不带标记**
   ⇒ 现在**缺省全部原样**；要截断得显式开开关，且截断必带「已截断，原 N 字」标记。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。
"""
from __future__ import annotations

import json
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
#: toolTail 专用（必须长于 2000，否则「默认砍 2000」的变异测不出来 —— 纪律8 抓到过）
TAIL_LONG = "T" * 3000
TAIL_TRUNC_MARK = "…（已截断，原 3000 字）"
CALL_SUMMARY = "调用工具 read"
#: 与探针里 JSON.stringify 同形状（无空格）—— 独立构造，不引用被测对象
LONG_ARGS = json.dumps({"path": "/a.txt", "content": "A" * 500}, separators=(",", ":"))
ARGS_MARK = "…（已截断，原 %d 字）" % len(LONG_ARGS)
BOTH_CONTENT = "BOTH_CONTENT"
HIST_MARK = "===HISTORY==="
AGENT_MARK = "===AGENT==="
TAIL_MARK = "上一步的工具返回："
TAIL_END = "判断这个结果够不够"


def tail_seg(agent: str) -> str:
    """⇒ agent 提问里「上一步的工具返回：」那一段（去掉紧跟的那一个换行）。"""
    i = agent.find(TAIL_MARK)
    if i < 0:
        return ""
    seg = agent[i + len(TAIL_MARK):]
    if seg.startswith(chr(10)):
        seg = seg[1:]
    j = seg.find(TAIL_END)
    if j >= 0:
        seg = seg[:j]
    # 段尾是 build.ts 拼的换行（\n\n）⇒ 去掉再逐字比
    return seg.rstrip(chr(10))

BASE = {
    "POLYMAS_QUEST_REAL_USER": "1",
    "POLYMAS_CONTEXT_HEAD_RATIO": "0.5",
}
ENV_KEY = "POLYMAS_HIST_TOOL_CHARS"
ENV_ARGS_KEY = "POLYMAS_HIST_CALL_ARGS_CHARS"
ENV_TAIL_KEY = "POLYMAS_TOOL_RESULT_CHARS"

FAILED = []


def render(extra):
    """⇒ (历史渲染, agent 提问)；两个 section 用标记切开。"""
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
    out = p.stdout.decode("utf-8", "replace")
    hist, agent = out.split(AGENT_MARK)
    return hist.split(HIST_MARK)[1], agent


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:160])
    if not cond:
        FAILED.append(name)


off_h, off_a = render({})
on_h, on_a = render({ENV_KEY: str(CAP)})

print("[1] 缺省关 ⇒ 历史工具结果全量渲染（现状）")
check("1.1 关：500 字工具结果原样出现", LONG in off_h)
check("1.2 关：没有截断标记", "已截断" not in off_h)

print("[2] 开 POLYMAS_HIST_TOOL_CHARS ⇒ 逐条截断")
check("2.1 开：出现截断标记", MARK in on_h, on_h[:120])
check("2.2 开：500 字全文不再出现", LONG not in on_h)
check("2.3 开：保留前 200 字", ("L" * CAP) in on_h)

print("[3] 开 ⇒ 只动工具结果，别的不动")
check("3.1 开：短工具结果不变", SHORT in on_h)
check("3.2 开：user 长消息不受影响", USER_LONG in on_h)
check("3.3 开：助手工具调用摘要仍在", CALL_SUMMARY in on_h)
check("3.4 开：system 仍在（forwardSystem）", "SYS" in on_h)

print("[4] ⭐ tool_calls 参数：缺省必须**原样**（2026-12-06 用户要求）")
check("4.1 缺省：完整参数逐字出现", LONG_ARGS in off_h)
check("4.2 缺省：没有参数截断标记", ARGS_MARK not in off_h)

print("[5] ⭐ 开 POLYMAS_HIST_CALL_ARGS_CHARS ⇒ 截断且必带标记")
args_h, _ = render({ENV_ARGS_KEY: str(CAP)})
check("5.1 开：完整参数不再出现", LONG_ARGS not in args_h)
check("5.2 开：出现「已截断，原 N 字」标记", ARGS_MARK in args_h)

print("[6] ⭐ assistant 同时有正文和 tool_calls ⇒ 两样都要给模型")
check("6.1 正文在", BOTH_CONTENT in off_h)
check("6.2 同一条的 tool_calls 也在", ("调用工具 read，参数 " + LONG_ARGS) in off_h)

print("[7] ⭐ 一条消息里 6 个 tool_calls ⇒ 全部渲染（原来只取前 4）")
for i in range(1, 7):
    check("7.%d 第 %d 个调用在" % (i, i), ("echo %d" % i) in off_h)

print("[8] ⭐ 上一步工具返回（toolTail）：缺省必须**原样**")
# ⚠️ 判据打在 **toolTail 段本身**（历史段本来就全量渲染，别拿整段提问去判）
off_tail = tail_seg(off_a)
check("8.1 缺省：tail 段逐字等于 3000 字全文", off_tail == TAIL_LONG, repr(off_tail[:60]))
check("8.2 缺省：tail 段没有截断标记", "已截断" not in off_tail)

print("[9] ⭐ 开 POLYMAS_TOOL_RESULT_CHARS ⇒ 截断且必带标记")
_, tail_a = render({ENV_TAIL_KEY: str(CAP)})
on_tail = tail_seg(tail_a)
check("9.1 开：tail 段逐字等于 前 200 字 + 标记",
      on_tail == ("T" * CAP) + TAIL_TRUNC_MARK, repr(on_tail[:60]))
check("9.2 开：tail 段含「已截断，原 3000 字」标记", TAIL_TRUNC_MARK in on_tail)

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
