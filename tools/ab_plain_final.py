#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ab_plain_final.py —— POLYMAS_PLAIN_FINAL 的**同窗 A/B**（真打上游）。

⭐ 要回答的问题（离线判据答不了，必须真上游）：
   ① 该调工具时还有没有调（主指标）
   ② 上游答复完不完整（截断 / 半句话）
   ③ loose_json / truncated / proto_broken 降没降
   ④ 客户端有没有看到裸 JSON 外壳

⭐ 两臂**只差一个开关**：
   A = 缺省（现状：逼 final 包 JSON）
   B = POLYMAS_PLAIN_FINAL=1
⭐⭐ 同窗交错 + 每轮轮换臂顺序（跨批次数字不能比；最后一个臂系统性占优）。

⚠️ **代价不可撤销**：每次调用都在课代表账号留一条**删不掉**的会话。

用法：
    POLYMAS_LIVE=1 python3 -u tools/ab_plain_final.py \\
        --url-a http://127.0.0.1:8403 --url-b http://127.0.0.1:8404 \\
        --log-a ~/ab-plain/a/requests.jsonl --log-b ~/ab-plain/b/requests.jsonl \\
        --n 3 --out ~/ab-plain/result.json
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

from ab_split_cmd import api_key, fisher_p, wilson  # noqa: E402
from ab_forward_system import TASKS, load_system  # noqa: E402
from fixtures.tool_manifests import opencode_tools  # noqa: E402

Q = chr(34)
SHELL_MARK = "{" + Q + "action" + Q


def call(url, model, messages, tools, key, timeout=900):
    """⇒ 一次流式调用，抓形态 / 工具名 / 参数 / 正文长度 / 思考 / 外壳泄漏。"""
    payload = {"model": model, "messages": messages, "tools": tools, "stream": True}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    out = {"form": "error", "names": [], "args_len": 0, "args_total": 0,
           "reason_seen": 0, "finish": None, "content_len": 0,
           "leak_shell": False, "head": "", "tail": "", "error": ""}
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            args_by_idx = {}
            names = {}
            reason = ""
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
                    reason += d["reasoning_content"]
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
            out["reason_seen"] = len(reason)
            out["finish"] = finish
            out["content_len"] = len(content)
            out["leak_shell"] = SHELL_MARK in content
            out["head"] = content[:80].replace(chr(10), " ")
            out["tail"] = content[-80:].replace(chr(10), " ")
            out["form"] = ("tool_calls" if lens
                            else ("final" if content.strip() else "no_json"))
    except Exception as e:  # noqa: BLE001
        out["form"] = "error:" + type(e).__name__
        out["error"] = str(e)[:160]
    out["sec"] = round(time.time() - t0, 1)
    return out


