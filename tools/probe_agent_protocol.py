#!/usr/bin/env python3
"""probe_agent_protocol.py —— 量「上游肯不肯照 agent 协议吐 JSON」的**照做率**。

⭐ 为什么要量这个：
   上游 polymas **不支持原生 tool_calls**（实测 6 种传法全部无效），
   ⇒ 要做 agent 只能走 aixueban 那套「**提示词逼 JSON → 翻成 tool_calls**」的路线。
   ⇒ 这条路线成不成立，**只取决于一件事**：上游肯不肯照协议吐 JSON。
   ⇒ 光看一次成功不算数（模型是概率性的）⇒ 必须**多次采样**量照做率。

⭐⭐ **探针必须用网关的**真**模板**（`polymas_agent.build_agent_question`），
   不能自己另写一份 —— 第一版就是自写模板，量出 7/8，
   而网关真模板因为把「直接给出最终回答（action=final）」放错位置（首轮）
   ⇒ 实测 0/1 ⇒ **差的就是这一句**。
   ⇒ 装置要测**真东西**，否则量的是另一个装置。

⭐⭐⭐ **两种模式**（2026-12-01 加）：
   `--mode agent`（**默认**）：直接把**真 agent 请求**（带 `tools`）发给网关
       ⇒ 量的是**整条链**：拼提示词 → 上游 → 解析 → 翻 tool_calls。
       ⇒ 客户端真正看到的就���这个。
   `--mode direct`：把**渲染好的提问**当普通 user 消息发（不带 tools）
       ⇒ 只量「上游吐不吐 JSON」这一环（历史对照用）。

⭐⭐⭐⭐ **清单规模是变量**（2026-12-01 加）：
   aixueban 那边有同向实测：**清单越长照做率越低**
   （1818 字 10/10 vs 4178 字 2/10）
   ⇒ 只用 2 个小工具量出来的照做率**不能迁移**到 opencode 的 12 工具场景。
   ⇒ `--tools` 可选：`small`（2 个）/ `opencode`（真实 12 个）/ `synthetic:N`（N 个）

跑法：
    python3 tools/probe_agent_protocol.py --models netsec-glm,netsec-qwen --n 4
    python3 tools/probe_agent_protocol.py --tools opencode --n 6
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

import polymas_openai as P  # noqa: E402,F401  （确保包可导入）
import polymas_agent as AG  # noqa: E402

from fixtures.tool_manifests import (  # noqa: E402
    small_tools, opencode_tools, synthetic_tools, manifest_stats, load_service_env,
)


def build_prompt(task: str, tools) -> str:
    """⭐ **用网关的真模板**（`polymas_agent.build_agent_question`）。

    ⚠️ 第一版这里自写了一份模板 ⇒ 量出 7/8，
    而网关真模板（首轮误加了「直接给出最终回答（action=final）」）实测 0/1
    ⇒ **装置测的不是真东西**。⇒ 必须共用同一份。
    """
    msgs = [{"role": "user", "content": task}]
    return AG.build_agent_question(msgs, tools, task)


def first_json_object(text: str) -> dict | None:
    """从答案里**抽取第一个平衡的 JSON 对象**。

    ⚠️ 必须这么抽，不能直接 `json.loads(整段)`：
       polymas 的答案**总是**带一个尾巴
       `<br/><span style="color: #C9CDD4;">（AI生成）</span>`
       ⇒ 整段直接 loads 会报「Extra data」。
    """
    s = text.find("{")
    if s < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(s, len(text)):
        c = text[i]
        if in_str:
            if esc:
                if c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[s:i + 1])
                except Exception:
                    return None
    return None


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 区间（比例的 95% CI）—— 小样本下比正态近似稳。"""
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return (max(0.0, c - h), min(1.0, c + h))


