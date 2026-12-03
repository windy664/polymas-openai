#!/usr/bin/env python3
"""ab_agent_tool_hint.py —— 「什么时候必须调工具」提示段的**同窗 A/B**。

⭐ 为什么必须同窗交错（而不是先后跑两批）：
   2026-12-01 实测记录的两条血泪：
     ① **跨批次的数字不能比** —— 同一道题同一个二进制，失败率从 67% 漂到 17%
        （上游在退化）⇒ A 批和 B 批不在同一时间窗 ⇒ 差异可能全是漂移。
     ② **臂顺序效应** —— 固定顺序（BASE→ENC2→PROD）时最后一个臂系统性占优
        ⇒ 换拉丁方轮换后差异归零。

⇒ 本脚本：**同一个时间窗内交错**，且**每轮轮换 A/B 顺序**（round-robin 拉丁方）。
⇒ 两臂跑**同一份代码**，只差一个环境变量开关 ⇒ 只可能是开关的功劳。

用法：
    # 两臂两个实例（同代码，只差 POLYMAS_AGENT_TOOL_HINT）
    python3 tools/ab_agent_tool_hint.py \
        --url-a http://127.0.0.1:8403 --url-b http://127.0.0.1:8404 \
        --task "/home/user/Projects/Youer 这是一个什么项目" --models cs,math --n 4
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools, manifest_stats  # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def fisher_p(a: int, b: int, c: int, d: int) -> float:
    """2×2 Fisher 精确检验（双尾）。

    表格 [[a,b],[c,d]]：a=A臂成功 b=A臂失败 c=B臂成功 d=B臂失败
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


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def one_call(url: str, model: str, tools: list, task: str, key: str) -> tuple[str, str]:
    """⇒ (形态, 摘要)。形态 ∈ tool_calls / final / no_json / error:xx"""
    payload = {"model": model, "messages": [{"role": "user", "content": task}],
               "tools": tools}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            j = json.loads(r.read().decode())
        ch = (j.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        if msg.get("tool_calls"):
            tc = msg["tool_calls"][0]["function"]
            return ("tool_calls", f'{tc.get("name")} {str(tc.get("arguments"))[:100]}')
        txt = (msg.get("content") or "").strip()
        if ch.get("finish_reason") == "tool_calls":
            return ("tool_calls", str(txt)[:100])
        return ("final" if txt else "no_json", txt[:120])
    except Exception as e:  # noqa: BLE001
        return (f"error:{type(e).__name__}", str(e)[:120])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True, help="A 臂（基线）")
    ap.add_argument("--url-b", required=True, help="B 臂（带开关）")
    ap.add_argument("--label-a", default="A(基线)")
    ap.add_argument("--label-b", default="B(带规则)")
    ap.add_argument("--models", default="cs,math")
    ap.add_argument("--n", type=int, default=4)
    ap.add_argument("--task", default="/home/user/Projects/Youer 这是一个什么项目")
    ap.add_argument("--out", default="/tmp/pm/ab_tool_hint.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(a, "url", ""), "ab_agent_tool_hint.py")

    key = api_key()
    tools = opencode_tools()
    st = manifest_stats(tools)
    models = [m.strip() for m in a.models.split(",") if m.strip()]

    print("=" * 74)
    print(f"同窗交错 A/B（每轮轮换臂顺序）  任务：{a.task}")
    print("=" * 74)
    print(f"清单：{st['n']} 个工具，渲染后 {st['listing']} 字")

    arms = {"A": (a.url_a, a.label_a), "B": (a.url_b, a.label_b)}
    res: dict[str, list[tuple[str, str, str]]] = {"A": [], "B": []}
    rows = []
    rnd = 0
    for model in models:
        for i in range(a.n):
            # ⭐ 轮换臂顺序：偶数轮 A 先、B 先交替 ⇒ 消掉「最后一个臂占优」
            order = ("A", "B") if (rnd % 2 == 0) else ("B", "A")
            for arm in order:
                url, label = arms[arm]
                t0 = time.time()
                form, detail = one_call(url, model, tools, a.task, key)
                sec = round(time.time() - t0, 1)
                res[arm].append((model, form, detail))
                rows.append({"arm": arm, "label": label, "model": model,
                             "i": i + 1, "order_pos": order.index(arm),
                             "sec": sec, "form": form, "detail": detail})
                print(f"  r{rnd} [{model} #{i+1}] {arm}({label}) {sec:>5}s  "
                      f"{form:<12} {detail[:80]}")
                time.sleep(1.5)
            rnd += 1

    def stats(arm: str):
        xs = res[arm]
        n = len(xs)
        k = sum(1 for _, f, _ in xs if f == "tool_calls")
        return n, k

    nA, kA = stats("A")
    nB, kB = stats("B")
    print("\n" + "=" * 74)
    for arm, (n, k) in (("A", (nA, kA)), ("B", (nB, kB))):
        lo, hi = wilson(k, n)
        print(f"{arms[arm][1]:14} 照做 {k}/{n} = {k/max(1,n):.0%}  Wilson95% [{lo:.0%}, {hi:.0%}]")
    p = fisher_p(kA, nA - kA, kB, nB - kB)
    print(f"\nFisher 精确检验 p = {p:.4f}"
          f"  {'⇒ 差异显著' if p < 0.05 else '⇒ 差异不显著（样本不够/没差别）'}")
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
