#!/usr/bin/env python3
"""tools/gen_reasoning_cases.py —— 生成 tools/fixtures/reasoning_cases.json。

覆盖：strip_reasoning_drafts / sanitize_reasoning / ReasoningGate / tool_calls_of。
⭐ 重点覆盖**跨块**与**astral（emoji）**：这两处是流式闸门最容易漏草稿的地方。
"""
from __future__ import annotations

import io
import json
import os
EMOJI = chr(0x1F600)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "reasoning_cases.json")

cases = []


def add(cid, kind, covers, **kw):
    c = {"id": cid, "kind": kind, "covers": covers}
    c.update(kw)
    cases.append(c)


# ── strip_reasoning_drafts ──
add("strip_empty", "strip", ["strip_empty"], text="")
add("strip_none", "strip", ["strip_none"], text="普通思考，没有草稿")
add("strip_one", "strip", ["strip_one"],
    text="前缀" + chr(123) + chr(34) + "action" + chr(34) + ":" + chr(34) + "final" + chr(34)
    + "," + chr(34) + "content" + chr(34) + ":" + chr(34) + "x" + chr(34) + chr(125) + "后缀")
add("strip_multi", "strip", ["strip_multi"],
    text="a" + chr(123) + chr(34) + "action" + chr(34) + ":" + chr(34) + "final" + chr(34) + chr(125)
    + "b" + chr(123) + chr(34) + "action" + chr(34) + ":" + chr(34) + "tool_call" + chr(34) + chr(125) + "c")
add("strip_broken", "strip", ["strip_broken"],
    text="前缀" + chr(123) + chr(34) + "action" + chr(34) + ":" + chr(34) + "tool_call" + chr(34)
    + "," + chr(34) + "tool" + chr(34) + ":" + chr(34) + "read" + chr(34))
add("strip_astral", "strip", ["strip_astral"],
    text=(EMOJI + EMOJI) + chr(123) + chr(34) + "action" + chr(34) + ":" + chr(34)
    + "final" + chr(34) + "," + chr(34) + "content" + chr(34) + ":" + chr(34) + "x" + chr(34)
    + chr(125) + EMOJI)
add("strip_sq", "strip", ["strip_quote"],
    text="{" + chr(39) + "action" + chr(39) + ": " + chr(39) + "final" + chr(39)
    + ", " + chr(39) + "content" + chr(39) + ": " + chr(39) + "x" + chr(39) + "}")
add("strip_ws", "strip", ["strip_ws"],
    text="{  " + chr(34) + "action" + chr(34) + "  :  " + chr(34) + "tool_call" + chr(34) + "  }")
add("strip_other_action", "strip", ["strip_no_match"],
    text="{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "error" + chr(34) + ","
    + chr(34) + "x" + chr(34) + ":1}")
add("strip_no_key", "strip", ["strip_no_match"],
    text="{" + chr(34) + "tool" + chr(34) + ":" + chr(34) + "read" + chr(34) + "}")

# ── sanitize_reasoning ──
add("san_empty", "sanitize", ["san_empty"], text="")
add("san_plain", "sanitize", ["san_plain"], text="abc")
add("san_cap", "sanitize", ["san_cap"], text="a" * 100, cap=10)
add("san_cap0", "sanitize", ["san_cap_zero"], text="abc", cap=0)
add("san_info", "sanitize", ["san_info"], text="a" * 50, cap=10, want_info=True)
add("san_rstrip", "sanitize", ["san_rstrip"], text="abc   " + chr(10) + chr(10))
add("san_draft_cap", "sanitize", ["san_draft_cap"],
    text="x" * 30 + "{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "final" + chr(34)
    + "," + chr(34) + "content" + chr(34) + ":" + chr(34) + "y" + chr(34) + "}" + "z" * 30, cap=20)
add("san_astral_cap", "sanitize", ["san_astral_cap"], text=EMOJI * 30, cap=5),

# ── ReasoningGate ──
add("gate_basic", "gate", ["gate_basic"], cap=1000, chunks=["a", "b", "c"])
add("gate_long", "gate", ["gate_hold"], cap=1000, chunks=["a" * 50])
add("gate_hold31", "gate", ["gate_hold"], cap=1000, chunks=["x" * 31])
add("gate_hold32", "gate", ["gate_hold"], cap=1000, chunks=["x" * 32])
add("gate_hold33", "gate", ["gate_hold"], cap=1000, chunks=["x" * 33])
add("gate_draft", "gate", ["gate_draft"], cap=1000,
    chunks=["前缀", "{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "final" + chr(34)
            + "," + chr(34) + "content" + chr(34) + ":" + chr(34) + "x" + chr(34) + "}", "后缀"])
add("gate_cross", "gate", ["gate_cross"], cap=1000,
    chunks=["前缀{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "fina",
            "l" + chr(34) + "," + chr(34) + "content" + chr(34) + ":" + chr(34) + "x" + chr(34) + "}后缀"])
add("gate_pending", "gate", ["gate_pending"], cap=1000,
    chunks=["前缀{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "tool_call" + chr(34)])
add("gate_cap", "gate", ["gate_cap"], cap=20, chunks=["a" * 15, "b" * 15, "c" * 15]),
add("gate_after_cut", "gate", ["gate_after_cut"], cap=10, chunks=["a" * 20, "b" * 5]),
add("gate_astral", "gate", ["gate_astral"], cap=1000,
    chunks=[(EMOJI + EMOJI + EMOJI),
            "{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "final" + chr(34) + "}",
            EMOJI])
add("gate_empty", "gate", ["gate_empty"], cap=1000, chunks=["", "a", ""]),
add("gate_total", "gate", ["gate_cutinfo"], cap=5, chunks=["a" * 20], total=999),
#: ⭐ 变异测试抓到的三处盲区（缺了它们，下面三条改动判据一条都抓不到）：
#:  ① cap 触发时 sent 必须 > 0（否则 keep = cap 与 keep = cap - sent 结果相同）
#:  ② pending 分支的 head 必须含 astral（否则 pyLen 与 .length 相同）
#:  ③ hold 放行时 buf 必须含 astral 且超过 32 码点（否则码点切片与码元切片相同）
add("gate_cap_after_send", "gate", ["gate_cap_after_send"], cap=50,
    chunks=["a" * 40, "b" * 40])
add("gate_pending_astral", "gate", ["gate_pending", "gate_astral"], cap=1000,
    chunks=[EMOJI + EMOJI + "{" + chr(34) + "action" + chr(34) + ":" + chr(34) + "tool_call" + chr(34)])
add("gate_hold_astral", "gate", ["gate_hold", "gate_astral"], cap=1000,
    chunks=[EMOJI * 40])

# ── tool_calls_of ──
add("tc_empty", "tool_calls", ["tc_empty"], calls=[], stamp="")
add("tc_one", "tool_calls", ["tc_stamp"], calls=[["read", "{}"]], stamp="123")
add("tc_many", "tool_calls", ["tc_nostamp"],
    calls=[["read", "{}"], ["write", "{" + chr(34) + "a" + chr(34) + ":1}"]], stamp="")
add("tc_astral", "tool_calls", ["tc_astral"],
    calls=[["读文件", "{" + chr(34) + "路径" + chr(34) + ":" + chr(34) + "中文U0001F600" + chr(34) + "}"]],
    stamp="9")

io.open(OUT, "w", encoding="utf-8").write(
    json.dumps({"cases": cases}, ensure_ascii=False, indent=1))
print("生成 %d 条思考链用例 -> %s" % (len(cases), OUT))
