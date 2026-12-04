#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ab_soft_protocol.py —— 「软化协议措辞」的**同窗 A/B**（方向 A）。

⭐⭐⭐ **为什么这个实验要量两个东西（不能只看一个）**：
   软化改动把「⛔ 不许直接输出 action=final」换成
   「ℹ️ 两种都合法，按需选一个」⇒ 预期收益是**思考变短**（少自证合规）。
   ⛔ 但它同时**可能**把 2026-12-01 那个真缺口放回来：
      「上游明说『需要进一步查看』却选 action=final 收尾」⇒ 工具没调 ⇒ 那步白跑。
   ⇒ 所以必须**同时**量：
     ① 思考（变短了吗？）—— 收益
     ② 该调工具时**有没有调**（工具调用率）—— 副作用/安全性
   ⇒ 只有 ① 变好且 ② 不退化 ⇒ 才能开。

⭐ 指标（都不记正文）：
   · reason_raw   = **上游原始思考长度**（从实例自己的日志取 ⇒ 不受 40000 转发上限影响）
   · tool_rate    = 出了 tool_calls 的比例（⇒ Fisher 精确检验）
   · backtrack    = **回溯/自我质疑行占比**（从**实例自己的 trace** 量）
                   —— 「Hmm / Wait / actually / reconsider / do I even need」…
                   ⇒ 这才是 61493 字那条思考里 **45.1% 字符**的元凶
   · proto_fail   = 协议故障（proto_broken / truncated / proto_shape=no_call）
   · meta_rate    = 协议元规则行占比（action: / tool_call / output format / arguments）

⭐⭐⭐ **同窗交错 + 每轮轮换臂顺序**（两条血泪：跨批次数字不能比；最后一个臂系统性占优）。

用法（**先起两个实例**）：
    # A：严格（现状）
    POLYMAS_ADDR=127.0.0.1:8403 POLYMAS_LIVE=1 \
      POLYMAS_SPEED_FILE=/tmp/ab/speedA.json POLYMAS_LOG_FILE=/tmp/ab/a.jsonl \
      POLYMAS_TRACE_DIR=/tmp/ab/traceA \
      python3 -u polymas_openai.py &
    # B：软化
    POLYMAS_ADDR=127.0.0.1:8404 POLYMAS_LIVE=1 POLYMAS_AGENT_SOFT_PROTOCOL=1 \
      POLYMAS_SPEED_FILE=/tmp/ab/speedB.json POLYMAS_LOG_FILE=/tmp/ab/b.jsonl \
      POLYMAS_TRACE_DIR=/tmp/ab/traceB \
      python3 -u polymas_openai.py &

    POLYMAS_LIVE=1 python3 -u tools/ab_soft_protocol.py \
        --url-a http://127.0.0.1:8403 --url-b http://127.0.0.1:8404 \
        --log-a /tmp/ab/a.jsonl --log-b /tmp/ab/b.jsonl \
        --trace-a /tmp/ab/traceA --trace-b /tmp/ab/traceB \
        --task-mode need --n 6
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics as st
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from ab_split_cmd import api_key, fisher_p, stream_call, wilson  # noqa: E402
from fixtures.tool_manifests import opencode_tools  # noqa: E402

#: 回溯/自我质疑的标志词（与 2026-12-04 实测那条 61493 字思考同一套判据）
BACKTRACK = re.compile(
    r"\bHmm\b|\bWait\b|\bactually\b|reconsider|back and forth|let me settle"
    r"|do I even need|should I just|or should I|not sure|let me think",
    re.I)
#: 协议元规则行
META = re.compile(
    r"action\s*[:=]|tool_call|action=final|output format|the instruction"
    r"|per the|allowed tool|tool call|arguments|JSON", re.I)


def log_tail(path: str, n: int) -> list:
    if not path or not os.path.exists(path):
        return []
    rows = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows[-n:] if n else rows


def trace_reasonings(trace_dir: str) -> list:
    """⇒ 从实例自己的 trace 里取**上游思考原文**（不含入站/答复）。"""
    if not trace_dir:
        return []
    path = os.path.join(trace_dir, "upstream.jsonl")
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("kind") == "reasoning":
            out.append(r.get("text") or "")
    return out


def thinking_stats(texts: list) -> dict:
    """⇒ 思考的**内容级**统计（回溯占比 / 协议元规则占比 / 中文占比）。"""
    tot_chars = 0
    back_chars = 0
    meta_lines = 0
    lines_all = 0
    for t in texts:
        tot_chars += len(t)
        for ln in t.splitlines():
            if not ln.strip():
                continue
            lines_all += 1
            if BACKTRACK.search(ln):
                back_chars += len(ln)
            if META.search(ln):
                meta_lines += 1
        cn = sum(1 for ch in t if "\u4e00" <= ch <= "\u9fff")
        _ = cn
    return {
        "n_texts": len(texts),
        "chars": tot_chars,
        "backtrack_char_ratio": round(back_chars / tot_chars, 4) if tot_chars else 0.0,
        "meta_line_ratio": round(meta_lines / lines_all, 4) if lines_all else 0.0,
        "lines": lines_all,
    }


TASK_NEED = (
    "看一下 /home/user/Projects/polymas-openai 目录里的文件，"
    "把其中 .md 文件的数量算出来，并列出最近修改的 3 个文件名。"
    "不要猜，直接去看。")
