#!/usr/bin/env python3
"""measure_raw_reasoning.py —— 从 trace 里量**原始**（未截断）思考长度。

⭐ 为什么需要它（2026-12-02）：
   网关现在会把思考链**截断**（`POLYMAS_MAX_REASONING_CHARS`，默认 3000）
   ⇒ **客户端看到的思考长度是被审查过的** ⇒ 拿它做 A/B 会**测不出**真实差异
   ⇒ 真实值只在 trace 里（`POLYMAS_TRACE_DIR` ⇒ `upstream.jsonl` 的
     `answer` 记录带 `reasoning` 字段 = **原样**的上游思考）。

用法：
    python3 tools/measure_raw_reasoning.py --trace-a /tmp/pm/trace_8403 \
        --trace-b /tmp/pm/trace_8404 --label-a A --label-b B
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def load(d: str) -> list[dict]:
    out: list[dict] = []
    p = os.path.join(d, "upstream.jsonl")
    if not os.path.exists(p):
        return out
    for line in open(p, encoding="utf-8"):
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("kind") != "answer":
            continue
        rsn = r.get("reasoning") or ""
        # ⭐ 有没有在思考里复述要输出的 JSON
        has_json = bool(rsn and '"action"' in rsn and '"tool_call"' in rsn)
        out.append({"raw_len": len(rsn), "answer_len": r.get("len") or 0,
                    "has_json_rehearsal": has_json,
                    "json_at": rsn.find('"action"') if has_json else -1})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace-a", required=True)
    ap.add_argument("--trace-b", required=True)
    ap.add_argument("--label-a", default="A")
    ap.add_argument("--label-b", default="B")
    ap.add_argument("--out", default="/tmp/pm/raw_reasoning.json")
    a = ap.parse_args()

    data = {"A": load(a.trace_a), "B": load(a.trace_b)}
    print("=" * 70)
    print("原始思考长度（trace 实测，未经截断）")
    print("=" * 70)
    for arm, label, d in (("A", a.label_a, a.trace_a), ("B", a.label_b, a.trace_b)):
        xs = data[arm]
        n = len(xs)
        if not n:
            print(f"{label:12} （trace 里没有 answer 记录：{d}）")
            continue
        lens = [x["raw_len"] for x in xs]
        k = sum(1 for x in xs if x["has_json_rehearsal"])
        lo, hi = wilson(k, n)
        med = statistics.median(lens)
        print(f"{label:12} n={n}  原始思考 中位 {med:.0f} 字  最大 {max(lens)} 字")
        print(f"{'':12} 含 JSON 复述 {k}/{n} = {k/max(1,n):.0%}  "
              f"Wilson95% [{lo:.0%}, {hi:.0%}]")
        print(f"{'':12} 各次长度 {sorted(lens)}")
    if data["A"] and data["B"]:
        ma = statistics.median([x["raw_len"] for x in data["A"]])
        mb = statistics.median([x["raw_len"] for x in data["B"]])
        print(f"\n⇒ 中位差：{a.label_a} {ma:.0f} 字 vs {a.label_b} {mb:.0f} 字")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"明细 → {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
