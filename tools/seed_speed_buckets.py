#!/usr/bin/env python3
"""seed_speed_buckets.py —— **用生产请求日志**给 speed.json 的「按规模分桶」统计播种。

⭐ 为什么需要这个工具（2026-12-02 夜）：
   · 旧的 speed.json 里混着**桩测试的假样本**（假延迟 1~3ms + 故意失败）
     ⇒ deepseek 的成功率被算成 0.48 ⇒ 被 success_floor 降级
     ⇒ auto 连续 5 次选最慢的 glm-5.3（168~487 秒）。
   · 而「按 prompt 规模分桶」是**新**的统计维度 ⇒ 旧的扁平统计没法直接搬。

⇒ 所以：**从生产自己的日志重建**（日志是唯一可信的样本来源）
   · 只收 status=200 且 ms≥50 的行（⇒ 排除桩测试行）
   · ok      = 上游**返回了内容**（answer_chars>0 或有 tool_calls）
               ⇒ 「用文本回答」**不再**被当成失败（旧口径只认 tool_calls）
   · tool_ok = 有 tool_calls（只用于质量观察，不参与速度排序）

⚠️ **默认干跑**（只打印要写什么）⇒ `--apply` 才真的写文件（写前自动备份）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_speed as SPEED  # noqa: E402

DEFAULT_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")
DEFAULT_OUT = os.path.expanduser("~/.local/share/polymas-openai/speed.json")


def collect(log_path: str) -> list[tuple]:
    """⇒ 从日志里抽样本 [(model, seconds, ok, tool_ok, prompt_chars)]。"""
    out = []
    try:
        with open(log_path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError as e:
        raise SystemExit(f"读不到日志 {log_path}: {e}")
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("event") != "request" or r.get("status") != 200:
            continue
        up = str(r.get("upstream") or "").strip()
        if not up:
            continue
        try:
            ms = float(r.get("ms") or 0)
        except Exception:
            continue
        if ms < 50:
            continue          # 桩测试行（假延迟 1~3ms）
        ans = int(r.get("answer_chars") or 0)
        tc = int(r.get("tool_calls") or 0)
        ok = bool(ans > 0 or tc > 0)
        tool_ok = bool(tc > 0)
        out.append((up, ms / 1000.0, ok, tool_ok, int(r.get("prompt_chars") or 0)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--apply", action="store_true", help="真的写文件（默认只干跑）")
    args = ap.parse_args()

    samples = collect(args.log)
    if not samples:
        print("日志里没有可用样本")
        return 1
    print(f"样本 {len(samples)} 条 ⇒ 目标 {args.out}")
    with tempfile.TemporaryDirectory() as td:
        tmp = os.path.join(td, "speed.json")
        reg = SPEED.SpeedRegistry(path=tmp)
        for m, sec, ok, tool_ok, pc in samples:
            reg.record(m, sec, ok=ok, tool_ok=tool_ok, prompt_chars=pc)
        stats = reg.snapshot()

    print()
    print("%-24s %-10s %4s %4s %10s" % ("模型", "规模桶", "n", "ok", "EMA(s)"))
    for m in sorted(stats):
        st = stats[m]
        buckets = st.get("buckets") or {}
        for b in sorted(buckets, key=lambda x: int(x)):
            bk = buckets[b]
            print("%-24s %-10s %4s %4s %10.2f" % (
                m, SPEED.bucket_label(int(b)), bk.get("n"), bk.get("ok"),
                bk.get("ema", 0.0)))
        print("%-24s %-10s %4s %4s %10.2f" % (
            m, "(全局)", st.get("n"), st.get("ok"), st.get("ema", 0.0)))

    if not args.apply:
        print()
        print("（干跑）加 --apply 才写入")
        return 0

    bak = args.out + ".bak-seeded-" + str(int(os.path.getmtime(args.out)) if os.path.exists(args.out) else 0)
    if os.path.exists(args.out):
        shutil.copy2(args.out, bak)
        print(f"已备份 {bak}")
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"saved_at": __import__("time").time(), "stats": stats},
                  f, ensure_ascii=False, indent=2)
    print(f"已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
