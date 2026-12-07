#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_out_complete.py —— 上游只发 out_complete（不发增量 ANSWER）时，
**流式**路径不许丢内容。

⭐⭐ 2026-12-07 生产实证（kimi-k3.1-pro）：上游某轮只发了 out_complete 事件，
   里面装着**完整的工具调用**（<tool name="read"> … </tool>），
   但网关流式侧拿到空正文 ⇒ 502「上游未返回任何内容」
   ⇒ 用户明明看到上游调了工具，却只拿到一句「上游未返回任何内容」。

⚠️ 这**不是**家族差异问题：kimi 走 XTML、deepseek 走 DSML，
   两条链路的信封完全不同；这里是**流式路径漏了非流式路径已有的兜底**
   （src/upstream/sse.ts 的 chatOnce：if (!answer) answer = text）。
   ⇒ 判据按「事件序列」驱动，不按家族写死。

⚠️ 期望值全部硬编码在本文件（纪律①）；期望值不引用被测模块的任何常量。
跑法：python3 tools/test_out_complete.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_out_complete_probe.mjs")

# ── 硬编码期望（纪律①）──
#: 上游 out_complete 事件里带的全量工具调用（XTML 形状，kimi 家族）
WANT_TOOL_CALL = (
    '<tool name="read">\n'
    '<arg name="path">/tmp/x.py</arg>\n'
    '<arg name="offset">226</arg>\n'
    '<arg name="limit">40</arg>\n'
    '</tool>'
)
WANT_PATH = "/tmp/x.py"
WANT_OFFSET = "226"
WANT_LIMIT = "40"
WANT_NAME = "read"

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:240])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, timeout=120)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-900:])
    sys.exit(3)
r = json.loads(p.stdout.decode("utf-8", "replace"))

print("[1] 上游只发 out_complete（不带增量 ANSWER）⇒ 流式侧不许丢内容")
oc = r.get("only_out_complete") or {}
check("1.1 派发出 1 个工具调用", (oc.get("n_calls") or 0) == 1, repr(oc))
check("1.2 工具名逐字等于期望", oc.get("name") == WANT_NAME, repr(oc))
args = oc.get("args") or {}
check("1.3 path 参数逐字等于期望", args.get("path") == WANT_PATH, repr(args))
check("1.4 offset 参数逐字等于期望", args.get("offset") == WANT_OFFSET, repr(args))
check("1.5 limit 参数逐字等于期望", args.get("limit") == WANT_LIMIT, repr(args))
check("1.6 不许被判空答复（不许 502）", not oc.get("empty_answer"), repr(oc))
check("1.7 不许被判 proto_broken", not oc.get("proto_broken"), repr(oc))

print("[2] 正常增量路径**不许被这次改动影响**（有 ANSWER 时不许重复用 out_complete）")
mix = r.get("with_incremental") or {}
check("2.1 仍派发 1 个工具调用", (mix.get("n_calls") or 0) == 1, repr(mix))
check("2.2 工具名逐字等于期望", mix.get("name") == WANT_NAME, repr(mix))
check("2.3 正文用增量那份（不是 out_complete 那份）", mix.get("used_out_complete") is False, repr(mix))

print("[3] 真的什么都没有（既无 ANSWER 也无 out_complete）⇒ 仍必须判空（不许假装有内容）")
none = r.get("nothing") or {}
check("3.1 判空（empty_answer）", none.get("empty_answer") is True, repr(none))
check("3.2 没有工具调用", (none.get("n_calls") or 0) == 0, repr(none))

if FAILED:
    print("\n❌ out_complete 兜底判据失败 %d 项：%s" % (len(FAILED), "、".join(FAILED)))
    sys.exit(1)
print("\n✅ out_complete 兜底判据全过")
