#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_calls_keep_text.py —— 有工具调用时，模型写的块外正文**不许被网关吞掉**（2026-12-07 用户发现）。

⭐ 事故：原来只要解析出工具调用就设 content=null ⇒ 模型写的结论/分析整个丢掉
   （实测近 6 小时 42 条请求共丢 126081 字，最大一条 9.4 万字）
   ⇒ opencode 历史里没有「我已经给过结论」⇒ 下一轮它继续跑，永远停不下来。
⭐ 判据纪律①：期望值全部硬编码；纪律⑧：写完必须做变异测试。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_calls_text_probe.mjs")

# ── ⭐ 硬编码期望 ──
WANT = {
    "只有块": {"kind": "calls", "n_calls": 1, "answer_text": "", "broken": False},
    "正文 + 块": {"kind": "calls", "n_calls": 1, "answer_text": "结论：已经搞定了。", "broken": False},
    "正文 + 两个块": {"kind": "calls", "n_calls": 2, "answer_text": "先说结论：A 和 B。", "broken": False},
    "块 + 尾随正文": {"kind": "calls", "n_calls": 1, "answer_text": "补充一句：文件已读。", "broken": False},
    "纯正文": {"kind": "text", "n_calls": 0, "answer_text": None, "broken": False},
    "坏块（拒派）": {"kind": "text", "n_calls": 0, "answer_text": None, "broken": True},
    "原生信封 + 正文": {"kind": "calls", "n_calls": 1, "answer_text": "这是结论。", "broken": False},
}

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
        rows = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("💥 探针输出不是 JSON：\n%s" % out[-1200:])
        return 3

    print("[1] 块外正文必须留下（diag.answer_text）", flush=True)
    for row in rows:
        want = WANT.get(row["label"])
        if want is None:
            check(False, "未知用例 %r" % (row["label"],))
            continue
        got = {
            "kind": row["kind"], "n_calls": row["n_calls"],
            "answer_text": row["answer_text"], "broken": row["broken"],
        }
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    print()
    if fails:
        print("❌ 正文保留判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 正文保留判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
