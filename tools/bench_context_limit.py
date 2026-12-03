#!/usr/bin/env python3
"""bench_context_limit.py —— **压测上游到底能吃多长上下文**（决定网关预算与 opencode 的 limit）。

⭐⭐ **为什么必须实测**（2026-12-02 用户提问驱动）：
   opencode 的 **auto-compact / 自动分块** 取决于它**声明的** context 上限
   ⇒ 网关侧的历史预算必须和上游真实承受力**对齐** ⇒ 不实测就只能猜。

⭐⭐⭐ **判据不是「有没有报错」，而是「还能不能答对」**：
   历史里埋一个**针**（唯一编号），最后一轮问它
   ⇒ 答对 = 上游在那个长度上**真的读了历史**（而不是截断了/糊弄了）
   ⇒ 只看「200 OK」会把「上游默默丢掉前半段」当成通过（**判据自己会错**）。

用法：
    # 需要一个**不截断历史**的实例（否则网关先把历史砍到 6000 字，测不到上游极限）
    POLYMAS_MAX_CONTEXT_CHARS=1000000 POLYMAS_ADDR=127.0.0.1:8412 ... python3 polymas_openai.py
    python3 tools/bench_context_limit.py --url http://127.0.0.1:8412/v1/chat/completions
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools  # noqa: E402

#: 历史长度档位（字符）
SIZES = [2000, 6000, 12000, 24000, 48000, 96000]


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def build_history(n_chars: int, needle: str) -> list[dict]:
    """造历史：填充 + 一条含**针**的消息（放在**开头**，模拟「早期信息」）"""
    filler = "这是一段用于压测上下文长度的填充内容，讨论网络空间安全的基本概念与实践方法。"
    msgs = [{"role": "assistant", "content": f"早先提到过一个编号：{needle}"},
            {"role": "user", "content": filler * 40}]
    size = len(msgs[1]["content"])
    while size < n_chars:
        msgs.append({"role": "user" if len(msgs) % 2 else "assistant",
                     "content": filler * 20})
        size += len(msgs[-1]["content"])
    return msgs


def one(url: str, model: str, messages: list[dict], key: str,
        tools: list | None, timeout: int = 300) -> dict:
    payload = {"model": model, "messages": messages, "stream": False}
    if tools:
        payload["tools"] = tools
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
        sec = round(time.time() - t0, 1)
        try:
            j = json.loads(body)
        except Exception:
            return {"sec": sec, "ok": False, "err": "bad_json", "text": body[:200]}
        ch = (j.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        txt = (msg.get("content") or "")
        if msg.get("tool_calls"):
            txt = "TOOLCALL:" + json.dumps(msg["tool_calls"], ensure_ascii=False)[:200]
        return {"sec": sec, "ok": True, "err": "", "text": txt[:400],
                "has_reasoning": bool(msg.get("reasoning_content"))}
    except Exception as e:  # noqa: BLE001
        return {"sec": round(time.time() - t0, 1), "ok": False,
                "err": f"{type(e).__name__}: {e}"[:160], "text": ""}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8402/v1/chat/completions")
    ap.add_argument("--model", default="auto")
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--agent", action="store_true", help="走 agent 路径（带 tools）")
    ap.add_argument("--out", default="/tmp/pm/ctx_limit.json")
    ap.add_argument("--sizes", default="",
                    help="逗号分隔的历史长度档位（覆盖默认 SIZES）")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "bench_context_limit.py")
    sizes = SIZES
    if args.sizes:
        sizes = [int(x) for x in args.sizes.replace(" ", "").split(",") if x]

    key = api_key()
    tools = opencode_tools() if args.agent else None
    rows = []
    print("=" * 88)
    print(f"上游上下文承压测试  model={args.model}  agent={args.agent}  "
          f"每档 {args.reps} 次")
    print("=" * 88)
    for size in sizes:
        for rep in range(args.reps):
            needle = f"PIN-{4821 + rep}"
            hist = build_history(size, needle)
            q = f"历史记录里提到的那个编号是多少？只回答编号本身。"
            msgs = hist + [{"role": "user", "content": q}]
            real = sum(len(m["content"]) for m in msgs)
            r = one(args.url, args.model, msgs, key, tools)
            found = needle.split("-")[1] in (r["text"] or "")
            rows.append({"size": size, "real_chars": real, "rep": rep,
                         "ok": r["ok"], "err": r["err"], "sec": r["sec"],
                         "needle_found": found, "text": r["text"][:120]})
            print(f"  历史 {real:>7}字  #{rep+1}  {r['sec']:>7}s  "
                  f"ok={r['ok']}  找到针={found}  {r['err'][:60]}")
            time.sleep(1)
    print("\n" + "=" * 88)
    print(f"{'历史字数':<12}{'n':<4}{'成功':<8}{'找到针':<10}{'中位秒':<9}")
    summary = {}
    for size in sizes:
        sub = [x for x in rows if x["size"] == size]
        if not sub:
            continue
        ok = sum(1 for x in sub if x["ok"])
        found = sum(1 for x in sub if x["needle_found"])
        secs = sorted(x["sec"] for x in sub)
        med = secs[len(secs) // 2]
        summary[size] = {"n": len(sub), "ok": ok, "found": found, "median": med}
        print(f"{size:<12}{len(sub):<4}{ok}/{len(sub):<6}{found}/{len(sub):<8}{med:<9.1f}")
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "summary": summary, "model": args.model,
                   "agent": args.agent}, f, ensure_ascii=False, indent=2)
    print(f"\n明细 → {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
