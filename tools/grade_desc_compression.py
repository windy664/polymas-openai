#!/usr/bin/env python3
"""grade_desc_compression.py —— 工具描述压缩的**判据**（约束保留率）。

⭐⭐⭐ **判据独立于实现**：
   约束清单是**人工标注**的（`tools/fixtures/tool_constraints.json`），
   压缩器（`polymas_desc.py`）**不读**这份清单 ⇒ 两边实现独立 ⇒ 一致才算证据。

⭐⭐ **自带正负向对照**（判据自己也会错，必须先验它）：
   · **负向对照**：当前生产的一刀切截 80 字 ⇒ 应当**大面积失败**
     （失败 ⇒ 判据有鉴别力，不是恒真）；
   · **正向对照**：完整原文 ⇒ 应当 **100% 通过**
     （通过 ⇒ 判据可满足，不是恒假）。

用法：
    python3 tools/grade_desc_compression.py                    # 三档预算 + 两个对照
    python3 tools/grade_desc_compression.py --budget 2121      # 指定预算
"""
from __future__ import annotations

import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_desc as pd  # noqa: E402

FIXTURE = os.path.join(REPO, "tools", "fixtures", "tool_constraints.json")
REQ = os.path.join(REPO, "tools", "fixtures", "opencode_tools.py")


def load_tools() -> list[dict]:
    """opencode 真实发来的 12 个工具（抓包固化）。"""
    sys.path.insert(0, os.path.join(REPO, "tools", "fixtures"))
    from fixtures.opencode_tools import TOOLS  # noqa: E402
    return TOOLS


def load_constraints() -> list[dict]:
    with open(FIXTURE, encoding="utf-8") as f:
        return json.load(f)["constraints"]


def names_and_descs(tools: list[dict]) -> tuple[list[str], list[str]]:
    names, descs = [], []
    for t in tools:
        f = t.get("function", t)
        names.append(f.get("name") or "")
        descs.append(f.get("description") or "")
    return names, descs


def check(constraints: list[dict], rendered: dict[str, str]) -> dict:
    """逐条检查约束是否保住。"""
    rows = []
    for c in constraints:
        text = rendered.get(c["tool"], "")
        low = text.lower()
        missing = [t for t in c["must_include"] if t.lower() not in low]
        rows.append({
            "tool": c["tool"], "id": c["id"], "weight": c["weight"],
            "ok": not missing, "missing": missing,
        })
    def rate(w):
        sub = [r for r in rows if r["weight"] == w]
        ok = sum(1 for r in sub if r["ok"])
        return (ok, len(sub))
    return {
        "rows": rows,
        "critical": rate("critical"),
        "nice": rate("nice"),
        "total": (sum(1 for r in rows if r["ok"]), len(rows)),
    }


def render_baseline(descs: list[str], cap: int = 80) -> dict[str, str]:
    """当前生产的一刀切截断。"""
    names, _ = names_and_descs(load_tools())
    return {n: d[:cap] for n, d in zip(names, descs)}


def render_full(descs: list[str]) -> dict[str, str]:
    names, _ = names_and_descs(load_tools())
    return dict(zip(names, descs))


def render_compressed(descs: list[str], budget: int) -> dict[str, str]:
    names, _ = names_and_descs(load_tools())
    out = pd.compress_all(descs, budget)
    return dict(zip(names, out))


def summarize(tag: str, res: dict, total_len: int) -> str:
    ck, cn = res["critical"]
    nk, nn = res["nice"]
    tk, tn = res["total"]
    return (f"{tag:28s} 关键约束 {ck}/{cn} ({100*ck/max(1,cn):.0f}%)  "
            f"次要 {nk}/{nn}  合计 {tk}/{tn} ({100*tk/max(1,tn):.0f}%)  "
            f"描述总长 {total_len}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=int, action="append", default=None,
                    help="压缩预算（可多次）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="列出没保住的约束")
    args = ap.parse_args()
    budgets = args.budget or [960, 1400, 1800, 2121, 2400, 2873]

    tools = load_tools()
    names, descs = names_and_descs(tools)
    cons = load_constraints()

    lines = []
    def emit(s):
        lines.append(s)
        if not args.json:
            print(s)

    emit(f"工具 {len(tools)} 个；约束 {len(cons)} 条"
         f"（关键 {sum(1 for c in cons if c['weight']=='critical')}）")
    emit("")
    emit("── 对照（判据自检）──")
    base = check(cons, render_baseline(descs))
    emit(summarize("负向对照：现生产 80 字截断", base,
                   sum(len(v) for v in render_baseline(descs).values())))
    full = check(cons, render_full(descs))
    emit(summarize("正向对照：完整原文", full,
                   sum(len(v) for v in render_full(descs).values())))
    emit("")

    emit("── 各预算（约束感知压缩）──")
    best = None
    for b in budgets:
        r = render_compressed(descs, b)
        res = check(cons, r)
        emit(summarize(f"压缩 预算={b}", res, sum(len(v) for v in r.values())))
        if args.verbose:
            for row in res["rows"]:
                if not row["ok"]:
                    emit(f"    ✗ [{row['weight']}] {row['tool']}/{row['id']} "
                         f"缺 {row['missing']}")
        if best is None or res["critical"][0] > best[1]:
            best = (b, res["critical"][0])
    emit("")

    # 判据自检的断言
    ok = True
    if full["total"][0] != full["total"][1]:
        emit("❌ 正向对照没 100% 通过 ⇒ 判据本身有问题（token 写错了？）")
        ok = False
    if base["total"][0] >= base["total"][1] * 0.9:
        emit("❌ 负向对照几乎全过 ⇒ 判据没有鉴别力（恒真）")
        ok = False
    if ok:
        emit("✅ 判据自检通过：正向对照 100%、负向对照有明确失败 ⇒ 判据可用")
    if best:
        emit(f"⭐ 关键约束全保住所需的最小预算（本次扫到的）：{best[0]}")

    if args.json:
        print(json.dumps({"ok": ok, "best": best}, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
