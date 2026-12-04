#!/usr/bin/env python3
"""test_desc_compression.py —— 约束感知压缩 + 协议前置的**离线自检**。

⭐⭐⭐ **判据自己会错** ⇒ 每个断言都配**负向对照**：
   · 「压缩器不是摆设」：拿它和「一刀切截 80 字」比，必须**保留更多约束**；
   · 「判据不是恒真」：对完整原文必须 100% 通过，对截断版必须明显失败；
   · 「泛化成立」：造一个**从未见过的新工具**（描述后半段有硬约束），
     压缩器**不改任何代码**就要保住它 ⇒ 证明「加能力 = 加数据，不用改核心」。

用法：python3 tools/test_desc_compression.py
"""
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

import polymas_agent as pa          # noqa: E402
import polymas_desc as pd           # noqa: E402
from grade_desc_compression import (  # noqa: E402
    check, load_constraints, load_tools, names_and_descs,
    render_baseline, render_compressed, render_full,
)

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    tools = load_tools()
    names, descs = names_and_descs(tools)
    cons = load_constraints()

    # ── 1. 判据自检：正负向对照 ──
    full = check(cons, render_full(descs))
    base = check(cons, render_baseline(descs))
    check_("判据正向对照：完整原文 100% 通过",
           full["total"][0] == full["total"][1],
           f"{full['total']}")
    check_("判据负向对照：一刀切截断必须明显失败（判据有鉴别力）",
           base["total"][0] < base["total"][1] * 0.5,
           f"{base['total']}")

    # ── 2. 压缩器比截断保住更多约束 ──
    comp = render_compressed(descs, 4600)
    cres = check(cons, comp)
    check_("压缩器保住的约束 > 一刀切截断",
           cres["total"][0] > base["total"][0],
           f"压缩 {cres['total']} vs 截断 {base['total']}")
    check_("压缩器保住了全部关键约束",
           cres["critical"][0] == cres["critical"][1],
           f"{cres['critical']} 缺={[r['id'] for r in cres['rows'] if not r['ok'] and r['weight']=='critical']}")

    # ── 3. 长度守恒：不超过预算 ──
    for b in (960, 1400, 2121, 3346, 4600, 6000):
        out = pd.compress_all(descs, b)
        tot = sum(len(x) for x in out)
        check_(f"压缩后总长 ≤ 预算（{b}）", tot <= b + 12, f"实际 {tot}")

    # ── 4. 无重复 + 文档顺序 ──
    outs = pd.compress_all(descs, 4600)
    dup = False
    for name, out in zip(names, outs):
        seg = pd.segment(dict(zip(names, descs))[name])
        for u in seg["units"]:
            if u["kind"] == "list_body":
                continue
            if out.count(u["text"]) > 1 and len(u["text"]) > 12:
                dup = True
    check_("同一句不会被重复输出", not dup)

    # ── 5. 原子性：不出现「半句」碎片（结尾是 … 的约束）──
    seg = pd.segment(descs[names.index("execute")])
    atomic = True
    for u in seg["units"]:
        if u["kind"] != "constraint":
            continue
        if u["text"].endswith("…") and u["text"] not in descs[names.index("execute")]:
            atomic = False
    check_("约束保持原子（不会被从中间切断）", atomic)

    # ── 6. 协议位置 ──
    os.environ.pop("POLYMAS_TOOL_ORDER", None)
    os.environ.pop("POLYMAS_DESC_COMPRESS", None)
    tail = pa.tool_instructions(tools)
    check_("默认：协议在末尾（生产行为不变）",
           tail.rstrip().endswith(pa.PROTOCOL_REQUIREMENT.strip()[-12:]) or
           "要求：直接输出 JSON" in tail[-200:],
           repr(tail[-60:]))
    os.environ["POLYMAS_TOOL_ORDER"] = "head"
    head = pa.tool_instructions(tools)
    check_("head 模式：协议在最前", head.startswith("## 输出格式"))
    check_("head 模式：清单在协议**之后**（清单整体在最后）",
           head.index("可用工具：") > head.index("## 输出格式")
           and head.rstrip().endswith("}"),
           repr(head[-80:]))
    check_("head 模式：措辞不指错方向",
           "上面格式的 JSON" in head and "下面清单里的工具" in head)
    os.environ.pop("POLYMAS_TOOL_ORDER", None)

    # ── 7. 压缩开关关掉时，生产输出与「一刀切 80 字」一致 ──
    #    ⚠️ 2026-12-03：默认路径的**必填参数语义锚点**已加
    #       （生产走压缩路径；默认路径有 3000 字门槛 ⇒ 锚点只加在压缩路径）
    #       ⇒ 清单 2628 → 2761 ⇒ 判据跟着更新（**门槛 3000 仍满足**）
    plain = pa.tool_instructions(tools)
    check_("默认路径仍是 80 字截断（清单长度 ≈ 2761，门槛 3000）",
           2650 < len(plain) < 2850, f"实际 {len(plain)}")

    # ── 8. ⭐ 泛化负向对照：**从未见过的新工具** ──
    new_desc = (
        "Do the thing with the widget. The widget name must be exact and lowercase. "
        "Never pass a display label instead of the widget name. "
        "The widget registry is refreshed every 15 minutes and the cache key is "
        "widget-name:v3."
    )
    out = pd.compress_all([new_desc], 400)[0]
    check_("泛化：新工具后半段的约束被保住（不用改核心代码）",
           "Never pass a display label" in out and "exact and lowercase" in out,
           repr(out))
    check_("泛化：新工具的格式字面量被保住",
           "widget-name:v3" in out or "refreshed every 15 minutes" in out,
           repr(out))

    # ── 9. 空/异常输入不炸 ──
    for bad in ([], [""], [None], ["   "]):
        try:
            pd.compress_all(bad, 500)
            ok = True
        except Exception as e:  # pragma: no cover
            ok = False
            print("   异常:", type(e).__name__, e)
    check_("空/异常输入不炸", ok)

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
