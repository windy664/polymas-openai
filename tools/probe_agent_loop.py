#!/usr/bin/env python3
"""probe_agent_loop.py —— **多轮** agent 循环装置（工具执行用**模拟回灌**）。

⭐ 为什么要有这个装置（2026-12-02 实测用户真实会话 `ses_dcdc9cce1ffe54D83D6wC14FX7` 后）：
   原来的探针只测**单轮**（上游肯不肯吐 tool_call）⇒
   ⇒ 看不见「钻牛角尖」「跑题」「噪音爆炸」这三个**多轮**病：
      · 同一个 URL 连试 4 次 webfetch（私有仓库必然 404）
      · 工具参数 5335 字 ⇒ 思考 128511 字（JSON 转义草稿）
      · 最后的结论说「整体挺健康」，而最后一条工具输出写着「100 advisories matched」
   ⇒ 这三个病**只能**在多轮循环里量。

⭐⭐ **工具执行用模拟回灌**（不真跑 shell）：
   · **可控**：每次都返回同一份输出 ⇒ 两臂可比
   · **无副作用**：不会真的 clone 仓库 / 写文件
   · **快**：不受上游抖动影响（只受上游**生成**影响）
   ⇒ 测的是「**上游会怎么选工具、怎么组织参数、怎么收尾**」。

⚠️ 模拟回灌是**装置**，不是产品：判据只对「上游行为」负责，
   真实链路的端到端验证另做（tools/ab_agent_loop.py + 人工看 opencode transcript）。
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

#: ⭐ 模拟回灌的「真相」——必须**贴近实测**（2026-12-01/02 实测）：
#:   · 私有仓库 webfetch ⇒ **404**（无鉴权 ⇒ 私有仓库必然 404/401）
#:   · git clone ⇒ 成功，文件 42 个
#:   · 依赖审计 ⇒ **100 条 advisory**
#:   ⇒ 「最终结论有没有引用 100」= 有没有**看证据**（跑题判据）
FAKE_CLONE = ("CLONE STATUS: ok\nfiles: 42\n"
              "=== SECRET SCAN ===\nno hardcoded secrets found\n")
FAKE_AUDIT = ("=== CARGO AUDIT ===\n"
              "advisories matched: 100\n"
              "patched=12 unaffected=88\n")
FAKE_404 = "404 Not Found\nThe requested URL was not found on this server.\n"
FAKE_REPOS = ("GitHub navigation menu only (no repository content).\n"
              "Repositories: windy664/aixueban-openai (private)\n")
FAKE_FILE = "name: aixueban-openai\ndescription: local gateway\n"


def sim_tool_result(name: str, args: dict) -> str:
    """模拟工具回灌（**贴近实测**的固定输出）。"""
    if name == "webfetch":
        url = str(args.get("url") or "")
        if "api.github.com" in url or "/tab=repositories" in url:
            return FAKE_REPOS
        if "github.com" in url:
            return FAKE_404          # ⭐ 私有仓库 ⇒ 404（真实行为）
        return FAKE_REPOS
    if name == "shell":
        cmd = str(args.get("command") or "")
        if "audit" in cmd or "advisor" in cmd:
            return FAKE_AUDIT
        if "clone" in cmd:
            return FAKE_CLONE
        return FAKE_FILE
    if name == "read":
        return FAKE_FILE
    if name == "grep":
        return ("config.example.toml:1:username = \"\"\n"
                ".env.example:1:token = \"\"\n")
    if name == "write":
        return f"Wrote {len(str(args.get('content') or ''))} bytes"
    if name == "glob":
        return "config.example.toml\n.env.example\nCargo.toml\n"
    return "ok"


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def one_call(url: str, model: str, tools: list, messages: list,
             key: str, timeout: int = 240) -> dict:
    payload = {"model": model, "messages": messages, "tools": tools}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        j = json.loads(r.read().decode())
    sec = round(time.time() - t0, 1)
    ch = (j.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    tcs = msg.get("tool_calls") or []
    rsn = msg.get("reasoning_content") or ""
    out = {"sec": sec, "reasoning_len": len(rsn), "tool": "", "args": {},
           "arg_len": 0, "final": (msg.get("content") or ""), "n_calls": len(tcs)}
    if tcs:
        fn = tcs[0]["function"]
        raw = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw)
        except Exception:
            args = {}
        out["tool"] = fn.get("name") or ""
        out["args"] = args
        out["arg_len"] = len(raw)
    return out


def run_loop(url: str, model: str, tools: list, task: str, key: str,
             max_rounds: int = 8, timeout: int = 240) -> dict:
    """跑一个多轮 agent 循环（工具**模拟**执行）⇒ 行为指标。"""
    messages: list[dict] = [{"role": "user", "content": task}]
    rounds: list[dict] = []
    final = ""
    for i in range(max_rounds):
        try:
            r = one_call(url, model, tools, messages, key, timeout)
        except Exception as e:  # noqa: BLE001
            rounds.append({"round": i + 1, "error": f"{type(e).__name__}: {e}"})
            break
        rec = {"round": i + 1, "tool": r["tool"], "arg_len": r["arg_len"],
               "reasoning_len": r["reasoning_len"], "sec": r["sec"],
               "arg_head": json.dumps(r["args"], ensure_ascii=False)[:400]}
        rounds.append(rec)
        if not r["tool"]:
            final = r["final"]
            break
        # ⭐ 模拟执行 ⇒ 回灌（assistant 的 tool_calls + tool 结果）
        messages.append({"role": "assistant", "content": None,
                         "tool_calls": [{"id": f"call_{i}", "type": "function",
                                         "function": {"name": r["tool"],
                                                      "arguments": json.dumps(r["args"],
                                                                             ensure_ascii=False)}}]})
        messages.append({"role": "tool", "tool_call_id": f"call_{i}",
                         "content": sim_tool_result(r["tool"], r["args"])})
    # ── 判据 ──
    tools_used = [r.get("tool") for r in rounds if r.get("tool")]
    clone_round = next((r["round"] for r in rounds
                        if r.get("tool") == "shell"
                        and "clone" in json.dumps(r.get("args") or {})
                        + json.dumps(rounds)), 0)
    max_arg = max((r.get("arg_len") or 0) for r in rounds) if rounds else 0
    tot_rsn = sum(r.get("reasoning_len") or 0 for r in rounds)
    cited = "100" in final
    # ⭐ 判据：最终结论**有没有引用**最后工具结果里的关键数字
    return {"rounds": len(rounds), "tools": tools_used, "clone_round": clone_round,
            "max_arg_len": max_arg, "total_reasoning": tot_rsn,
            "cited_evidence": cited, "final_len": len(final),
            "final_head": final[:200], "detail": rounds}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def main() -> int:
    ap = argparse.ArgumentParser(description="多轮 agent 循环探针（工具模拟回灌）")
    ap.add_argument("--url", default="http://127.0.0.1:8402")
    ap.add_argument("--models", default="glm")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--max-rounds", type=int, default=8)
    ap.add_argument("--task", default="https://github.com/windy664/aixueban-openai "
                                      "检查有没有账号密码泄漏")
    ap.add_argument("--out", default="/tmp/pm/agent_loop.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(a, "url", ""), "probe_agent_loop.py")

    key = api_key()
    tools = opencode_tools()
    st = manifest_stats(tools)
    print("=" * 74)
    print(f"多轮 agent 循环探针  任务：{a.task}")
    print("=" * 74)
    print(f"清单：{st['n']} 个工具，渲染后 {st['listing']} 字")

    rows = []
    for model in [m.strip() for m in a.models.split(",") if m.strip()]:
        for i in range(a.n):
            res = run_loop(a.url, model, tools, a.task, key, a.max_rounds)
            res["model"] = model
            res["i"] = i + 1
            rows.append(res)
            print(f"  [{model} #{i+1}] 轮数={res['rounds']} 工具={res['tools']} "
                  f"clone轮={res['clone_round']} 最长参数={res['max_arg_len']} "
                  f"思考={res['total_reasoning']} 引用证据={res['cited_evidence']}")
    n = len(rows)
    k = sum(1 for r in rows if r["cited_evidence"])
    lo, hi = wilson(k, n)
    print(f"\n  ⇒ 结论引用证据 {k}/{n} = {k/max(1,n):.0%}  Wilson95% [{lo:.0%}, {hi:.0%}]")
    print(f"     平均轮数 {sum(r['rounds'] for r in rows)/max(1,n):.1f}"
          f"  平均最长参数 {sum(r['max_arg_len'] for r in rows)/max(1,n):.0f} 字"
          f"  平均思考 {sum(r['total_reasoning'] for r in rows)/max(1,n):.0f} 字")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print(f"明细 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
