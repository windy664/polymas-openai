#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_trace_proto.py —— 真实 trace 语料的协议回归（2026-12-08）。

⭐ 为什么要有：手写夹具只能覆盖「我想到的形态」，而生产上的畸形是无限的。
   这份判据拿 **298 条真实上游答复**（tools/fixtures/trace_proto_cases.json，已脱敏）
   跑一遍，断言三条**用户可见结果**层面的不变量：

   A. 有调用意图 ⇒ 不许静默（必须派发，或明确判坏）
   B. 返回给客户端的正文里 ⇒ 不许残留标签残片
   C. 派发了调用 ⇒ 块外正文不许丢

⚠️ 期望值（阈值）硬编码在本文件；语料本身是输入，不是期望。
跑法：python3 tools/test_trace_proto.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_trace_proto_probe.mjs")

#: 语料下限（防 fixture 被误删/误清空导致「假绿」）
MIN_CASES = 290
#: 派发率下限（防解析能力整体退化；当前实测约 0.82，留 12 个点余量）
MIN_DISPATCH = 0.70

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail and not cond:
        print("         " + detail[:300])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, timeout=600)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
    sys.exit(3)
R = json.loads(p.stdout.decode("utf-8", "replace"))
items = R.get("items") or []

print("[0] 语料规模")
check("0.1 语料条数 >= %d" % MIN_CASES, len(items) >= MIN_CASES, "实际 %d" % len(items))

silent = [x for x in items if x.get("trace_tag") and x.get("kind") != "calls" and not x.get("broken")]
leak = [x for x in items if (x.get("leaked") or 0) > 0]
headlost = [x for x in items if x.get("kind") == "calls" and (x.get("head_len") or 0) >= 30 and not (x.get("out_len") or 0)]

print("[1] A：有调用意图 ⇒ 不许静默")
check("1.1 违规 = 0", not silent, "；".join("%s(%s)" % (x["sha"][:8], x.get("trace_tag")) for x in silent[:5]))

print("[2] B：正文里不许残留标签残片")
check("2.1 违规 = 0", not leak, "；".join("%s(leak=%d)" % (x["sha"][:8], x["leaked"]) for x in leak[:5]))

print("[3] C：派发时块外正文不许丢")
check("3.1 违规 = 0", not headlost, "；".join(x["sha"][:8] for x in headlost[:5]))

calls = [x for x in items if x.get("kind") == "calls"]
ratio = len(calls) / max(1, len(items))
print("[4] 派发率（防解析能力整体退化）")
check("4.1 派发率 >= %.2f" % MIN_DISPATCH, ratio >= MIN_DISPATCH, "实际 %.3f（%d/%d）" % (ratio, len(calls), len(items)))

print("[5] 无重复调用（同名同参只允许一份）")
dup = []
for x in items:
    names = x.get("names") or []
    if len(names) != len(set(names)):
        dup.append(x["sha"][:8])
check("5.1 违规 = 0", not dup, "；".join(dup[:5]))

print()
print("按形态统计（信息性）：")
from collections import defaultdict
g = defaultdict(lambda: [0, 0, 0])
for x in items:
    s = g[x.get("family") or "?"]
    s[0] += 1
    if x.get("kind") == "calls": s[1] += 1
    if x.get("broken"): s[2] += 1
for k in sorted(g, key=lambda k: -g[k][0]):
    n, c, b = g[k]
    print("  %-12s n=%-4d 派发=%-4d 判坏=%-4d" % (k, n, c, b))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
