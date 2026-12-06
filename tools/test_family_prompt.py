#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_family_prompt.py —— 协议「看模型下菜」的离线判据。

⭐ 覆盖 2026-12-07 上线的家族映射 + 按家族教原生信封：
   · 家族映射**只认有官方依据的型号**（qwen3.7 / Doubao / glm-4.5 / kimi-k2 必须落回 <tool>）；
   · 每个家族教的骨架必须是**它自己的原生信封**，且不许混进 <tool name=…>；
   · 没依据的家族必须逐字退回 <tool> 骨架。
⭐ 2026-12-07 用户拍板回滚：**kimi 不再教 XTML**（见 [5]）—— 教学侧退回 <tool>；
   映射 familyOf 仍是 "kimi"（解析侧四家全认，不受影响）。
⚠️ 期望值全部硬编码在本文件（纪律①）；形状依据写在 src/prompt/family.ts 头部。

跑法：python3 tools/test_family_prompt.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_family_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_MAPPING = {
    "deepseek-v4.1-flash": "deepseek",
    "kimi-k3.1-pro": "kimi",
    "kimi-k2-0905": "",          # ⛔ K2 那套 special token 在 k3 上不存在 ⇒ 不许教
    "glm-5.3": "glm",
    "glm-5.2": "glm",
    "glm-5.3-flash": "glm",
    "glm-4.5": "",               # ⛔ 生产没有 GLM-4.5；依据只覆盖 GLM-5.x
    "qwen3.8-max": "qwen",
    "qwen3.8-flash": "qwen",
    "qwen3.7-max": "",           # ⛔ 没有官方开源仓库 ⇒ 不许教
    "qwen3.7-flash": "",
    "Doubao-Seed-2.1-pro": "",   # ⛔ 没有开源权重 ⇒ 不许教
    "doubao-seed-evolving": "",
    "": "",
}
#: 每个家族骨架里**必须**出现的标记（kimi 已回滚教学 ⇒ 不在这里，见 [5]）
WANT_MARK = {
    "deepseek": ["DSML", "invoke name=", "parameter name=", 'string="true"'],
    "glm": ["<" + "tool_call>", "<arg_key>", "<arg_value>", "</" + "tool_call>"],
    "qwen": ["<" + "tool_call>", "<function=", "<parameter=", "</function>"],
}
#: [4] 公共约束要覆盖的全部家族（含已回滚的 kimi 与默认）
ALL_FAMS = list(WANT_MARK) + ["kimi", ""]
WANT_TOOL_TAG = '<tool name='
WANT_COMMON = ["不用转义", "直接写回答正文"]
#: ⛔ kimi 回滚后，提示词里**绝不许**再出现的原生标记
KIMI_FORBIDDEN = ["<|open|>", "<|sep|>", "<|close|>"]

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:220])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, timeout=120)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
    sys.exit(3)
r = json.loads(p.stdout.decode("utf-8", "replace"))

print("[1] 家族映射：只认有官方依据的型号")
got = r["mapping"]
for model, want in WANT_MAPPING.items():
    check("1.1 %r → %r" % (model, want), got.get(model) == want,
          "实际 %r" % (got.get(model),))
check("1.2 映射表没有多余/缺失的键", set(got) == set(WANT_MAPPING),
      "实际 %r" % (sorted(got),))

print("[2] 各家族教的是它自己的原生信封")
for fam, marks in WANT_MARK.items():
    sk = r["skeletons"].get(fam) or ""
    for mk in marks:
        check("2.1 %s 骨架含 %r" % (fam, mk), mk in sk, repr(sk[:160]))
    check("2.2 %s 骨架里不许混进 <tool name=…>" % fam, WANT_TOOL_TAG not in sk,
          repr(sk[:160]))

print("[3] 没依据的家族逐字退回 <tool> 骨架")
check("3.1 familySkeleton(\"\") 返回 null", r["skeletons"].get("") is None,
      repr(r["skeletons"].get("")))
check("3.2 默认提示词含 <tool name=", WANT_TOOL_TAG in (r["instructions"].get("") or ""),
      repr((r["instructions"].get("") or "")[:160]))
for fam in WANT_MARK:
    ins = r["instructions"].get(fam) or ""
    check("3.3 %s 的完整提示词里没有 <tool name=…" % fam, WANT_TOOL_TAG not in ins,
          repr(ins[:160]))

print("[4] 公共约束不许丢")
for fam in ALL_FAMS:
    ins = r["instructions"].get(fam) or ""
    for common in WANT_COMMON:
        check("4.1 %s 提示词含 %r" % (fam or "(默认)", common), common in ins,
              repr(ins[:160]))

print("[5] kimi 教学已回滚（2026-12-07 用户拍板）：必须退回 <tool>，且不许带原生标记")
check("5.1 familySkeleton(\"kimi\") 返回 null", r["skeletons"].get("kimi") is None,
      repr(r["skeletons"].get("kimi")))
kimi_ins = r["instructions"].get("kimi") or ""
check("5.2 kimi 的完整提示词含 <tool name=", WANT_TOOL_TAG in kimi_ins,
      repr(kimi_ins[:200]))
for bad in KIMI_FORBIDDEN:
    check("5.3 kimi 的完整提示词里没有 %r" % bad, bad not in kimi_ins,
          repr(kimi_ins[:200]))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
