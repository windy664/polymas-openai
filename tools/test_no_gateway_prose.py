#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_no_gateway_prose.py —— 网关的「账目」不许进客户端对话流（2026-12-06 用户要求）。

⭐ 为什么：网关说明（"[网关] …请重试"）会被 opencode / MCode 当成 assistant 正文存进历史，
   下一轮再喂给模型 ⇒ 污染 agent 上下文。失败必须走**错误通道**，账目只进日志。
⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。

跑法：python3 tools/test_no_gateway_prose.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_no_gateway_prose_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_ERR_FRAME = (
    'data: {"error":{"message":"upstream returned no content",'
    '"type":"upstream_error","code":"empty_answer"}}\n\n'
)
WANT_EMPTY_ON_PREFIX = "empty_answer: 上游未返回任何内容"
WANT_FORBIDDEN_IN_CONTENT = [
    "[网关]", "本轮未完成", "请重试", "这次的工具调用没有执行", "[上游错误]",
]
WANT_PROSE_LEFT = "前言"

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

print("[1] 协议失败：正文里一个字节的网关说明都不许有")
for key in ("unclosed", "unclosed_with_prose"):
    val = r[key].get("val") or ""
    check("1.%s 无任何网关说明" % key,
          all(m not in val for m in WANT_FORBIDDEN_IN_CONTENT), repr(val))
    check("1.%s 残片被剥掉" % key, "rm -rf" not in val, repr(val))
    check("1.%s 仍记 proto_broken（账目进日志）" % key,
          r[key]["diag"].get("proto_broken") is True, repr(r[key]["diag"]))
check("1.unclosed 剥完是空串（一个字节都不许编）",
      (r["unclosed"].get("val") or "").strip() == "", repr(r["unclosed"].get("val")))
check("1.unclosed_with_prose 只剩模型自己写的前言",
      (r["unclosed_with_prose"].get("val") or "").strip() == WANT_PROSE_LEFT,
      repr(r["unclosed_with_prose"].get("val")))

print("[2] 空答复：只判定 + 记日志，不写任何 content")
check("2.1 空 ⇒ 记 empty_answer", r["empty_on"].startswith(WANT_EMPTY_ON_PREFIX), repr(r["empty_on"]))
check("2.2 开关关掉 ⇒ 不触发", r["empty_off"] == "", repr(r["empty_off"]))
check("2.3 有内容 ⇒ 不触发", r["empty_not_triggered"] == "", repr(r["empty_not_triggered"]))

print("[3] 流式失败帧：OpenAI 风格 error 对象，逐字节等于期望")
check("3.1 失败帧逐字节", r["err_frame"] == WANT_ERR_FRAME, repr(r["err_frame"]))

print("[4] src 里不许再有会进对话流的网关散文")
check("4.1 src 里没有 [网关]/本轮未完成/请重试/[上游错误]/这次的工具调用没有执行",
      r["src_marks"] == [], repr(r["src_marks"]))

print()
if FAILED:
    print("FAIL %d 条：%s" % (len(FAILED), FAILED))
    sys.exit(1)
print("全部通过")
