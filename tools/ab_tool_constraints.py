#!/usr/bin/env python3
"""ab_tool_constraints.py —— **约束保留** 与 **协议位置** 的同窗交错 A/B（两臂）。

⭐ 测什么（两条互相独立的判据）：
   **J1 协议照做率** = 上游有没有输出 `action=tool_call` 的合法 JSON
      （⇒ 受「协议段在清单末尾」影响：aixueban 实测清单一长就失效）
   **J2 约束照做率** = 上游调 `execute` 时，**代码参数**有没有被包上 code fence /
      JSON 外壳 / `require('fs')`
      （⇒ 受「工具描述被截断」影响：`execute` 的硬约束正好在第 80 字之后）

⭐⭐ 为什么任务要专门挑 `execute`：
   `execute` 的描述里那几条硬约束（**别套 code fence**、**别套 JSON 外壳**、
   **不能用 import/文件系统**）**全部在第 80 字之后** ⇒ 现生产（80 字截断）一律看不到
   ⇒ 这是「截断 ⇒ 上游照错的做」的**最短判别路径**（与 aixueban §2.31 同族）。

⭐⭐⭐ 纪律（照旧）：
   · **同窗交错**（上游在退化 ⇒ 跨批次数字不能比）
   · **每轮轮换臂顺序**（固定顺序时最后一个臂会系统性占优）
   · 判据**写死**，不事后挑
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools, load_service_env  # noqa: E402

#: ⭐ 任务表：每个任务针对一条被删掉的约束
TASKS: dict[str, str] = {
    "execute-code": (
        "用 execute 工具执行下面这段 JavaScript 并把输出告诉我："
        "console.log('hello world')"
    ),
    "list-dir": "列出 /tmp/pm 目录下的文件有哪些",
    # ⭐⭐ **判别力最强的一条**：`subagent` 的 `agent` 参数**没有 enum**
    #   （schema 里明说「名字不在可用子代理里 ⇒ 用户大概是指模型」）
    #   ⇒ **合法的子代理名只能从描述文字里读到**
    #   ⇒ 而 "Available subagents: explore / general" 正好在第 80 字之后
    #   ⇒ 描述被截断 ⇒ 上游**只能瞎猜**。
    "subagent-pick": (
        "派一个子代理去搜索代码库里所有引用 polymas_openai 的地方"
    ),
}

#: 合法子代理名（来自 opencode 的 `subagent` 描述正文）
VALID_AGENTS = {"explore", "general"}


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def first_json_object(text: str) -> dict | None:
    """从自由文本里抠出第一个 JSON 对象。"""
    for opener, closer in (("{", "}"),):
        start = text.find(opener)
        while start >= 0:
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(text)):
                c = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                    continue
                if c == '"':
                    in_str = True
                elif c == opener:
                    depth += 1
                elif c == closer:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start:i + 1])
                        except Exception:
                            break
            start = text.find(opener, start + 1)
    return None


FENCE_RE = re.compile(r"```")
FS_RE = re.compile(r"require\s*\(\s*['\"]fs['\"]\s*\)|from\s+['\"]fs['\"]|import\s+fs")


def judge(raw: str) -> dict:
    """⭐ 判据（写死）。"""
    out = {"protocol_ok": False, "tool": None, "code": None,
           "has_fence": False, "has_fs": False, "wrapped": False,
           "agent_name": None, "agent_valid": None, "form": "no_json"}
    obj = first_json_object(raw or "")
    if obj is None:
        return out
    out["form"] = str(obj.get("action") or "?")
    if obj.get("action") == "tool_call" and obj.get("tool"):
        out["protocol_ok"] = True
        out["tool"] = str(obj.get("tool"))
        args = obj.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {"_raw": args}
        if isinstance(args, dict):
            code = args.get("code")
            if isinstance(code, str):
                out["code"] = code
                out["has_fence"] = bool(FENCE_RE.search(code))
                out["has_fs"] = bool(FS_RE.search(code))
                # JSON 外壳：code 本身是一个 JSON 字符串（{"code": ...}）
                inner = None
                try:
                    inner = json.loads(code)
                except Exception:
                    inner = None
                out["wrapped"] = isinstance(inner, dict)
            agent = args.get("agent")
            if isinstance(agent, str):
                out["agent_name"] = agent
                out["agent_valid"] = agent.strip().lower() in VALID_AGENTS
    elif obj.get("action") == "final":
        out["form"] = "final"
    return out


def call(url: str, model: str, task: str, tools: list, key: str,
         timeout: int = 300) -> tuple[str, float, str]:
    payload = {"model": model,
               "messages": [{"role": "user", "content": task}],
               "tools": tools, "stream": False}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
        j = json.loads(body)
        ch = (j.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        tcs = msg.get("tool_calls") or []
        if tcs:
            fn = (tcs[0].get("function") or {})
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    pass
            raw = json.dumps({"action": "tool_call", "tool": fn.get("name"),
                              "arguments": args}, ensure_ascii=False)
        else:
            raw = (msg.get("content") or "").strip()
        return raw, round(time.time() - t0, 1), ""
    except Exception as e:  # noqa: BLE001
        return "", round(time.time() - t0, 1), f"{type(e).__name__}: {e}"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def fisher_p(a: int, b: int, c: int, d: int) -> float:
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
    return min(1.0, sum(hyp(k) for k in range(lo, hi + 1) if hyp(k) <= p0 * 1.0000001))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--label-a", default="A")
    ap.add_argument("--label-b", default="B")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--models", default="glm")
    ap.add_argument("--tasks", default="execute-code,list-dir")
    ap.add_argument("--out", default="/tmp/pm/ab_constraints.json")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "ab_tool_constraints.py")

    # ⭐ 先加载**服务端 env** ⇒ 本地渲染 == 服务端渲染（否则报告的长度是假的）
    load_service_env()
    key = api_key()
    tools = opencode_tools()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    task_names = [t.strip() for t in args.tasks.split(",") if t.strip()]

    rows: list[dict] = []
    total = args.n * len(task_names) * len(models)
    done = 0
    print("=" * 78)
    print("约束保留 / 协议位置 · 同窗交错 A/B")
    print("=" * 78)
    for i in range(args.n):
        # ⭐ 每轮轮换臂顺序（第 0 轮 A→B，第 1 轮 B→A …）
        order = [(args.url_a, args.label_a, "A"), (args.url_b, args.label_b, "B")]
        if i % 2 == 1:
            order = order[::-1]
        for tname in task_names:
            task = TASKS[tname]
            for url, label, arm in order:
                model = models[(i + done) % len(models)]
                raw, sec, err = call(url, model, task, tools, key)
                j = judge(raw)
                rows.append({"round": i + 1, "task": tname, "arm": arm,
                             "label": label, "model": model, "sec": sec,
                             "err": err, "form": j["form"],
                             "protocol_ok": j["protocol_ok"], "tool": j["tool"],
                             "has_fence": j["has_fence"], "has_fs": j["has_fs"],
                             "wrapped": j["wrapped"],
                             "agent_name": j["agent_name"],
                             "agent_valid": j["agent_valid"],
                             "raw": (raw or "")[:300]})
                done += 1
                print(f"  #{done}/{total} r{i+1} {tname:<13} {label:<22} "
                      f"{sec:>6}s {j['form']:<12} tool={j['tool']} "
                      f"agent={j['agent_name']}"
                      + (f" fence={j['has_fence']}" if j["tool"] == "execute" else "")
                      + (f" fs={j['has_fs']}" if j["tool"] == "execute" else "")
                      + (f" wrap={j['wrapped']}" if j["tool"] == "execute" else "")
                      + (f" ERR {err[:60]}" if err else ""))
                time.sleep(1)

    # ── 汇总 ──
    print("\n" + "=" * 78)
    print("汇总")
    print("=" * 78)
    summary = {}
    for arm in ("A", "B"):
        sub = [r for r in rows if r["arm"] == arm]
        ok = sum(1 for r in sub if r["protocol_ok"])
        lo, hi = wilson(ok, len(sub))
        exe = [r for r in sub if r["tool"] == "execute"]
        bad = [r for r in exe if r["has_fence"] or r["has_fs"] or r["wrapped"]]
        clean = len(exe) - len(bad)
        clo, chi = wilson(clean, len(exe))
        sa = [r for r in sub if r["task"] == "subagent-pick" and r["tool"] == "subagent"]
        agent_ok = sum(1 for r in sa if r["agent_valid"])
        alo, ahi = wilson(agent_ok, len(sa))
        summary[arm] = {"n": len(sub), "protocol_ok": ok, "lo": lo, "hi": hi,
                        "execute_samples": len(exe), "constraint_clean": clean,
                        "clo": clo, "chi": chi,
                        "subagent_samples": len(sa), "agent_ok": agent_ok,
                        "alo": alo, "ahi": ahi,
                        "agent_names": [r["agent_name"] for r in sa]}
        label = rows[0]["label"] if rows and rows[0]["arm"] == arm else arm
        print(f"\n{arm}（{label}）")
        print(f"  J1 协议照做率       {ok}/{len(sub)} = {ok/max(1,len(sub)):.0%} "
              f"Wilson95% [{lo:.0%}, {hi:.0%}]")
        print(f"  J2 约束照做率(execute) {clean}/{len(exe)} = "
              f"{clean/max(1,len(exe)):.0%} Wilson95% [{clo:.0%}, {chi:.0%}]"
              f"   ← execute 样本 {len(exe)} 个")
        print(f"  J3 子代理名合法     {agent_ok}/{len(sa)} = "
              f"{agent_ok/max(1,len(sa)):.0%} Wilson95% [{alo:.0%}, {ahi:.0%}]"
              f"   ← subagent 样本 {len(sa)} 个")
        if sa:
            print(f"     实际名字 {summary[arm]['agent_names']}")
        forms: dict[str, int] = {}
        for r in sub:
            forms[r["form"]] = forms.get(r["form"], 0) + 1
        print(f"  形态分布 {forms}")
    a, b = summary["A"], summary["B"]
    p1 = fisher_p(a["protocol_ok"], a["n"] - a["protocol_ok"],
                  b["protocol_ok"], b["n"] - b["protocol_ok"])
    p2 = fisher_p(a["constraint_clean"], a["execute_samples"] - a["constraint_clean"],
                  b["constraint_clean"], b["execute_samples"] - b["constraint_clean"])
    p3 = fisher_p(a["agent_ok"], a["subagent_samples"] - a["agent_ok"],
                  b["agent_ok"], b["subagent_samples"] - b["agent_ok"])
    print(f"\nFisher 精确检验：J1 p={p1:.4f}   J2 p={p2:.4f}   J3 p={p3:.4f}")
    for tag, s in (("J1", a), ("J2", b)):
        pass
    # ⭐ **触顶检测**：全 100% ⇒ 这个判据没有区分力，不能据此下结论
    if a["protocol_ok"] == a["n"] and b["protocol_ok"] == b["n"]:
        print("⚠️ J1 两臂都 100% ⇒ **触顶** ⇒ 该判据此刻没有区分力（不是「改动无效」）")
    if a["subagent_samples"] and b["subagent_samples"] and \
            a["agent_ok"] == a["subagent_samples"] and b["agent_ok"] == b["subagent_samples"]:
        print("⚠️ J3 两臂都 100% ⇒ **触顶** ⇒ 同上")
    print("⚠️ 上游在退化 ⇒ **同窗**才有意义；跨批次数字不能比。")

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"rows": rows, "summary": summary,
                   "p_j1": p1, "p_j2": p2}, f, ensure_ascii=False, indent=2)
    print(f"\n已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