TASK_PLAIN = (
    "用一句话说明什么是幂等性，再给一个 HTTP 重试导致重复扣款的例子。"
    "不需要读任何文件。")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--log-a", default="")
    ap.add_argument("--log-b", default="")
    ap.add_argument("--trace-a", default="")
    ap.add_argument("--trace-b", default="")
    ap.add_argument("--label-a", default="A(严格：现有禁止句)")
    ap.add_argument("--label-b", default="B(软化：按需选一个)")
    ap.add_argument("--model", default="netsec-glm")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--task-mode", default="need", choices=["need", "plain"])
    ap.add_argument("--task", default="")
    ap.add_argument("--out", default="/tmp/pm/ab_soft_protocol.json")
    a = ap.parse_args()
    from live_guard import require_live
    require_live(a.url_a, "ab_soft_protocol.py")

    TASK = a.task or (TASK_NEED if a.task_mode == "need" else TASK_PLAIN)
    key = api_key()
    tools = opencode_tools()
    arms = {"A": (a.url_a, a.label_a, a.log_a, a.trace_a),
            "B": (a.url_b, a.label_b, a.log_b, a.trace_b)}
    res: dict = {"A": [], "B": []}
    rows = []

    def dump(partial: bool = True) -> None:
        try:
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump({"task": TASK, "model": a.model, "n": a.n,
                           "task_mode": a.task_mode, "partial": partial,
                           "A": {"rows": res["A"]}, "B": {"rows": res["B"]},
                           "rows": rows}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    print("=" * 76)
    print("同窗交错 A/B：软化协议措辞")
    print("=" * 76)
    print("任务：" + TASK[:110])
    print("模型：" + a.model + "  每臂 n=" + str(a.n)
          + "  任务类型=" + a.task_mode)
    print("（task-mode=need ⇒ **该调工具**；plan ⇒ 不该调，只看思考长度）")
    for i in range(a.n):
        order = ("A", "B") if (i % 2 == 0) else ("B", "A")
        for arm in order:
            url, label, _lg, _tr = arms[arm]
            r = stream_call(url, a.model, tools, TASK, key)
            r["arm"] = arm
            r["label"] = label
            r["i"] = i + 1
            r["order_pos"] = order.index(arm)
            res[arm].append(r)
            rows.append(r)
            print("  r%-2d %s %6.1fs form=%-10s names=%-22s think_seen=%d"
                  % (i, arm, r["sec"], r["form"], ",".join(r["names"])[:22],
                     r["reason_seen"]))
            sys.stdout.flush()
            dump()
            time.sleep(1.0)

    for arm in ("A", "B"):
        lg = arms[arm][2]
        tail = log_tail(lg, a.n)
        idx = 0
        for r in res[arm]:
            if idx < len(tail):
                r["reason_raw"] = tail[idx].get("reasoning_chars")
                r["proto_broken"] = tail[idx].get("proto_broken")
                r["truncated"] = tail[idx].get("truncated")
                r["proto_shape"] = tail[idx].get("proto_shape")
                r["loose_json"] = tail[idx].get("loose_json")
                idx += 1

    def med(xs):
        xs = [x for x in xs if x is not None]
        return int(st.median(xs)) if xs else None

    print()
    print("=" * 76)
    print("%-26s %-4s %-10s %-10s %-10s %-10s"
          % ("臂", "n", "思考中位", "思考最大", "调工具率", "协议故障"))
    stat = {}
    for arm in ("A", "B"):
        xs = res[arm]
        rr = [x.get("reason_raw") for x in xs]
        tc = sum(1 for x in xs if x["form"] == "tool_calls")
        pf = sum(1 for x in xs if x.get("proto_broken") or x.get("truncated"))
        lo, hi = wilson(tc, len(xs))
        print("%-26s %-4d %-10s %-10s %-10s %-10s"
              % (arms[arm][1], len(xs), med(rr),
                 max([x for x in rr if x is not None] or [0]),
                 "%d/%d" % (tc, len(xs)), "%d/%d" % (pf, len(xs))))
        print("   调工具率 Wilson95%% [%.0f%%, %.0f%%]" % (lo * 100, hi * 100))
        ts = thinking_stats(trace_reasonings(arms[arm][3]))
        stat[arm] = ts
        print("   思考内容：%d 条 / %d 字 / **回溯占比 %.1f%%** / 协议元规则行 %.1f%%"
              % (ts["n_texts"], ts["chars"],
                 ts["backtrack_char_ratio"] * 100,
                 ts["meta_line_ratio"] * 100))

    kA = sum(1 for x in res["A"] if x["form"] == "tool_calls")
    kB = sum(1 for x in res["B"] if x["form"] == "tool_calls")
    p = fisher_p(kA, len(res["A"]) - kA, kB, len(res["B"]) - kB)
    print()
    print("Fisher 精确检验（**调工具率**）p = %.4f  %s"
          % (p, "⇒ 差异显著" if p < 0.05 else "⇒ 不显著"))
    print("⚠️ n 小 ⇒ 没功效 ⇒ **p 不显著就不下结论、不默认开**。")
    dump(partial=False)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"task": TASK, "model": a.model, "n": a.n,
                   "task_mode": a.task_mode, "fisher_p_tool_rate": p,
                   "think_stats": stat,
                   "A": {"url": a.url_a, "log": a.log_a, "trace": a.trace_a,
                         "rows": res["A"]},
                   "B": {"url": a.url_b, "log": a.log_b, "trace": a.trace_b,
                         "rows": res["B"]},
                   "rows": rows}, f, ensure_ascii=False, indent=2)
    print("明细 → " + a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
