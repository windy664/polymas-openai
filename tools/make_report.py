#!/usr/bin/env python3
"""把多轮跑分的 results.json + 保真度结果**合并**成一份最终报告。

为什么要合并：
  跑分经常要分几轮（失败的组合重跑、客户端超时放宽后重跑）⇒
  每轮各写一份 results.json ⇒ 需要一个「按 (用例, 题, 是否流式) 去重合并」的汇总，
  否则表格里会同时出现「失败」和「重跑成功」两行。

用法：
    python3 tools/make_report.py --runs /tmp/pm/artifact/full /tmp/pm/artifact/retry \
            --fidelity /tmp/pm/artifact/fidelity.json --out docs/鹈鹕测试报告.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def load_runs(dirs: list[str]) -> dict:
    merged: dict = {}
    for d in dirs:
        p = os.path.join(d, "results.json")
        if not os.path.exists(p):
            print(f"[report] 跳过（没有 results.json）：{d}")
            continue
        rows = json.load(open(p, encoding="utf-8"))
        for r in rows:
            key = (r.get("case"), r.get("task"), bool(r.get("stream")))
            old = merged.get(key)
            # 成功的优先；都不成功就留后一次（信息更新）
            if old is None or (not old.get("ok") and r.get("ok")):
                merged[key] = r
            elif old.get("ok") and not r.get("ok"):
                pass
            else:
                merged[key] = r
        print(f"[report] 读了 {len(rows)} 条：{d}")
    return merged


def fmt_pct(g: dict | None) -> str:
    if not g or not g.get("total"):
        return "—"
    return f"{g['passed']}/{g['total']}（{round(g['score']*100)}%）"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", required=True)
    ap.add_argument("--fidelity", default="")
    ap.add_argument("--out", default="docs/鹈鹕测试报告.md")
    args = ap.parse_args()

    merged = load_runs(args.runs)
    ns = sorted([k for k in merged if not k[2]], key=lambda k: (k[0], k[1]))
    st = sorted([k for k in merged if k[2]], key=lambda k: (k[0], k[1]))

    L: list[str] = []
    L.append("# 鹈鹕测试 · 网关跑分报告\n")
    L.append(f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    L.append("> **网关层 = 网关的成绩**（题目无关：产物是否完整、可跑、忠实透传）\n"
             "> **题目层 = 上游模型的成绩**（这道题上画得好不好）\n")
    L.append("> ⚠️ 上游 LLM 极不确定：同一个 prompt **直连上游两次** jaccard 只有 0.15~0.53\n"
             "> ⇒ 「流式 vs 非流式」跨的是两次不同调用，只能当**统计信号**；\n"
             "> 逐字节的决定性保证看 `tools/check_fidelity.py`（网关 trace 上游原文后同响应比对）。\n")

    # ── 网关层 ────────────────────────────────────────────────
    L.append("## 1. 网关层（主分，题目无关）\n")
    L.append("| 用例 | 平台/模型 | 题 | 耗时 | 通过 | 得分 | 失败项 |")
    L.append("|---|---|---|---|---|---|---|")
    for k in ns:
        r = merged[k]
        g = r.get("gateway") or {}
        fails = "、".join(g.get("failed") or []) or ("—" if g.get("total") else "请求失败")
        L.append(f"| {r['case']}/{r['task']} | {r.get('label', r['case'])} | {r['task']} | "
                 f"{r.get('seconds')}s | {g.get('passed')}/{g.get('total')} | "
                 f"{round((g.get('score') or 0)*100)}% | {fails} |")
    L.append("")

    # ── 题目层 ────────────────────────────────────────────────
    L.append("## 2. 题目层（上游成绩，鹈鹕专属判据）\n")
    L.append("| 用例 | 平台/模型 | 题 | 通过 | 得分 | 失败项 |")
    L.append("|---|---|---|---|---|---|")
    for k in ns:
        r = merged[k]
        g = r.get("task_grade") or {}
        fails = "、".join(g.get("failed") or []) or ("—" if g.get("total") else "请求失败")
        L.append(f"| {r['case']}/{r['task']} | {r.get('label', r['case'])} | {r['task']} | "
                 f"{g.get('passed')}/{g.get('total')} | {round((g.get('score') or 0)*100)}% | {fails} |")
    L.append("")

    # ── 流式 ──────────────────────────────────────────────────
    L.append("## 3. 流式路径（同一批用例改走 `stream=true`）\n")
    L.append("| 用例 | 题 | 流式耗时 | TTFT | 网关层 | 题目层 | 跨调用相似度 |")
    L.append("|---|---|---|---|---|---|---|")
    for k in st:
        r = merged[k]
        g = r.get("gateway") or {}
        tg = r.get("task_grade") or {}
        sim = r.get("cross_call_similarity")
        L.append(f"| {r['case']}/{r['task']} | {r['task']} | {r.get('seconds')}s | "
                 f"{r.get('ttft')}s | {g.get('passed')}/{g.get('total')} | "
                 f"{tg.get('passed')}/{tg.get('total')} | {sim if sim is not None else '—'} |")
    L.append("")

    # ── 保真度 ────────────────────────────────────────────────
    if args.fidelity and os.path.exists(args.fidelity):
        f = json.load(open(args.fidelity, encoding="utf-8"))
        L.append("## 4. 网关保真度（**逐字节**，决定性）\n")
        L.append("| 检查 | 结果 | 细节 |")
        L.append("|---|---|---|")
        for c in f.get("checks", []):
            L.append(f"| {c['id']} | {'✅' if c['pass'] else '❌'} | {c['detail']} |")
        L.append("")
        L.append(f"⇒ **{f.get('passed')}/{f.get('total')} 通过**\n")

    # ── 异常清单 ──────────────────────────────────────────────
    L.append("## 5. 失败/异常清单（**上游侧**的问题，不是网关的）\n")
    bad = [(k, merged[k]) for k in ns if not merged[k].get("ok")]
    if not bad:
        L.append("- 无\n")
    for k, r in bad:
        err = str(r.get("error"))[:160].replace("\n", " ")
        L.append(f"- **{r['case']}/{r['task']}**（{r.get('seconds')}s）：{err}")
    L.append("")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    open(args.out, "w", encoding="utf-8").write("\n".join(L))
    print(f"[report] 写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
