#!/usr/bin/env python3
"""ab_split_cmd.py —— 「命令太长 ⇒ 拆开」提示句的**同窗 A/B**。

⭐ 背景（2026-12-04 实测，296 轮真实样本）：
   corr(上游思考长度, 那条工具调用的参数长度) = **0.493**
   · 工具参数 >=500 字的轮次：思考中位数 **16 833** 字（max 128 511）
   · 工具参数 <500 字的轮次：思考中位数 **1 196** 字
   ⇒ 「超长思考」是**「要输出的命令太长」的副作用**
   ⇒ 假设：加一句「命令别太长、太长就拆」⇒ 命令变短 ⇒ 思考也变短
           ⇒ 顺带减少「答复在 JSON 中途被截断」这类故障

⭐⭐⭐ **同窗交错 + 每轮轮换臂顺序**（2026-12-01/12-03 两条血泪）：
   · 跨批次的数字不能比（上游退化会让失败率从 67% 漂到 17%）
   · 固定顺序时**最后一个臂系统性占优** ⇒ 换拉丁方后差异归零

⭐ 指标（都是**结构量**，不记正文）：
   · args_len     = 这次调用里**最长的那条工具调用的参数长度**（主指标）
   · long_rate    = args_len >= 阈值 的比例（⇒ Fisher 精确检验）
   · reasoning    = **上游原始思考长度**（从实例自己的日志取，不受 40000 转发上限影响）
   · proto_fail   = 协议故障（proto_broken / truncated）

用法：
    python3 tools/ab_split_cmd.py --url-a http://127.0.0.1:8403 \
        --url-b http://127.0.0.1:8404 --log-a /tmp/ab/a.jsonl --log-b /tmp/ab/b.jsonl \
        --model netsec-glm --n 6
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics as st
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools  # noqa: E402


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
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


def api_key() -> str:
    env = os.path.expanduser("~/.config/polymas-openai/env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith("POLYMAS_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def stream_call(url: str, model: str, tools: list, task: str,
                key: str, timeout: int = 900) -> dict:
    """⇒ 一次流式调用，抓：形态 / 工具名 / **参数长度** / 转发到的思考长度。"""
    payload = {"model": model, "messages": [{"role": "user", "content": task}],
               "tools": tools, "stream": True}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    out = {"form": "error", "names": [], "args_len": 0, "args_total": 0,
           "reason_seen": 0, "content": "", "finish": None}
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            args_by_idx: dict = {}
            names: dict = {}
            reason = 0
            content = ""
            finish = None
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    j = json.loads(body)
                except Exception:
                    continue
                ch = (j.get("choices") or [{}])[0]
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
                d = ch.get("delta") or {}
                if d.get("reasoning_content"):
                    reason += len(d["reasoning_content"])
                if d.get("content"):
                    content += d["content"]
                for tc in d.get("tool_calls") or []:
                    i = tc.get("index", 0)
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        names[i] = fn["name"]
                    a = fn.get("arguments")
                    if a:
                        args_by_idx[i] = args_by_idx.get(i, "") + a
            lens = [len(v) for v in args_by_idx.values()]
            out["names"] = [names.get(i, "?") for i in sorted(names)]
            out["args_len"] = max(lens) if lens else 0
            out["args_total"] = sum(lens)
            out["reason_seen"] = reason
            out["content"] = content[:200]
            out["finish"] = finish
            out["form"] = "tool_calls" if lens else ("final" if content.strip() else "no_json")
    except Exception as e:  # noqa: BLE001
        out["form"] = "error:" + type(e).__name__
        out["content"] = str(e)[:160]
    out["sec"] = round(time.time() - t0, 1)
    return out


def log_tail(path: str, n: int) -> list[dict]:
    if not path or not os.path.exists(path):
        return []
    rows = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows[-n:] if n else rows


def _dump(out: str, task: str, model: str, n: int, threshold: int,
           res: dict, rows: list) -> None:
    """⇒ 增量落盘（防中途被打断丢结果）。"""
    try:
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"task": task, "model": model, "n": n,
                       "threshold": threshold, "partial": True,
                       "A": {"rows": res.get("A", [])},
                       "B": {"rows": res.get("B", [])},
                       "rows": rows}, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--log-a", default="")
    ap.add_argument("--log-b", default="")
    ap.add_argument("--label-a", default="A(基线/无提示)")
    ap.add_argument("--label-b", default="B(带拆分提示)")
    ap.add_argument("--model", default="netsec-glm")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--threshold", type=int, default=2000)
    ap.add_argument("--task", default="")
    ap.add_argument("--out", default="/tmp/pm/ab_split_cmd.json")
    a = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(a.url_a, "ab_split_cmd.py")

    TASK = a.task or (
        "在 /home/user/Projects/polymas-openai/docs 下做一次文档盘点："
        "① 列出所有 .md 文件 ② 按修改时间倒序打印前 5 个的文件名、修改时间、大小 "
        "③ 把这 5 个文件复制到 /tmp/abtest/copy/ ④ 统计复制后的总字节数 "
        "⑤ 把统计结果写进 /tmp/abtest/report.txt 并把内容打印出来。"
        "请用 shell 命令完成。")

    key = api_key()
    tools = opencode_tools()
    arms = {"A": (a.url_a, a.label_a, a.log_a), "B": (a.url_b, a.label_b, a.log_b)}
    res: dict[str, list[dict]] = {"A": [], "B": []}
    rows = []
    rnd = 0
    print("=" * 74)
    print("同窗交错 A/B（每轮轮换臂顺序）")
    print("=" * 74)
    print("任务：" + TASK[:120])
    print("模型：" + a.model + "  每臂 n=" + str(a.n) + "  长调用阈值=" + str(a.threshold))
    for i in range(a.n):
        order = ("A", "B") if (rnd % 2 == 0) else ("B", "A")
        for arm in order:
            url, label, _lg = arms[arm]
            r = stream_call(url, a.model, tools, TASK, key)
            r["arm"] = arm
            r["label"] = label
            r["i"] = i + 1
            r["order_pos"] = order.index(arm)
            res[arm].append(r)
            rows.append(r)
            print("  r%-2d %s(%s) %6.1fs form=%-10s args_len=%-6d names=%s think_seen=%d"
                  % (rnd, arm, label, r["sec"], r["form"], r["args_len"],
                     ",".join(r["names"])[:30], r["reason_seen"]))
            sys.stdout.flush()
            # ⭐ **增量落盘**（上游单次可能跑十几分钟 ⇒ 中途被打断也不丢结果）
            _dump(a.out, TASK, a.model, a.n, a.threshold, res, rows)
            time.sleep(1.0)
        rnd += 1

    for arm in ("A", "B"):
        lg = arms[arm][2]
        tail = log_tail(lg, a.n)
        idx = 0
        for r in res[arm]:
            if idx < len(tail):
                r["reason_raw"] = tail[idx].get("reasoning_chars")
                r["proto_broken"] = tail[idx].get("proto_broken")
                r["truncated"] = tail[idx].get("truncated")
                r["prompt_chars"] = tail[idx].get("prompt_chars")
                idx += 1

    def med(xs):
        xs = [x for x in xs if x is not None]
        return int(st.median(xs)) if xs else None

    print()
    print("=" * 74)
    print("%-22s %-6s %-10s %-10s %-10s %-8s" % (
        "臂", "n", "args中位", "args最大", "思考中位", "长调用"))
    for arm in ("A", "B"):
        xs = res[arm]
        al = [x["args_len"] for x in xs]
        rr = [x.get("reason_raw") for x in xs]
        lg = sum(1 for x in xs if x["args_len"] >= a.threshold)
        print("%-22s %-6d %-10s %-10d %-10s %-8s" % (
            arms[arm][1], len(xs), med(al), max(al) if al else 0, med(rr),
            "%d/%d" % (lg, len(xs))))
        lo, hi = wilson(lg, len(xs))
        print("   长调用率 Wilson95%% [%.0f%%, %.0f%%]" % (lo * 100, hi * 100))

    kA = sum(1 for x in res["A"] if x["args_len"] >= a.threshold)
    kB = sum(1 for x in res["B"] if x["args_len"] >= a.threshold)
    p = fisher_p(kA, len(res["A"]) - kA, kB, len(res["B"]) - kB)
    print()
    print("Fisher 精确检验（长调用率）p = %.4f  %s" % (
        p, "⇒ 差异显著" if p < 0.05 else "⇒ 差异不显著（样本不够/没差别）"))
    fa = sum(1 for x in res["A"] if x.get("proto_broken"))
    fb = sum(1 for x in res["B"] if x.get("proto_broken"))
    print("协议故障：A %d/%d  B %d/%d" % (fa, len(res["A"]), fb, len(res["B"])))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"task": TASK, "model": a.model, "n": a.n,
                   "threshold": a.threshold, "fisher_p": p,
                   "A": {"url": a.url_a, "log": a.log_a, "rows": res["A"]},
                   "B": {"url": a.url_b, "log": a.log_b, "rows": res["B"]},
                   "rows": rows}, f, ensure_ascii=False, indent=2)
    print("明细 → " + a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
