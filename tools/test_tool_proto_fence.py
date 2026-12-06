#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_tool_proto_fence.py —— POLYMAS_TOOL_PROTO_FENCE 的离线判据（不打上游、不碰 8402）。

⭐ 依据：openclaw-zero-token（★5.2k）的做法 —— 输出用带标签的 ```tool_json 围栏，
   比裸 JSON 好认、也好正则；解析侧还要给被 SSE 冲掉的结尾 `}` 补回来。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。

跑法：python3 tools/test_tool_proto_fence.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_proto_fence_probe.mjs")

TICK3 = chr(96) * 3
# ── 硬编码期望（纪律①）──
WANT_FENCE_TAG = TICK3 + "tool_json"
LEGACY_FENCE_TAG = TICK3 + "tool:"
WANT_SHELL = "shell"
WANT_ARG = "date"
WANT_PROSE = "## 结论" + chr(10) + "已经弄好了。"
ENV_KEY = "POLYMAS_TOOL_PROTO_FENCE"

BASE = {
    "POLYMAS_PLAIN_FINAL": "1",
    "POLYMAS_TOOL_ORDER": "head",
    "POLYMAS_TOOL_WORDING": "plain",
    "POLYMAS_AGENT_TOOL_HINT": "0",
    "POLYMAS_TOOL_FENCE": "1",
}

FAILED: list[str] = []


def run(extra: dict) -> dict:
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
    return json.loads(p.stdout.decode("utf-8", "replace"))


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:200])
    if not cond:
        FAILED.append(name)


def first_call(r: dict):
    v = r.get("val")
    if r.get("kind") != "calls" or not v:
        return "", ""
    return v[0][0], v[0][1]


off = run({})
on = run({ENV_KEY: "1"})

print("[1] 缺省关 ⇒ 提示词与解析都还是老样子")
check("1.1 关：提示词里没有 tool_json", WANT_FENCE_TAG not in off["prompt"])
check("1.2 关：围栏答复走通用 JSON 路径（不记 proto_fence）",
      off["fenced"]["kind"] == "calls" and off["fenced"]["diag"].get("proto_fence") is None,
      repr(off["fenced"]["diag"]))
check("1.3 关：裸 JSON 照常派发", first_call(off["bare"])[0] == WANT_SHELL)

print("[2] 开 ⇒ 提示词改教 tool_json 围栏")
check("2.1 开：提示词含 tool_json 围栏标签", WANT_FENCE_TAG in on["prompt"], repr(on["prompt"][:160]))
check("2.2 开：不再教第二套 tool:<名字> 围栏", LEGACY_FENCE_TAG not in on["prompt"])
check("2.3 开：仍写明不调工具就直接写正文", "不调工具 ⇒ **直接写回答正文**" in on["prompt"])

print("[3] 开 ⇒ 解析（客户端可见结果）")
name, args = first_call(on["fenced"])
check("3.1 围栏答复派发", name == WANT_SHELL, repr(on["fenced"]))
check("3.2 参数完整", WANT_ARG in args, repr(args))
check("3.3 记了 proto_fence", on["fenced"]["diag"].get("proto_fence") is True, repr(on["fenced"]["diag"]))
name2, args2 = first_call(on["fenced_trunc"])
check("3.4 被冲掉结尾 } 的围栏也派发（补括号）", name2 == WANT_SHELL, repr(on["fenced_trunc"]))
check("3.5 补括号后参数仍完整", WANT_ARG in args2, repr(args2))
check("3.6 裸 JSON 仍派发", first_call(on["bare"])[0] == WANT_SHELL)
check("3.7 纯散文逐字返回", on["prose"]["kind"] == "text" and on["prose"]["val"] == WANT_PROSE,
      repr(on["prose"]["val"]))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")