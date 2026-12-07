#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ab_kimi_mix.py —— kimi 原生历史 A/B 的**混写率**统计（只读，2026-12-07）。

⭐ 为什么单独一个脚本：请求日志里**没有**「模型混写协议」这个字段
   （混写被 tags.ts 救回来之后，proto_broken 仍是 0）⇒ 只能从 trace 里
   **上游答复原文**数外来协议标记。
⭐ 配对方式（已在生产数据上验证逐条精确对上）：
   requests.jsonl 的 prompt_chars  ==  trace 里 kind=question 的 len；
   再取该 question 之后、该请求结束之前的第一条 kind=answer。
⭐ 只读 ~/.local/share/polymas-openai/{requests.jsonl,trace/upstream.jsonl*}，不写任何文件。

用法：
    python3 tools/ab_kimi_mix.py --since 1796603143
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

HOME_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")
TRACE_GLOB = os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl*")

#: 外来协议标记（都不是我们教的 <tool>/<arg>，也不是 kimi 官方的）
FOREIGN_MARKERS = {
    "</parameter>": "Qwen 参数收尾",
    "</invoke>": "DSML 调用收尾",
    "</function>": "Qwen 函数收尾",
    "tool_call>": "GLM/Qwen <tool_call> 外壳",
    "<argument key": "XTML 味参数（外来）",
    "DSML": "DeepSeek DSML",
}
#: kimi 官方 XTML 标记（模型自己吐原生信封 —— 与「混写」分开统计）
NATIVE_MARKERS = {
    "<|open|>": "XTML 开标签",
    "<|sep|>": "XTML 分隔符",
    "|sep|>": "XTML 分隔符（写残）",
}


def load_log(since: float) -> list[dict]:
    rows: list[dict] = []
    if not os.path.exists(HOME_LOG):
        return rows
    with open(HOME_LOG, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("kimi_hist") not in ("a", "b"):
                continue
            if d.get("proto_family") != "kimi":
                continue
            if since and float(d.get("ts") or 0) < since:
                continue
            rows.append(d)
    rows.sort(key=lambda r: float(r.get("ts") or 0))
    return rows


def load_trace(since: float) -> tuple[list[dict], list[dict]]:
    qs: list[dict] = []
    ans: list[dict] = []
    for f in sorted(glob.glob(TRACE_GLOB)):
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if since and float(d.get("ts") or 0) < since - 600:
                    continue
                if d.get("kind") == "question":
                    qs.append(d)
                elif d.get("kind") == "answer":
                    ans.append(d)
    qs.sort(key=lambda r: float(r.get("ts") or 0))
    ans.sort(key=lambda r: float(r.get("ts") or 0))
    return qs, ans


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=float, default=0.0)
    args = ap.parse_args()

    rows = load_log(args.since)
    qs, ans = load_trace(args.since)
    used_q: set[int] = set()
    used_a: set[int] = set()

    paired: list[tuple[dict, str]] = []
    unpaired: list[dict] = []
    for r in rows:
        pc = int(r.get("prompt_chars") or 0)
        ts = float(r.get("ts") or 0)
        qi = None
        for i, q in enumerate(qs):
            if i in used_q:
                continue
            if int(q.get("len") or 0) == pc and float(q.get("ts") or 0) <= ts:
                qi = i
        if qi is None:
            unpaired.append(r)
            continue
        used_q.add(qi)
        qts = float(qs[qi].get("ts") or 0)
        ai = None
        for j, a in enumerate(ans):
            if j in used_a:
                continue
            ats = float(a.get("ts") or 0)
            if ats >= qts and ats <= ts + 2 and a.get("model") == r.get("upstream"):
                ai = j
                break
        if ai is None:
            unpaired.append(r)
            continue
        used_a.add(ai)
        paired.append((r, str(ans[ai].get("text") or "")))

    print("日志行 %d 条，配对成功 %d 条，配不上 %d 条" % (len(rows), len(paired), len(unpaired)))
    if unpaired:
        print("  配不上的（可能是网关重启前的历史，或 trace 被轮转）：%s"
              % ", ".join(time.strftime("%H:%M:%S", time.localtime(float(u.get("ts") or 0)))
                          for u in unpaired[:8]))
    print()

    for arm, name in (("a", "a 臂 = 原生 XTML 历史"), ("b", "b 臂 = 现状 legacy")):
        sub = [(r, t) for r, t in paired if r.get("kimi_hist") == arm]
        n = len(sub)
        print(name + "（配对 %d 条）" % n)
        if not n:
            print("  还没有数据")
            print()
            continue
        mixed = [t for _, t in sub if any(m in t for m in FOREIGN_MARKERS)]
        native = [t for _, t in sub if any(m in t for m in NATIVE_MARKERS)]
        called = [r for r, _ in sub if int(r.get("tool_calls") or 0) > 0]
        broken = [r for r, _ in sub if int(r.get("proto_broken") or 0) > 0]
        print("  混写率（答复里出现外来协议标记）：%d/%d = %.1f%%"
              % (len(mixed), n, 100.0 * len(mixed) / n))
        print("  自发吐 kimi 原生 XTML：%d/%d = %.1f%%"
              % (len(native), n, 100.0 * len(native) / n))
        print("  出调用率：%d/%d = %.1f%%" % (len(called), n, 100.0 * len(called) / n))
        print("  拒派率（proto_broken）：%d/%d = %.1f%%" % (len(broken), n, 100.0 * len(broken) / n))
        print("  答复平均字数：%d" % (sum(len(t) for _, t in sub) // n))
        for mk, desc in FOREIGN_MARKERS.items():
            c = sum(1 for _, t in sub if mk in t)
            if c:
                print("    · %-16s %-22s %d 条" % (mk, desc, c))
        for mk, desc in NATIVE_MARKERS.items():
            c = sum(1 for _, t in sub if mk in t)
            if c:
                print("    · %-16s %-22s %d 条" % (mk, desc, c))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