def resolve_tools(spec: str):
    if spec == "small":
        return small_tools()
    if spec == "opencode":
        return opencode_tools()
    if spec.startswith("synthetic:"):
        return synthetic_tools(int(spec.split(":", 1)[1]))
    # 允许直接给个文件路径
    if os.path.exists(spec):
        with open(spec, encoding="utf-8") as f:
            return json.load(f)
    raise SystemExit(f"未知的 --tools：{spec}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="netsec-glm,netsec-qwen")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--url", default="http://127.0.0.1:8402/v1/chat/completions")
    ap.add_argument("--task", default="读取 /tmp/pm/agent_test.txt 并告诉我里面的内容")
    ap.add_argument("--mode", choices=["agent", "direct"], default="agent")
    ap.add_argument("--tools", default="small",
                    help="small | opencode | synthetic:N | <json 文件路径>")
    ap.add_argument("--stream", action="store_true",
                    help="走流式（客户端真用的路径）")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "probe_agent_protocol.py")

    key = ""
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                key = line.split("=", 1)[1].strip()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    # ⭐ 先加载**服务端 env** ⇒ 本地渲染 == 服务端渲染（否则报告的长度是假的）
    load_service_env()
    tools = resolve_tools(args.tools)
    st = manifest_stats(tools)
    prompt = build_prompt(args.task, tools)

    print("=" * 74)
    print("agent 协议照做率探针（上游吐 JSON 的能力）")
    print("=" * 74)
    print(f"模式={args.mode}  清单={args.tools}  工具数={st['n']}  "
          f"原始 tools JSON={st['raw']} 字  渲染后清单={st['listing']} 字  "
          f"完整提问={len(prompt)} 字")

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    rows = []
    for model in models:
        ok_json = ok_tool = 0
        forms: dict[str, int] = {}
        for i in range(args.n):
            if args.mode == "agent":
                payload = {"model": model,
                           "messages": [{"role": "user", "content": args.task}],
                           "tools": tools,
                           "stream": bool(args.stream)}
                if args.stream:
                    payload["stream_options"] = {"include_usage": True}
            else:
                payload = {"model": model,
                           "messages": [{"role": "user", "content": prompt}],
                           "stream": False}
            req = urllib.request.Request(args.url, data=json.dumps(payload).encode(),
                                         headers=headers)
            t0 = time.time()
            raw = ""
            try:
                with urllib.request.urlopen(req, timeout=240) as r:
                    body = r.read().decode()
                if args.stream:
                    raw, tcs = _parse_sse(body)
                    form = "tool_calls" if tcs else ("no_json" if not raw else "text")
                    if tcs:
                        ok_json += 1
                        ok_tool += 1
                else:
                    j = json.loads(body)
                    ch = (j.get("choices") or [{}])[0]
                    msg = ch.get("message") or {}
                    tcs = msg.get("tool_calls") or []
                    raw = (msg.get("content") or "").strip()
                    if tcs:
                        form = "tool_calls"
                        ok_json += 1
                        ok_tool += 1
                    else:
                        obj = first_json_object(raw)
                        if obj is None:
                            form = "no_json"
                        elif obj.get("action") == "tool_call" and obj.get("tool"):
                            form = "tool_call"
                            ok_json += 1
                            ok_tool += 1
                        elif obj.get("action") == "final":
                            form = "final"
                            ok_json += 1
                        else:
                            form = f"other:{obj.get('action')}"
                            ok_json += 1
            except Exception as e:  # noqa: BLE001
                raw = f"__ERR__ {type(e).__name__}: {e}"
                form = "error"
            sec = round(time.time() - t0, 1)
            forms[form] = forms.get(form, 0) + 1
            rows.append({"model": model, "i": i + 1, "sec": sec, "form": form,
                         "raw": raw[:160]})
            print(f"  [{model} #{i+1}] {sec:>5}s  {form:<12} {raw[:70]!r}")
            time.sleep(2)

        lo, hi = wilson(ok_tool, args.n)
        print(f"\n  ⇒ {model}: 照做(action=tool_call) {ok_tool}/{args.n}"
              f" = {ok_tool/max(1,args.n):.0%}  Wilson95% [{lo:.0%}, {hi:.0%}]")
        print(f"     形态分布 {forms}")

    print("\n" + "=" * 74)
    tot = len(rows)
    tt = sum(1 for r in rows if r["form"] in ("tool_call", "tool_calls"))
    lo, hi = wilson(tt, tot)
    print(f"合计：照做 {tt}/{tot} = {tt/max(1,tot):.0%}  Wilson95% [{lo:.0%}, {hi:.0%}]")
    print("⇒ 「action=tool_call」的比例 ≈ 上游肯**真的去调工具**的比例")
    return 0


def _parse_sse(body: str) -> tuple[str, list]:
    """从 SSE 里抽 content 文本 + tool_calls（流式路径的判据）。"""
    text = []
    tcs: list = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if payload == "[DONE]":
            continue
        try:
            j = json.loads(payload)
        except Exception:
            continue
        for ch in (j.get("choices") or []):
            d = ch.get("delta") or {}
            if isinstance(d.get("content"), str):
                text.append(d["content"])
            if d.get("tool_calls"):
                tcs.extend(d["tool_calls"])
    return "".join(text).strip(), tcs


if __name__ == "__main__":
    sys.exit(main())
