#!/usr/bin/env python3
"""bench_agent_latency.py —— **同窗交错**测 agent 路径的延迟（按上游模型/链路）。

⭐ 为什么必须「同窗交错」而不是先后跑两批：
   ① **跨批次的数字不能比**（2026-12-01 实测：同一道题同一二进制，
      失败率能从 67% 漂到 17% ⇒ 上游在退化）
   ② **臂顺序效应**（固定顺序时最后一个臂系统性占优）

   ⇒ 本脚本：**每一轮把各模型挨个跑一遍**（round-robin），
     ⇒ 所有模型共享同一个时间窗 ⇒ 延迟可横向比。

⭐ 它测的**不是**普通聊天延迟，而是 **agent 路径**的延迟
   （带 tools ⇒ 拼协议提示词 ⇒ 上游吐 JSON ⇒ 网关翻 tool_calls）
   ⚠️ agent 路径有个特殊性质（实测自代码）：
      **流式也是缓冲上游内容再解析** ⇒ 首字节延迟 = 整个上游答复时间
      ⇒ **流式在 agent 路径下没有延迟优势**（普通聊天路径才有）

跑法：
    python3 tools/bench_agent_latency.py --models netsec-glm,netsec-qwen,netsec-doubao,cs,math --n 5
"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools  # noqa: E402

DEFAULT_TASK = "读取 /tmp/pm/agent_test.txt 并告诉我里面的内容"


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def one(url: str, model: str, tools: list, task: str, key: str, stream: bool) -> dict:
    payload = {"model": model, "messages": [{"role": "user", "content": task}],
               "tools": tools, "stream": stream}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    t0 = time.time()
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        body = r.read().decode()
    total = time.time() - t0
    # agent 路径：非流式 ⇒ finish_reason=tool_calls；流式 ⇒ 找 tool_calls 帧
    got_call = ("tool_calls" in body) if stream else ("tool_calls" in body)
    # ⭐⭐ **工具选对没有**（2026-12-02 加）：只判「有没有 tool_calls」不够
    #   —— 上游可能调了**错的那个工具**（该 read 调了 grep）⇒ 那也是「不好用」。
    tool = ""
    try:
        j = json.loads(body)
        tcs = ((j.get("choices") or [{}])[0].get("message") or {}).get("tool_calls") or []
        if tcs:
            tool = str((tcs[0].get("function") or {}).get("name") or "")
    except Exception:
        tool = ""
    return {"total": total, "tool_call": got_call, "bytes": len(body), "tool": tool}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8402/v1/chat/completions")
    ap.add_argument("--models", default="netsec-glm,netsec-qwen,netsec-doubao,cs,math")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--task", default=DEFAULT_TASK)
    ap.add_argument("--out", default="/tmp/pm/agent_latency.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(a, "url", ""), "bench_agent_latency.py")

    key = api_key()
    tools = opencode_tools()
    models = [m.strip() for m in a.models.split(",") if m.strip()]

    print("=" * 80)
    print(f"agent 路径延迟 · 同窗交错  模型={models}  n={a.n}/臂  "
          f"任务=「{a.task}」")
    print("=" * 80)

    rows = []
    for r in range(a.n):
        for model in models:          # ⭐ 每一轮都挨个跑 ⇒ 同窗
            try:
                d = one(a.url, model, tools, a.task, key, False)
            except Exception as e:  # noqa: BLE001
                d = {"total": float("nan"), "tool_call": False,
                     "bytes": 0, "err": f"{type(e).__name__}: {e}"[:80]}
            rows.append({"round": r + 1, "model": model, **d})
            print(f"  r{r+1} {model:16} {d['total']:6.1f}s  "
                  f"tool_call={d['tool_call']}")
            time.sleep(1.0)

    print("\n" + "=" * 80)
    print(f"{'模型':<18}{'n':<4}{'中位':<9}{'均值':<9}{'最小':<9}{'最大':<9}照做  工具")
    summary = {}
    for model in models:
        xs = [x for x in rows if x["model"] == model]
        secs = [x["total"] for x in xs if x["total"] == x["total"]]
        if not secs:
            continue
        tc = sum(1 for x in xs if x["tool_call"])
        tools_used = [x.get("tool") or "-" for x in xs]
        summary[model] = {"n": len(secs), "median": st.median(secs),
                          "mean": round(st.mean(secs), 2),
                          "min": min(secs), "max": max(secs), "tool_calls": tc,
                          "tools_used": tools_used}
        print(f"{model:<18}{len(secs):<4}{st.median(secs):<9.1f}"
              f"{st.mean(secs):<9.1f}{min(secs):<9.1f}{max(secs):<9.1f}"
              f"{tc}/{len(xs):<4} {tools_used}")

    # 相对最快的那一臂
    if summary:
        fastest = min(summary.items(), key=lambda kv: kv[1]["median"])
        print(f"\n最快：{fastest[0]}（中位 {fastest[1]['median']:.1f}s）")
        for m, s in summary.items():
            print(f"  {m:18} 是最快臂的 {s['median']/fastest[1]['median']:.2f}×")

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"task": a.task, "n": a.n, "summary": summary, "rows": rows},
                  f, ensure_ascii=False, indent=2)
    print(f"\n明细 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
