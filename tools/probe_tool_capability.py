#!/usr/bin/env python3
"""probe_tool_capability.py —— **逐个工具**量上游的调用能力。

⭐ 为什么必须单独做这个探针（2026-12-01 晚补的缺口）：
   之前的照做率探针（`probe_agent_protocol.py`）任务几乎都是「读文件」
   ⇒ 实际只测过 `read` 一个工具
   ⇒ `write` / `edit` / `shell` / `glob` / `execute` **一个都没测过**
   ⇒ 而「能不能调工具」和「能不能**正确调用某个工具**」是两件事：
       · 选错工具  ⇒ 客户端执行了但没达成意图
       · 参数不对  ⇒ **客户端根本执行不了**（缺必填字段 / 类型错 / 参数名不对）

⭐ 三个口径（分开报，不混成一个数）：
   ① **照做率**      —— 有没有出 tool_call
   ② **首选工具命中率** —— 出的工具 == 该任务的首选工具
   ③ **可接受工具命中率** —— 出的工具 ∈ 可接受集（含替代路径，
        例如「写文件」也可以用 shell 重定向）
   ④ **参数契约通过率** —— 出���的 arguments 符合**真实 schema**
        （必填字段在不在、类型对不对）
        ⇒ ⚠️ 这一条最容易坏，而且**完全静默**：
           客户端拿到一个缺字段的 arguments 会直接失败，不会有任何提示。

参数校验用的是**客户端真实 schema**（`tools/fixtures/opencode_tools.py`
= 抓 opencode 真实请求固化的）⇒ 不是我们想象的 schema。

跑法：
    python3 tools/probe_tool_capability.py --model cs --n 3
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

from fixtures.tool_manifests import opencode_tools  # noqa: E402

#: 每个用例：任务 + 首选工具 + 可接受工具集
#:
#: ⚠️ `accept` 里放的是**语义上等价的替代路径**，不是「随便什么都行」：
#:   「写文件」也可以用 shell 重定向 / execute ⇒ 算命中；
#:   但「读文件」任务里出 `websearch` ⇒ 不算。
CASES = [
    {"tool": "read", "task": "读取 /tmp/pm/t_read.txt 这个文件，告诉我里面的内容",
     "accept": {"read"}},
    {"tool": "write", "task": "新建文件 /tmp/pm/t_write.txt，内容写一行 hello-polymas",
     "accept": {"write", "shell", "execute"}},
    {"tool": "edit", "task": "把 /tmp/pm/t_edit.txt 里面的 OLD 改成 NEW",
     "accept": {"edit"}},
    {"tool": "shell", "task": "用 shell 执行一条命令：echo shell-ok",
     "accept": {"shell", "execute"}},
    {"tool": "glob", "task": "用 glob 找出 /tmp/pm 目录下所有 .txt 结尾的文件",
     "accept": {"glob"}},
    {"tool": "grep", "task": "用 grep 在 /tmp/pm 目录里搜 marker-8888 这个字符串",
     "accept": {"grep"}},
    {"tool": "execute", "task": "用 execute 跑一段 JavaScript，输出 2+3 的结果",
     "accept": {"execute"}},
    {"tool": "websearch", "task": "用 websearch 搜一下 polymas 是什么",
     "accept": {"websearch"}},
    {"tool": "webfetch", "task": "用 webfetch 抓取 https://example.com 的内容",
     "accept": {"webfetch"}},
]

#: 客户端侧工具（**不该由模型调**）⇒ 单独观察，**不计入判据**
CLIENT_ONLY = {"question", "skill", "subagent"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def schema_of(tools: list, name: str) -> dict:
    for t in tools:
        f = t.get("function", t)
        if f.get("name") == name:
            return f.get("parameters") or {}
    return {}


def check_params(args: dict, schema: dict) -> tuple[bool, list[str], list[str]]:
    """⇒ (致命问题列表为空?, 致命问题, 警告)。

    致命（客户端会执行失败）：缺必填字段、类型不对
    警告（可能执行失败）：schema 里没有的参数
    """
    fatal: list[str] = []
    warn: list[str] = []
    if not isinstance(args, dict):
        return (False, [f"arguments 不是对象（是 {type(args).__name__}）"], warn)
    props = schema.get("properties") or {}
    req = schema.get("required") or []
    for r in req:
        if r not in args:
            fatal.append(f"缺必填 `{r}`")
    for k, v in args.items():
        spec = props.get(k)
        if not isinstance(spec, dict):
            warn.append(f"未知参数 `{k}`")
            continue
        t = spec.get("type")
        ok = {
            "string": lambda x: isinstance(x, str),
            "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
            "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
            "boolean": lambda x: isinstance(x, bool),
            "array": lambda x: isinstance(x, list),
            "object": lambda x: isinstance(x, dict),
        }.get(t)
        if ok and not ok(v):
            fatal.append(f"`{k}` 应为 {t}（实为 {type(v).__name__}）")
    return (not fatal, fatal, warn)


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def one_call(url: str, model: str, tools: list, task: str, key: str) -> dict:
    payload = {"model": model, "messages": [{"role": "user", "content": task}],
               "tools": tools}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    with urllib.request.urlopen(req, timeout=240) as r:
        j = json.loads(r.read().decode())
    ch = (j.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    tcs = msg.get("tool_calls") or []
    out = {"finish": ch.get("finish_reason"), "tool": None, "args": None,
           "fatal": [], "warn": [], "text": (msg.get("content") or "")[:80]}
    if tcs:
        fn = (tcs[0].get("function") or {})
        out["tool"] = fn.get("name")
        raw = fn.get("arguments")
        try:
            out["args"] = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            out["args"] = {"_unparsable": str(raw)[:120]}
            out["fatal"].append("arguments 不是合法 JSON")
        _, fatal, warn = check_params(out["args"] or {}, schema_of(tools, out["tool"]))
        out["fatal"] = out["fatal"] + fatal
        out["warn"] = warn
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8402",
                    help="网关**基址**（代码会拼 /v1/chat/completions）")
    ap.add_argument("--model", default="cs")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--only", default="", help="只测某个工具（逗号分隔）")
    ap.add_argument("--out", default="/tmp/pm/tool_capability.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(a, "url", ""), "probe_tool_capability.py")

    key = api_key()
    tools = opencode_tools()
    cases = CASES
    if a.only:
        want = {x.strip() for x in a.only.split(",")}
        cases = [c for c in CASES if c["tool"] in want]

    print("=" * 78)
    print(f"逐工具调用能力探针  model={a.model}  n={a.n}  "
          f"工具数={len(cases)}  清单={len(tools)} 个")
    print("=" * 78)

    rows = []
    for case in cases:
        pref = case["tool"]
        accept = case["accept"]
        did = pref_ok = acc_ok = par_ok = 0
        for i in range(a.n):
            try:
                r = one_call(a.url, a.model, tools, case["task"], key)
            except Exception as e:  # noqa: BLE001
                r = {"finish": f"ERR:{type(e).__name__}", "tool": None,
                     "args": None, "fatal": [str(e)[:80]], "warn": [],
                     "text": ""}
            did += 1
            if r["tool"]:
                if r["tool"] == pref:
                    pref_ok += 1
                if r["tool"] in accept:
                    acc_ok += 1
                if not r["fatal"]:
                    par_ok += 1
            rows.append({"case": pref, "i": i + 1, **r})
            tag = (r["tool"] or "-")
            extra = ("✅参数" if r["tool"] and not r["fatal"]
                     else ("❌" + ";".join(r["fatal"])[:60] if r["tool"] else ""))
            print(f"  {pref:11} #{i+1}  {str(r['finish']):10} → {tag:11} {extra}")
            time.sleep(1.5)

        def pct(k, n):
            return f"{k}/{n}={k/max(1,n):.0%}"
        lo, hi = wilson(pref_ok, a.n)
        print(f"  ⇒ {pref:11} 照做 {pct(did and sum(1 for x in rows if x['case']==pref and x['tool']), a.n)}"
              f" ｜ 首选 {pct(pref_ok, a.n)}"
              f" ｜ 可接受 {pct(acc_ok, a.n)}"
              f" ｜ 参数契约 {pct(par_ok, a.n)}  Wilson95%[{lo:.0%},{hi:.0%}]")
        print()

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"model": a.model, "n": a.n, "rows": rows}, f,
                  ensure_ascii=False, indent=2)

    print("=" * 78)
    print(f"{'工具':<12}{'照做':<10}{'首选':<12}{'可接受':<12}{'参数契约':<12}备注")
    for case in cases:
        pref = case["tool"]
        xs = [x for x in rows if x["case"] == pref]
        n = len(xs)
        did = sum(1 for x in xs if x["tool"])
        po = sum(1 for x in xs if x["tool"] == pref)
        ao = sum(1 for x in xs if x["tool"] in case["accept"])
        ck = sum(1 for x in xs if x["tool"] and not x["fatal"])
        bad = sorted({f for x in xs for f in x["fatal"]})
        print(f"{pref:<12}{did}/{n:<7}{po}/{n:<9}{ao}/{n:<9}{ck}/{n:<9}"
              f"{';'.join(bad)[:46]}")
    print(f"\n明细 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
