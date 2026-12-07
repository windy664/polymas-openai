#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ab_kimi_hist.py —— kimi 原生历史 A/B 的**只读**统计（2026-12-07）。

⭐ 只读 ~/.local/share/polymas-openai/requests.jsonl，不碰网关、不打上游、不写任何文件。
⭐ 判据打在**用户可见结果**上（纪律⑥）：出调用率（tool_calls>0）、拒派/写残率、耗时。
⚠️ 只有 kimi 家族 + agent 模式的请求在两臂之间真的有差别 ⇒ 主对比只看 proto_family==kimi。

用法：
    python3 tools/ab_kimi_hist.py                 # 全部 a/b 记录
    python3 tools/ab_kimi_hist.py --since 1796603143   # 只看某个时间点之后（重启时刻）
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time

LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")


def load(since: float) -> list[dict]:
    rows: list[dict] = []
    if not os.path.exists(LOG):
        return rows
    with open(LOG, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("event") not in (None, "request"):
                continue
            arm = d.get("kimi_hist")
            if arm not in ("a", "b"):
                continue
            if since and float(d.get("ts") or 0) < since:
                continue
            rows.append(d)
    return rows


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    called = [r for r in rows if int(r.get("tool_calls") or 0) > 0]
    broken = [r for r in rows if int(r.get("proto_broken") or 0) > 0]
    trunc = [r for r in rows if int(r.get("truncated") or 0) > 0]
    fails = [r for r in rows if int(r.get("status") or 0) != 200]
    ms = [int(r.get("ms") or 0) for r in rows if r.get("ms")]
    return {
        "n": n,
        "出调用率": "%.1f%%" % (100.0 * len(called) / n),
        "出调用条数": len(called),
        "拒派/写残率": "%.1f%%" % (100.0 * len(broken) / n),
        "截断条数": len(trunc),
        "非200条数": len(fails),
        "耗时中位数s": ("%.1f" % (statistics.median(ms) / 1000.0)) if ms else "-",
        "退回legacy条数": sum(1 for r in rows if r.get("kimi_hist_fallback")),
        "正文块转换数": sum(int(r.get("kimi_hist_converted") or 0) for r in rows),
        "坏块保留数": sum(int(r.get("kimi_hist_broken") or 0) for r in rows),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=float, default=0.0, help="只看该 epoch 之后的记录")
    ap.add_argument("--want", type=int, default=30, help="每臂目标条数")
    args = ap.parse_args()

    rows = load(args.since)
    kimi = [r for r in rows if r.get("proto_family") == "kimi"]
    print("日志：%s" % LOG)
    if args.since:
        print("只看 %s 之后" % time.strftime("%F %T", time.localtime(args.since)))
    print("a/b 记录共 %d 条（其中 kimi 家族 %d 条）" % (len(rows), len(kimi)))
    print()

    for title, rs in (("【主对比】kimi 家族 + agent", kimi), ("【全部 a/b 记录】", rows)):
        print(title)
        for arm, name in (("a", "a 臂 = 原生 XTML 历史"), ("b", "b 臂 = 现状 legacy")):
            sub = [r for r in rs if r.get("kimi_hist") == arm]
            s = summarize(sub)
            print("  %-22s %s" % (name, json.dumps(s, ensure_ascii=False)))
        print()

    a = [r for r in kimi if r.get("kimi_hist") == "a"]
    b = [r for r in kimi if r.get("kimi_hist") == "b"]
    print("进度：a 臂 %d/%d，b 臂 %d/%d" % (len(a), args.want, len(b), args.want))
    if len(a) >= args.want and len(b) >= args.want:
        sa, sb = summarize(a), summarize(b)
        print("⚠️ 两臂都够了，可以下结论了（对比上面的出调用率 / 拒派率 / 耗时中位数）")
        print("   a=%s" % json.dumps(sa, ensure_ascii=False))
        print("   b=%s" % json.dumps(sb, ensure_ascii=False))
    else:
        print("还没看够：每臂各 %d 条再下结论" % args.want)
    return 0


if __name__ == "__main__":
    sys.exit(main())
