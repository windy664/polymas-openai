#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_switches_matrix.py —— 开关「覆盖 + 生效」审计（2026-12-08）。

⭐ 为什么要有：项目里 29 个 env 开关，之前只有一部分被判据碰过；
   用户要求「开关实验对比测试搞上去」⇒ 这份判据做两件事：

   A. **覆盖审计**：switches.ts 里每个开关，必须至少被一个判据/探针提到
      （否则等于「加了开关没人测」，以后改坏也没人知道）。
   B. **生效对比**：提示词层开关 on/off 必须产生**不同**输出
      （值型开关用它的真实取值，如 head/plain，不是 0/1）。

⚠️ 期望值（阈值/白名单）硬编码在本文件；开关清单从源码解析，不手抄。
跑法：python3 tools/test_switches_matrix.py
"""
from __future__ import annotations

import glob
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_family_probe.mjs")

#: 提示词层必须「on/off 输出不同」的开关（其余开关的生效点在运行时，另测）
PROMPT_SWITCHES = [
    "POLYMAS_TOOL_SCAFFOLD", "POLYMAS_TOOL_BLOCK_AT", "POLYMAS_AGENT_SOFT_PROTOCOL",
    "POLYMAS_PLAN_ASK_HINT", "POLYMAS_AGENT_EXTRA_PROMPT", "POLYMAS_TOOL_SCHEMA_RAW",
    "POLYMAS_TOOL_WORDING", "POLYMAS_TOOL_EXAMPLE_FAKE", "POLYMAS_DESC_COMPRESS",
    "POLYMAS_TOOL_ORDER",
]

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail and not cond:
        print("         " + detail[:300])
    if not cond:
        FAILED.append(name)


# ── A. 覆盖审计 ─────────────────────────────────────────────────────────
src = open(os.path.join(REPO, "src", "prompt", "switches.ts"), encoding="utf-8").read()
env2fn: dict[str, set[str]] = {}
for e in re.findall(r'"(POLYMAS_[A-Z0-9_]+)"', src):
    env2fn.setdefault(e, set())
for fn, body in re.findall(r"export function (\w+)\s*\([^)]*\)[^{]*\{(.*?)\n\}", src, re.S):
    for e in re.findall(r'"(POLYMAS_[A-Z0-9_]+)"', body):
        env2fn.setdefault(e, set()).add(fn)

files = glob.glob(os.path.join(REPO, "tools", "test_*.py")) + glob.glob(os.path.join(REPO, "tools", "ts_*probe.mjs"))
SELF = os.path.basename(os.path.abspath(__file__))
# ⚠️ 排除自身：本文件把开关名写在 PROMPT_SWITCHES 里，不排除就是「自证型假绿」
texts = {n: t for n, t in ((os.path.basename(f), open(f, encoding="utf-8").read()) for f in files) if n != SELF}

print("[A] 开关覆盖审计（%d 个开关）" % len(env2fn))
uncovered: list[str] = []
for e in sorted(env2fn):
    fns = env2fn[e]
    hit = [n for n, t in texts.items() if (e in t) or any(fn in t for fn in fns)]
    if not hit:
        uncovered.append(e)
check("A.1 每个开关都至少被一个判据/探针提到", not uncovered, "未覆盖：" + ", ".join(uncovered))

# ── B. 生效对比 ─────────────────────────────────────────────────────────
p = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, timeout=300)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
    sys.exit(3)
R = json.loads(p.stdout.decode("utf-8", "replace"))
arms = R.get("switch_arms") or {}

print("[B] 提示词层开关 on/off 必须不同（%d 个）" % len(PROMPT_SWITCHES))
for k in PROMPT_SWITCHES:
    a = arms.get(k) or {}
    check("B.%s on/off 输出不同" % k.replace("POLYMAS_", ""), bool(a.get("differs")),
          "off=%s on=%s" % (a.get("off_len"), a.get("on_len")))

print()
print("覆盖矩阵（开关 → 判据）：")
for e in sorted(env2fn):
    fns = env2fn[e]
    hit = [n for n, t in texts.items() if (e in t) or any(fn in t for fn in fns)]
    print("  %-34s %s" % (e, ", ".join(sorted(hit)[:3]) or "—"))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
