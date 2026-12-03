#!/usr/bin/env python3
"""test_analyze_concurrency.py —— 并发分析器的**已知答案**自检。

⭐ 为什么必须测：
   第一版 Fisher 精确检验的下界算错了（`a+c-(b+d)` 而不是 `c1-r2`），
   ⇒ 「两边都全过」这种最平凡的情况被报成 p=0.0000「有显著差异」
   ⇒ **差点用一个假结论去解释实测数据**。
   ⇒ 分析器自己会错 ⇒ 必须有已知答案的对照。

跑法：
    python3 tools/test_analyze_concurrency.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

from analyze_concurrency import fisher_p, wilson  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def main() -> int:
    print("=" * 60)
    print("并发分析器自检")
    print("=" * 60)

    print("\n[1] Fisher 精确检验（已知答案）")
    # 两边都全过 ⇒ p 必须 = 1（第一版这里错成 0.0000）
    check("2/2 vs 2/2 ⇒ p=1.0", abs(fisher_p(2, 0, 2, 0) - 1.0) < 1e-9,
          f"p={fisher_p(2, 0, 2, 0):.6f}")
    check("4/4 vs 4/4 ⇒ p=1.0", abs(fisher_p(4, 0, 4, 0) - 1.0) < 1e-9,
          f"p={fisher_p(4, 0, 4, 0):.6f}")
    # 一边全过一边全败 ⇒ p = 2/C(n,k)
    check("4/4 vs 0/4 ⇒ p=0.0286", abs(fisher_p(4, 0, 0, 4) - 0.0285714) < 1e-4,
          f"p={fisher_p(4, 0, 0, 4):.6f}")
    # 经典的 3/4 vs 4/4 ⇒ p=1（样本量不够）
    check("3/4 vs 4/4 ⇒ p=1.0", abs(fisher_p(3, 1, 4, 0) - 1.0) < 1e-9,
          f"p={fisher_p(3, 1, 4, 0):.6f}")
    # 对称性：交换两行 ⇒ p 不变
    p1 = fisher_p(5, 3, 4, 2)
    p2 = fisher_p(4, 2, 5, 3)
    check("交换两侧 ⇒ p 不变", abs(p1 - p2) < 1e-12, f"{p1:.6f} vs {p2:.6f}")
    # 真的显著：8/8 vs 2/8
    p3 = fisher_p(8, 0, 2, 6)
    check("8/8 vs 2/8 ⇒ p<0.05", p3 < 0.05, f"p={p3:.6f}")
    # p 永远在 [0,1]
    ok = all(0.0 <= fisher_p(a, b, c, d) <= 1.0
             for a in range(6) for b in range(6) for c in range(6) for d in range(6))
    check("p 恒在 [0,1]", ok)

    print("\n[2] Wilson 置信区间（已知答案）")
    lo, hi = wilson(4, 4)
    check("4/4 ⇒ CI [0.51, 1.00]", 0.50 < lo < 0.53 and abs(hi - 1.0) < 1e-9,
          f"[{lo:.4f}, {hi:.4f}]")
    lo, hi = wilson(0, 4)
    check("0/4 ⇒ CI [0, 0.49]", abs(lo) < 1e-9 and 0.48 < hi < 0.50,
          f"[{lo:.4f}, {hi:.4f}]")
    lo, hi = wilson(3, 4)
    check("3/4 ⇒ CI 含 0.75", lo < 0.75 < hi, f"[{lo:.4f}, {hi:.4f}]")
    lo, hi = wilson(0, 0)
    check("n=0 ⇒ (0,0)", lo == 0.0 and hi == 0.0)

    print("\n" + "=" * 60)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
