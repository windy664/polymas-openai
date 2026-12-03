#!/usr/bin/env python3
"""analyze_concurrency.py —— 合并多轮并发基准，做**带不确定度**的结论。

⭐ 为什么要有这个：
   单轮 4 并发时「直连 3/4 vs 经网关 4/4」看着像结论，
   但 n=4 时这个差异**统计上根本区分不开**（Fisher 精确检验 p≈1）。
   ⇒ 必须**合并多轮**把样本量做上去，并且**带置信区间**报，
     而不是甩一个百分比就下结论。

⭐ 口径说明：
   · 成功率用 **Wilson 区间**（小样本下比正态近似靠谱）；
   · 两侧差异用 **Fisher 精确检验**（双尾）⇒ 给 p 值；
   · p > 0.05 ⇒ 结论是「**区分不出来**」，不是「一样好」。

跑法：
    python3 tools/analyze_concurrency.py /tmp/pm/bench/*.json
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import Counter, defaultdict


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 置信区间（小样本也稳）。"""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, (c - m) / d), min(1.0, (c + m) / d))


def fisher_p(a: int, b: int, c: int, d: int) -> float:
    """2×2  Fisher 精确检验双尾 p 值。

    表格 [[a,b],[c,d]]：a=直连成功 b=直连失败 c=网关成功 d=网关失败

    ⚠️ k 的取值范围是 **列 1 的成功数**：
        r1 = a+b（行1）, r2 = c+d（行2）, c1 = a+c（列1）
        k ∈ [max(0, c1-r2), min(r1, c1)]
    ⇒ 下界是 `c1 - r2`，**不是** `a+c-(b+d)`（那会把「两者都全过」算成 p=0）。
    """
    def hyp(k: int) -> float:
        n = a + b + c + d
        r1, r2 = a + b, c + d
        c1 = a + c
        if k > min(r1, c1) or k < max(0, c1 - r2):
            return 0.0
        return (math.comb(r1, k) * math.comb(r2, c1 - k)) / math.comb(n, c1)

    lo = max(0, (a + c) - (c + d))
    hi = min(a + b, a + c)
    p0 = hyp(a)
    return min(1.0, sum(hyp(k) for k in range(lo, hi + 1)
                        if hyp(k) <= p0 * 1.0000001))


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    k = max(0, min(len(s) - 1, math.ceil(p * len(s)) - 1))
    return round(s[k], 2)


def label(rep: dict) -> str:
    if rep.get("mode") == "direct":
        # ⭐ 两种直连**不是同一份工作**：
        #   direct_raw=True  → 裸调用 mapc.chat（**不带重试**）⇒ 量的是「上游裸能力」
        #   direct_raw=False → gw.ask（与网关**同一条代码路径**，含重试）⇒ 公平对照
        #
        # ⚠️⚠️ **老文件没有这个字段**（是加这个开关之前跑的，行为等同裸调用）
        #   ⇒ 「字段缺失」必须归到**裸调用**，否则会把两组数据**混进同一个桶**
        #   ⇒ 混桶后的数字看着合理（33/36）但**是错的**（判据/口径自己会错）。
        if rep.get("direct_raw") is False:
            return "直连·公平对照(含重试)"
        return "直连·裸调用(无重试)"
    return "经网关·流式" if rep.get("stream") else "经网关·非流式"


