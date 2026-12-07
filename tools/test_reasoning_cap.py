#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_reasoning_cap.py —— 上游思考**缺省不截断**（2026-12-07 用户要求）。

⭐ 背景：协议早已不逼 JSON（现在是 <tool> 标签 + 自由文本参数），当年「雷霆大思考」
   是逼 JSON 造成的 JSON 内耗，不是思考本身太长 ⇒ 缺省不再封顶。
⭐ 回滚开关：POLYMAS_MAX_REASONING_CHARS（码点）；0 / 不设 = 不截断。
⭐ 判据纪律①：期望值全部硬编码；纪律⑧：写完必须做变异测试。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_reasoning_cap_probe.mjs")

LONG = 60000
WANT_DEFAULT_CAP = 0
WANT_SANITIZE_LEN = LONG
WANT_SANITIZE_CUT = False
WANT_SANITIZE_CAP = 0
WANT_GATE_SENT = LONG
WANT_GATE_CUT = False
WANT_GATE_TOTAL = LONG
WANT_DRAFT_N = 1
WANT_DRAFT_MARK = "（此处是上游的 JSON 草稿，已隐藏）"
WANT_DRAFT_KEEPS = "先想一下"
WANT_DRAFT_NO_TOOL = "<tool name="
WANT_EXPLICIT_LEN = 100
WANT_EXPLICIT_CUT = True
WANT_EXPLICIT_CAP = 100
WANT_GATE_EXPLICIT_SENT = 100
WANT_ENV_CAP = 40000
WANT_ENV_LEN = 40000
WANT_ENV_CUT = True
WANT_ENV_BAD = 0

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, timeout=120)
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        print("💥 探针没跑完（退出码 %s）：\n%s" % (proc.returncode, err[-1200:]))
        return 3
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("💥 探针输出不是 JSON：\n%s" % out[-1200:])
        return 3

    print("[1] 缺省：不截断", flush=True)
    check(r.get("default_cap") == WANT_DEFAULT_CAP,
          "maxReasoningChars() 缺省 == %d（不封顶）" % WANT_DEFAULT_CAP,
          "实际 %r" % (r.get("default_cap"),))
    sd = r.get("sanitize_default") or {}
    check(sd.get("len") == WANT_SANITIZE_LEN,
          "sanitizeReasoning(6 万字) 输出 == %d 字（原样）" % WANT_SANITIZE_LEN,
          "实际 %r" % (sd.get("len"),))
    si = sd.get("info") or {}
    check(si.get("cut") is WANT_SANITIZE_CUT and si.get("cap") == WANT_SANITIZE_CAP,
          "info.cut == %r 且 info.cap == %d" % (WANT_SANITIZE_CUT, WANT_SANITIZE_CAP),
          "实际 %r" % (si,))
    gd = r.get("gate_default") or {}
    check(gd.get("sent_len") == WANT_GATE_SENT,
          "ReasoningGate 流式累计转发 == %d 字" % WANT_GATE_SENT,
          "实际 %r" % (gd.get("sent_len"),))
    check(gd.get("cut") is WANT_GATE_CUT,
          "gate.cut == %r" % WANT_GATE_CUT, "实际 %r" % (gd.get("cut"),))

    print("[2] 草稿块仍被挖掉（只挖草稿，不是截断）", flush=True)
    dr = r.get("draft") or {}
    st = dr.get("strip") or {}
    check(st.get("n") == WANT_DRAFT_N, "挖掉 %d 个草稿块" % WANT_DRAFT_N, "实际 %r" % (st.get("n"),))
    sout = str(st.get("out") or "")
    check(WANT_DRAFT_MARK in sout, "留了缺口标记 %r" % WANT_DRAFT_MARK)
    check(WANT_DRAFT_KEEPS in sout, "草稿外的正文 %r 保留" % WANT_DRAFT_KEEPS)
    check(WANT_DRAFT_NO_TOOL not in sout, "草稿里的 <tool> 不再出现在思考里")
    dgate = dr.get("gate") or {}
    check(dgate.get("cut") is False and int(dgate.get("drafts") or 0) == WANT_DRAFT_N,
          "流式闸门同样只挖草稿、不封顶",
          "实际 %r" % (dgate,))

    print("[3] 显式传 cap 仍生效（老调用方不被破坏）", flush=True)
    se = r.get("sanitize_explicit") or {}
    check(se.get("len") == WANT_EXPLICIT_LEN, "sanitizeReasoning(cap=100) → %d 字" % WANT_EXPLICIT_LEN,
          "实际 %r" % (se.get("len"),))
    sei = se.get("info") or {}
    check(sei.get("cut") is WANT_EXPLICIT_CUT and sei.get("cap") == WANT_EXPLICIT_CAP,
          "info.cut == %r 且 info.cap == %d" % (WANT_EXPLICIT_CUT, WANT_EXPLICIT_CAP),
          "实际 %r" % (sei,))
    ge = r.get("gate_explicit") or {}
    check(ge.get("sent_len") == WANT_GATE_EXPLICIT_SENT and ge.get("cut") is True,
          "ReasoningGate(cap=100) → 转发 %d 字且 cut=True" % WANT_GATE_EXPLICIT_SENT,
          "实际 %r" % (ge,))

    print("[4] 回滚开关 POLYMAS_MAX_REASONING_CHARS", flush=True)
    check(r.get("env_cap") == WANT_ENV_CAP, "env=40000 → cap == %d" % WANT_ENV_CAP,
          "实际 %r" % (r.get("env_cap"),))
    sv = r.get("sanitize_env") or {}
    check(sv.get("len") == WANT_ENV_LEN and (sv.get("info") or {}).get("cut") is WANT_ENV_CUT,
          "env=40000 ⇒ 恢复截断到 %d 字" % WANT_ENV_LEN, "实际 %r" % (sv,))
    gv = r.get("gate_env") or {}
    check(gv.get("sent_len") == WANT_ENV_LEN and gv.get("cut") is True,
          "流式同样恢复截断到 %d 字" % WANT_ENV_LEN, "实际 %r" % (gv,))
    check(r.get("env_bad") == WANT_ENV_BAD, "env 非法值 ⇒ %d（不截断，不许抛）" % WANT_ENV_BAD,
          "实际 %r" % (r.get("env_bad"),))

    print()
    if fails:
        print("❌ 思考封顶判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 思考封顶判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