def log_rows(path):
    rows = []
    if not path or not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--log-a", default="")
    ap.add_argument("--log-b", default="")
    ap.add_argument("--label-a", default="A(缺省=逼 final 包 JSON)")
    ap.add_argument("--label-b", default="B(PLAIN_FINAL=1)")
    ap.add_argument("--model", default="netsec-glm")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--task", default="need")
    ap.add_argument("--out", default=os.path.expanduser("~/ab-plain/result.json"))
    a = ap.parse_args()

    from live_guard import require_live
    require_live(a.url_a, "ab_plain_final.py")

    key = api_key()
    tools = opencode_tools()
    system = load_system()
    task = TASKS[a.task]
    print("=" * 76)
    print("同窗交错 A/B：POLYMAS_PLAIN_FINAL（不逼 final 包 JSON）");
    print("=" * 76)
    print("任务：%s" % a.task)
    print("模型：%s   每臂 n=%d   ⇒ 合计 %d 次真打上游"
          % (a.model, a.n, a.n * 2))
    print("⚠️ 每次调用都在课代表账号留一条删不掉的会话");

    arms = {"A": (a.url_a, a.label_a, a.log_a),
            "B": (a.url_b, a.label_b, a.log_b)}
    res = {"A": [], "B": []}
    rows = []

    def dump(partial=True):
        try:
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump({"partial": partial, "model": a.model, "n": a.n,
                           "task": a.task, "system_len": len(system),
                           "A": {"rows": res["A"]}, "B": {"rows": res["B"]},
                           "rows": rows}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    for i in range(a.n):
        order = ("A", "B") if (i % 2 == 0) else ("B", "A")
        for arm in order:
            url, label, _lg = arms[arm]
            msgs = [{"role": "system", "content": system},
                    {"role": "user", "content": task}]
            r = call(url, a.model, msgs, tools, key)
            r["arm"] = arm
            r["label"] = label
            r["task"] = a.task
            r["i"] = i + 1
            r["order_pos"] = order.index(arm)
            res[arm].append(r)
            rows.append(r)
            print("  r%-2d %s %7.1fs form=%-11s names=%-14s args=%-5d 正文=%-5d 思考=%-6d 泄漏=%s"
                  % (i + 1, arm, r["sec"], r["form"],
                     ",".join(r["names"])[:14], r["args_len"],
                     r["content_len"], r["reason_seen"], r["leak_shell"]))
            sys.stdout.flush()
            dump()
            time.sleep(1.0)

    for arm in ("A", "B"):
        lg = log_rows(arms[arm][2])
        idx = 0
        for r in res[arm]:
            if idx < len(lg):
                r["proto_broken"] = lg[idx].get("proto_broken")
                r["truncated"] = lg[idx].get("truncated")
                r["loose_json"] = lg[idx].get("loose_json")
                r["prompt_chars"] = lg[idx].get("prompt_chars")
                r["reason_raw"] = lg[idx].get("reasoning_chars")
                idx += 1

    def med(xs):
        xs = [x for x in xs if x is not None]
        return int(st.median(xs)) if xs else None

    print()
    print("=" * 76)
    stat = {}
    for arm in ("A", "B"):
        xs = res[arm]
        tc = sum(1 for x in xs if x["form"] == "tool_calls")
        fin = sum(1 for x in xs if x["form"] == "final")
        pf = sum(1 for x in xs if x.get("proto_broken") or x.get("truncated"))
        lo = sum(1 for x in xs if x.get("loose_json"))
        lk = sum(1 for x in xs if x["leak_shell"]);
        lo95, hi95 = wilson(tc, len(xs))
        stat[arm] = {"n": len(xs), "tool": tc, "final": fin,
                     "proto_fail": pf, "loose_json": lo, "leak": lk,
                     "sec_med": med([x["sec"] for x in xs]),
                     "reason_med": med([x.get("reason_raw") for x in xs]),
                     "prompt_med": med([x.get("prompt_chars") for x in xs]),
                     "content_med": med([x["content_len"] for x in xs])}
        print("%-30s n=%d  调工具 %d/%d  直接作答 %d/%d  协议故障 %d  loose %d  外壳泄漏 %d"
              % (arms[arm][1], len(xs), tc, len(xs), fin, len(xs), pf, lo, lk))
        print("   调工具率 Wilson95%% [%.0f%%, %.0f%%]  耗时中位 %ss  思考中位 %s  提问中位 %s"
              % (lo95 * 100, hi95 * 100, stat[arm]["sec_med"],
                 stat[arm]["reason_med"], stat[arm]["prompt_med"]))

    kA = stat["A"]["tool"]
    kB = stat["B"]["tool"]
    pv = fisher_p(kA, len(res["A"]) - kA, kB, len(res["B"]) - kB)
    print()
    print("Fisher 精确检验（调工具率）p = %.4f  %s"
          % (pv, "⇒ 差异显著" if pv < 0.05 else "⇒ 不显著（样本小）"))
    print("⚠️ n 小 ⇒ 没功效 ⇒ p 不显著**不下结论、不默认开**。");
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"model": a.model, "n": a.n, "task": a.task,
                   "system_len": len(system), "fisher_p_tool_rate": pv,
                   "stat": stat,
                   "A": {"url": a.url_a, "log": a.log_a, "rows": res["A"]},
                   "B": {"url": a.url_b, "log": a.log_b, "rows": res["B"]},
                   "rows": rows}, f, ensure_ascii=False, indent=2)
    print("明细 → " + a.out);
    return 0


if __name__ == "__main__":
    sys.exit(main())