def main(argv: list[str]) -> int:
    files = argv[1:]
    if not files:
        print("用法：analyze_concurrency.py <bench*.json …>")
        return 2

    # 合并：key = (标签, 并发) → 汇总
    agg: dict[tuple[str, int], dict] = defaultdict(
        lambda: {"n": 0, "ok": 0, "secs": [], "kinds": Counter(),
                 "errors": Counter(), "rounds": 0})
    for f in sorted(files):
        rep = json.load(open(f, encoding="utf-8"))
        lab = label(rep)
        for lv in rep.get("levels", []):
            k = (lab, lv["concurrency"])
            a = agg[k]
            a["rounds"] += 1
            a["n"] += lv["n"]
            a["ok"] += lv["ok"]
            a["secs"].extend([s["sec"] for s in lv["samples"]])
            for s in lv["samples"]:
                a["kinds"][s["kind"]] += 1
                if s.get("err"):
                    a["errors"][s["err"][:90]] += 1

    print("=" * 78)
    print("并发基准合并分析（程序设计基础 · 图谱课）")
    print("=" * 78)
    rows = []
    for (lab, conc), a in sorted(agg.items(),
                                key=lambda x: (x[0][1], 0 if "直连" in x[0][0] else 1)):
        lo, hi = wilson(a["ok"], a["n"])
        rows.append((lab, conc, a, lo, hi))
        print(f"\n【{lab}】并发 {conc}  （合并 {a['rounds']} 轮，n={a['n']}）")
        print(f"  成功率 {a['ok']}/{a['n']} = {a['ok']/max(1,a['n']):.0%}"
              f"   Wilson95% CI [{lo:.0%}, {hi:.0%}]")
        print(f"  耗时 p50={pct(a['secs'],0.5)}s p95={pct(a['secs'],0.95)}s "
              f"min={min(a['secs']) if a['secs'] else 0}s "
              f"max={max(a['secs']) if a['secs'] else 0}s")
        print(f"  形态分布 {dict(a['kinds'])}")
        if a["errors"]:
            for e, n in a["errors"].most_common():
                print(f"    ❌ {n}× {e}")

    # ── 关键对比：直连 vs 经网关，同并发 ───────────────────────────────
    print("\n" + "=" * 78)
    print("对照结论：直连上游 vs 经网关（同一并发级，合并所有轮次）")
    print("=" * 78)
    concs = sorted({c for (_, c) in agg})
    for conc in concs:
        g = agg.get(("经网关·非流式", conc))
        gs = agg.get(("经网关·流式", conc))
        if not g:
            continue
        for dlab in ("直连·公平对照(含重试)", "直连·裸调用(无重试)"):
            d = agg.get((dlab, conc))
            if not d:
                continue
            a, b = d["ok"], d["n"] - d["ok"]
            c, dd = g["ok"], g["n"] - g["ok"]
            p = fisher_p(a, b, c, dd)
            verdict = ("**区分不出来**（差异不显著）" if p > 0.05
                       else "**有显著差异**")
            print(f"\n并发 {conc}：{dlab}  vs  经网关·非流式")
            print(f"  {dlab:22} {a}/{a+b}")
            print(f"  {'经网关·非流式':22} {c}/{c+dd}")
            print(f"  Fisher 精确检验双尾 p = {p:.4f}  ⇒ {verdict}")
            if p <= 0.05:
                better = "经网关" if (c / (c + dd)) > (a / (a + b)) else dlab
                print(f"  ⇒ 显著更好的一方：**{better}**")
            else:
                print("  ⇒ 两边统计上**区分不开**")
        d = agg.get(("直连·裸调用(无重试)", conc))
        if d and gs:
            a, b = d["ok"], d["n"] - d["ok"]
            a2, b2 = gs["ok"], gs["n"] - gs["ok"]
            print(f"  （参考）经网关·流式 {a2}/{a2+b2}   vs 裸调用 p = {fisher_p(a, b, a2, b2):.4f}")
        continue
        a, b = d["ok"], d["n"] - d["ok"]
        c, dd = g["ok"], g["n"] - g["ok"]
        p = fisher_p(a, b, c, dd)
        verdict = ("**区分不出来**（差异不显著）" if p > 0.05
                   else "**有显著差异**")
        print(f"\n并发 {conc}：")
        print(f"  直连上游   {a}/{a+b}")
        print(f"  经网关     {c}/{c+dd}")
        print(f"  Fisher 精确检验双尾 p = {p:.4f}  ⇒ {verdict}")
        if gs:
            a2, b2 = gs["ok"], gs["n"] - gs["ok"]
            p2 = fisher_p(a, b, a2, b2)
            print(f"  经网关·流式 {a2}/{a2+b2}   vs 直连 p = {p2:.4f}")
        if p <= 0.05:
            better = "经网关" if (c / (c + dd)) > (a / (a + b)) else "直连上游"
            print(f"  ⇒ 显著更好的一方：**{better}**")
        else:
            print("  ⇒ ⚠️ 样本量还不足以下结论；"
                  "两边都被「上游单次耗时 10~300s 随机波动」支配")

    # ── 全局 ───────────────────────────────────────────────────────────
    print("\n" + "=" * 78)
    print("全局：所有并发级合并")
    print("=" * 78)
    for lab in ("直连·裸调用(无重试)", "直连·公平对照(含重试)",
                "经网关·非流式", "经网关·流式"):
        tot_ok = tot_n = 0
        secs: list[float] = []
        for (l, _c), a in agg.items():
            if l == lab:
                tot_ok += a["ok"]
                tot_n += a["n"]
                secs.extend(a["secs"])
        if tot_n:
            lo, hi = wilson(tot_ok, tot_n)
            print(f"  {lab:24} {tot_ok}/{tot_n} = {tot_ok/tot_n:.0%}  "
                  f"CI95% [{lo:.0%},{hi:.0%}]  p50={pct(secs,0.5)}s "
                  f"p95={pct(secs,0.95)}s max={max(secs)}s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
