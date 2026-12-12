#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_env_inventory.py —— POLYMAS_* 读取点清单的判据（波次 1 地基）。

钉住四件事：
  A. **不漂移**：tools/fixtures/env_inventory.json 必须与当前源码一致
     （改了读取点却忘了重跑生成器 ⇒ 红，别让清单变成过期文档）。
  B. **面没变**：变量数必须正好 69。数字是**独立硬编码**的（来自 docs 的盘点结论），
     不是从 JSON 里读的 —— 否则清单少一个变量它也「一致」。
  C. **没有死变量**：只有声明、没有任何读取点的变量必须在白名单里。
     白名单是硬编码的：那 8 个是「登记成常量、由别处按常量名读」的已知情况；
     新加一个没人读的变量 ⇒ 红（要么接上读点，要么显式加白名单）。
  D. **分类干净**：每处引用都有明确读法（other 必须为 0），否则生成器的规则该补。

⭐ 变异可红：往 src/ 里加一行假读取 ⇒ B/C 红；删一条读取 ⇒ A 红。已实测。
跑法：python3 tools/test_env_inventory.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GEN = os.path.join(REPO, "tools", "gen_env_inventory.py")
FIXTURE = os.path.join(REPO, "tools", "fixtures", "env_inventory.json")

#: ⭐ 独立硬编码的期望值（不从被测清单里取）
EXPECTED_VARS = 69
#: 只有声明、没有直接读取点的已知变量（登记成常量，别处按常量名读）
DECL_ONLY_OK = {
    "POLYMAS_DUMP_FILE",
    "POLYMAS_DUMP_MAX_BYTES",
    "POLYMAS_DUMP_RESPONSE",
    "POLYMAS_LOG_CONTENT",
    "POLYMAS_REQLOG_FULL",
    "POLYMAS_SPEED_FILE",
    "POLYMAS_SYSTEM_PROMPT",
    "POLYMAS_TIER_FILE",
}

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail and not cond:
        print("         " + detail[:600])
    if not cond:
        FAILED.append(name)


print("[A] 清单与源码是否漂移")
p = subprocess.run([sys.executable, GEN, "--check"], capture_output=True, text=True, timeout=120)
check("A.1 gen_env_inventory.py --check 通过", p.returncode == 0,
      (p.stdout + p.stderr).strip()[-400:])

print("[B] 变量面")
with open(FIXTURE, encoding="utf-8") as f:
    data = json.load(f)
vars_ = data.get("vars") or []
names = [v["name"] for v in vars_]
check("B.1 变量数 == %d" % EXPECTED_VARS, len(names) == EXPECTED_VARS,
      "实得 %d：多/少了 %s" % (len(names), sorted(set(names) ^ DECL_ONLY_OK)[:5]))
check("B.2 变量名不重复", len(names) == len(set(names)))
check("B.3 每个变量都有读取点", all(v.get("sites") for v in vars_))
bad_name = [n for n in names if not n.startswith("POLYMAS_") or not n[8:].replace("_", "").isalnum()]
check("B.4 变量名格式 POLYMAS_[A-Z0-9_]+（全大写）",
      not bad_name and all(n == n.upper() for n in names), "异常：%s" % bad_name[:5])

print("[C] 死变量（只有声明、没人读）")
decl_only = {v["name"] for v in vars_ if v.get("read_sites", 0) == 0}
unknown = decl_only - DECL_ONLY_OK
check("C.1 没有白名单之外的死变量", not unknown, "未登记：%s" % sorted(unknown))
stale = DECL_ONLY_OK - decl_only
check("C.2 白名单没有过期项（这些变量现在真的没人读）", not stale,
      "白名单里这些已经有读取点了，该从白名单删掉：%s" % sorted(stale))

print("[D] 读法分类")
others = [(v["name"], s["file"], s["line"], s["code"]) for v in vars_ for s in v["sites"] if s["kind"] == "other"]
check("D.1 没有 other 分类（每处引用都能说清读法）", not others,
      "; ".join("%s %s:%s %s" % o[:3] + (o[3],) for o in others[:3]))
missing_file = [s["file"] for v in vars_ for s in v["sites"] if not os.path.exists(os.path.join(REPO, s["file"]))]
check("D.2 清单里的文件都存在", not missing_file, "缺：%s" % sorted(set(missing_file))[:5])

kinds: dict[str, int] = {}
for v in vars_:
    for k in v["kinds"]:
        kinds[k] = kinds.get(k, 0) + 1
print()
print("读法分布（变量数）：" + " · ".join("%s=%d" % (k, n) for k, n in sorted(kinds.items())))
print("变量数 %d · 引用处 %d" % (len(names), data["meta"]["count_sites"]))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
