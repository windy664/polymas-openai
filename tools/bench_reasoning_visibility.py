#!/usr/bin/env python3
"""bench_reasoning_visibility.py —— **量「网关把 thinking 吞了多少」**。

⭐⭐⭐ **判据**（2026-12-02 用户提问驱动）：
   「网关会不会把 thinking 吞一半？」——
   要回答它，必须拿到**同一个响应**的两份：
     · **上游原始 thinking**（trace ⇒ 逐字可比）；
     · **客户端实际收到的 thinking**（SSE 的 reasoning_content）。

⚠️⚠️ **必须同响应对账**：拿两次请求比会得出假结论（上游同一个 prompt
   两次能差 40%+）⇒ 每轮都等 trace 里**多出一条新记录**再读。

用法：
    python3 tools/bench_reasoning_visibility.py --url http://127.0.0.1:8414/v1/chat/completions \
        --trace-dir /tmp/pm/tr14 --reps 5
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_agent as AGENT  # noqa: E402

TOOLS = [{
    "type": "function",
    "function": {
        "name": "read",
        "description": "读取一个文件的内容，返回文件文本。",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "文件路径"}},
            "required": ["path"],
        },
    },
}]

QUESTION = ("请先读一下 /etc/hostname 这个文件，"
             "然后告诉我你读到了什么；如果读不到就说明原因。")


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    try:
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def trace_count(path: str) -> int:
    p = os.path.join(path, "upstream.jsonl")
    if not os.path.exists(p):
        return 0
    n = 0
    for line in open(p, encoding="utf-8"):
        if line.strip():
            n += 1
    return n


def trace_records(path: str) -> list[dict]:
    p = os.path.join(path, "upstream.jsonl")
    out = []
    if not os.path.exists(p):
        return out
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def stream_once(url: str, key: str, model: str, timeout: int = 300) -> dict:
    """⇒ 发一个流式 agent 请求，收客户端看到的 thinking / 正文。"""
    import urllib.request
    payload = {"model": model, "stream": True,
               "messages": [{"role": "user", "content": QUESTION}],
               "tools": TOOLS}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers)
    reasoning: list[str] = []
    content: list[str] = []
    with urllib.request.urlopen(req, timeout=timeout) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            body = line[5:].strip()
            if body == "[DONE]":
                break
            try:
                ev = json.loads(body)
            except ValueError:
                continue
            for ch in (ev.get("choices") or []):
                d = ch.get("delta") or {}
                if d.get("reasoning_content"):
                    reasoning.append(d["reasoning_content"])
                if d.get("content"):
                    content.append(d["content"])
    return {"reasoning": "".join(reasoning), "content": "".join(content)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8402/v1/chat/completions")
    ap.add_argument("--model", default="auto")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--trace-dir", default="")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "bench_reasoning_visibility.py")

    key = api_key()
    rows = []
    for i in range(args.reps):
        before = trace_count(args.trace_dir) if args.trace_dir else 0
        got = stream_once(args.url, key, args.model)
        vis = got["reasoning"]
        raw = ""
        if args.trace_dir:
            # ⚠️ **等 trace 真的多出一条**（否则会拿上一轮的原文来对账 ⇒ 假结论）
            deadline = time.time() + 15
            while time.time() < deadline and trace_count(args.trace_dir) <= before:
                time.sleep(0.2)
            recs = [r for r in trace_records(args.trace_dir)
                    if r.get("kind") == "reasoning"]
            raw = (recs[-1].get("text") or "") if recs else ""
        m = AGENT.REASONING_JSON_RE.search(raw) if raw else None
        marker_pos = m.start() if m else -1
        nonstream = AGENT.sanitize_reasoning(raw)
        rows.append({
            "raw": len(raw), "vis": len(vis), "marker_pos": marker_pos,
            "lost": max(0, len(raw) - len(vis)),
            "nonstream": len(nonstream),
            "tail": vis[-40:] if vis else "",
        })
        r0 = rows[-1]
        print("  #%d 上游原始 %5d | 客户端 %5d | 吞掉 %4d | JSON标记位置 %5s"
              " | 非流式会给 %5d | 尾=%r"
              % (i + 1, r0["raw"], r0["vis"], r0["lost"],
                 r0["marker_pos"], r0["nonstream"], r0["tail"]), flush=True)

    print("\n" + "=" * 78)
    tr = sum(r["raw"] for r in rows)
    tv = sum(r["vis"] for r in rows)
    tn = sum(r["nonstream"] for r in rows)
    print("上游原始合计 %d 字 | 客户端（流式）合计 %d 字 ⇒ 可见 %.1f%%"
      % (tr, tv, (tv / tr * 100) if tr else 0))
    print("非流式路径会给 %d 字 ⇒ 流式比非流式少 %.1f%%"
      % (tn, ((tn - tv) / tn * 100) if tn else 0))
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
