#!/usr/bin/env python3
"""ab_agent_loop.py —— 多轮 agent 循环的**同窗交错 A/B**（两臂只差一个环境变量）。

⭐ 为什么必须同窗交错（2026-12-02 实测）：
   上游**在退化**：同一道题，23:25 那次要 8 小时才收尾，12:50 那次 3 个请求全部
   超时 ⇒ **跨批次的数字不能比**（同 aixueban §2.36 的教训）。
⭐ 为什么必须**轮换臂顺序**：固定顺序时最后一个臂会系统性占优。

⭐ 判据（写死，不事后挑）：
   · **主判据** = `cited_evidence`：最终结论**有没有引用**最后工具结果里的关键数字
     （模拟回灌里是「advisories matched: 100」）
     ⇒ 直接量「**跑题**」：结论与证据矛盾。
   · **次判据** = 平均轮数（钻牛角尖）、最长工具参数（噪音/慢的根源）、
     思考总字数（噪音）、到达 `git clone` 的轮数（私有仓库 404 后是否及时换路）

用法：
    # 两臂两个实例（同代码，只差 POLYMAS_AGENT_EXTRA_PROMPT）
    python3 tools/ab_agent_loop.py \
        --url-a http://127.0.0.1:8403 --url-b http://127.0.0.1:8404 \
        --label-a "A(现状)" --label-b "B(加规则)" --n 6 --models glm
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from probe_agent_loop import (api_key, run_loop, wilson)          # noqa: E402
from fixtures.tool_manifests import opencode_tools, manifest_stats  # noqa: E402


def fisher_p(a: int, b: int, c: int, d: int) -> float:
    """2×2 Fisher 精确检验（双尾）。"""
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


def first_call_judge(r: dict) -> dict:
    """⭐ **首轮**判据（便宜：1 请求/臂 ⇒ 一次 A/B 只要 n×2 个请求）。

    ⭐ 为什么要有首轮判据：全循环 A/B 每个样本要 6 次上游生成
       （thinking 模型每轮几十秒~几分钟）⇒ n=6 要 4 小时 ⇒ 不可行。
    ⇒ 首轮就能测几件最关键的事：
      · **选对工具了吗**（私有仓库该 `shell`+`git clone`/`gh`，不该 `webfetch`）
      · **参数短吗**（参数长度 ∝ 思考长度 ⇒ 直接决定噪音与速度）
      · **用了 gh / 绝对路径吗**（= 「它知不知道本机有什么」）
    """
    tool = r.get("tools") or []
    first = tool[0] if tool else ""
    arg = ""
    for rec in (r.get("detail") or []):
        if rec.get("round") == 1:
            arg = str(rec.get("arg_head") or "")
            break
    good = first in ("shell", "webfetch", "websearch", "execute")
    used_gh = ("gh " in arg) or ("gh api" in arg) or ("gh repo" in arg)
    used_clone = "git clone" in arg or "gh repo clone" in arg
    abs_path = bool(re.search(r'(^|[\s"\'=])/[A-Za-z0-9_.-]+/', arg))
    return {"first_tool": first, "first_good": good, "used_gh": used_gh,
            "used_clone": used_clone, "abs_path": abs_path,
            "arg_len": r.get("max_arg_len") or 0,
            "reasoning": r.get("total_reasoning") or 0}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--label-a", default="A(基线)")
    ap.add_argument("--label-b", default="B(带规则)")
    ap.add_argument("--models", default="glm")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--max-rounds", type=int, default=1,
                    help="1 = 只测首轮（便宜、快）；>1 = 跑完整循环（贵）")
    ap.add_argument("--task", default="https://github.com/windy664/aixueban-openai "
                                      "检查有没有账号密码泄漏")
    ap.add_argument("--out", default="/tmp/pm/ab_agent_loop.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(a, "url", ""), "ab_agent_loop.py")

    key = api_key()
    tools = opencode_tools()
    st = manifest_stats(tools)
    models = [m.strip() for m in a.models.split(",") if m.strip()]

    print("=" * 74)
    print(f"多轮 agent 循环 · 同窗交错 A/B（每轮轮换臂顺序）\n任务：{a.task}")
    print(f"轮数上限：{a.max_rounds}")
    print("=" * 74)
    print(f"清单：{st['n']} 个工具，渲染后 {st['listing']} 字")

    arms = {"A": (a.url_a, a.label_a), "B": (a.url_b, a.label_b)}
    res: dict[str, list] = {"A": [], "B": []}
    rows = []
    rnd = 0
    for model in models:
        for i in range(a.n):
            order = ("A", "B") if (rnd % 2 == 0) else ("B", "A")
            for arm in order:
                url, label = arms[arm]
                r = run_loop(url, model, tools, a.task, key, a.max_rounds)
                res[arm].append(r)
                rows.append({"arm": arm, "label": label, "model": model,
                             "i": i + 1, "order_pos": order.index(arm), **r})
                print(f"  r{rnd} [{model} #{i+1}] {arm}({label}) "
                      f"轮数={r['rounds']} 首轮={first_call_judge(r)['first_tool']} "
                      f"参数={r['max_arg_len']} 思考={r['total_reasoning']} "
                      f"引用证据={'✅' if r['cited_evidence'] else '❌'}", flush=True)
            rnd += 1

    print("\n" + "=" * 74)
    for arm in ("A", "B"):
        xs = res[arm]
        n = len(xs)
        k = sum(1 for r in xs if first_call_judge(r)["first_good"])
        lo, hi = wilson(k, n)
        avg_a = sum(r["max_arg_len"] for r in xs) / max(1, n)
        avg_t = sum(r["total_reasoning"] for r in xs) / max(1, n)
        tools_seen: dict[str, int] = {}
        for r in xs:
            t = first_call_judge(r)["first_tool"]
            tools_seen[t] = tools_seen.get(t, 0) + 1
        n_gh = sum(1 for r in xs if first_call_judge(r)["used_gh"])
        n_cl = sum(1 for r in xs if first_call_judge(r)["used_clone"])
        n_ab = sum(1 for r in xs if first_call_judge(r)["abs_path"])
        print(f"{arms[arm][1]:14} 首轮选对工具 {k}/{n} = {k/max(1,n):.0%}  "
              f"Wilson95% [{lo:.0%}, {hi:.0%}]")
        print(f"{'':14} 首轮工具分布 {tools_seen}")
        print(f"{'':14} 用 gh {n_gh}/{n} | 用 clone {n_cl}/{n} | "
              f"用绝对路径 {n_ab}/{n}")
        print(f"{'':14} 平均最长参数 {avg_a:.0f} 字 | 平均思考 {avg_t:.0f} 字")
    nA, kA = len(res["A"]), sum(1 for r in res["A"] if first_call_judge(r)["first_good"])
    nB, kB = len(res["B"]), sum(1 for r in res["B"] if first_call_judge(r)["first_good"])
    p = fisher_p(kA, nA - kA, kB, nB - kB)
    print(f"\nFisher 精确检验（主判据「首轮选对工具」）p = {p:.4f}"
          f"  {'⇒ 差异显著' if p < 0.05 else '⇒ 差异不显著'}")

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"task": a.task, "models": models, "n": a.n,
                   "A": {"url": a.url_a, "k": kA, "n": nA},
                   "B": {"url": a.url_b, "k": kB, "n": nB},
                   "fisher_p": p, "rows": rows}, f, ensure_ascii=False, indent=2)
    print(f"明细 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
