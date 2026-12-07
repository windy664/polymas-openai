#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/check_family_dispatch.py —— 静态闸门：「看模型下菜」必须查表，不许在调用方写字面量。

⭐⭐ 2026-12-07 用户反复强调「看模型下菜」，但实现只做了一半：
   build.ts 里写死 family === "kimi" ⇒ 只给 kimi 开了特例；
   deepseek 出向教的是官方 DSML，历史里却仍是中文散文「调用工具 X，参数 {...}」
   ⇒ 模型同时看到两套示范、历史体量更大 ⇒ 学散文不学信封。
   ⇒ 这道闸门把「不许写字面量」变成 **CI 能红** 的规则，不再靠记性。

规则（只有一条）：
   src/prompt/** 与 src/server/** 里，除 src/prompt/family.ts（映射表本体）之外，
   **不许**出现 family === "<deepseek|kimi|glm|qwen>" 或 family !== "…"。
   要按家族分叉 ⇒ 去 family.ts 加一张表（familySkeleton / histCallFormat / hasNativeHistory）。

⚠️ 判据纪律⑧：本闸门必须能红 —— 把 build.ts 的查表改回 family === "kimi" 必须报错。

跑法：python3 tools/check_family_dispatch.py
"""
from __future__ import annotations

import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOTS = ("src/prompt", "src/server")
#: 映射表本体：字面量只允许出现在这里
ALLOW = {"src/prompt/family.ts"}
FAMILIES = ("deepseek", "kimi", "glm", "qwen")
PAT = re.compile(
    r'\bfamily\s*[!=]==?\s*"(' + "|".join(FAMILIES) + r')"'
)

bad: list[str] = []
scanned = 0
for root in ROOTS:
    absroot = os.path.join(REPO, root)
    for dirpath, _dirnames, filenames in os.walk(absroot):
        for fn in filenames:
            if not fn.endswith(".ts"):
                continue
            path = os.path.join(dirpath, fn)
            rel = os.path.relpath(path, REPO).replace(os.sep, "/")
            if rel in ALLOW:
                continue
            scanned += 1
            with open(path, encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    # 注释里提到旧写法是允许的（这里只抓真实代码行）
                    stripped = line.lstrip()
                    if stripped.startswith("//") or stripped.startswith("*"):
                        continue
                    if PAT.search(line):
                        bad.append("%s:%d  %s" % (rel, i, line.strip()))

print("[家族分支闸门] 扫描 %d 个 .ts（%s，跳过 %s）"
      % (scanned, "、".join(ROOTS), "、".join(sorted(ALLOW))), flush=True)

if bad:
    print("❌ 发现 %d 处按家族写死的字面量比较（必须改成 family.ts 里的查表）：" % len(bad))
    for b in bad:
        print("   " + b)
    print()
    print("   ⇒ 改法：在 src/prompt/family.ts 加/改一张表，调用方只调函数。")
    sys.exit(1)

print("✅ 没有按家族写死的字面量比较（全部走 family.ts 的查表）")
sys.exit(0)
