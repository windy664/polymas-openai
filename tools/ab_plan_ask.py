#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ab_plan_ask.py —— POLYMAS_PLAN_ASK_HINT 的**同窗 A/B**（真打上游）。

⭐ 要回答的问题（用户实测反馈「没规划性、不发问卷」）：
   ① 该列计划时有没有用 todowrite
   ② 该问用户时有没有用 question（**主指标**：生产里它一次都没被调用过）
   ③ 有没有反过来「乱列 todo / 乱发问卷」
   ④ 调工具率、协议故障、耗时有没有退化

⭐ 两臂只差一个开关：A = 缺省（现状），B = POLYMAS_PLAN_ASK_HINT=1
⚠️ 代价不可撤销：每次调用都在课代表账号留一条删不掉的会话。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from ab_split_cmd import api_key, fisher_p, wilson  # noqa: E402
from ab_forward_system import load_system  # noqa: E402
from ab_plain_final import call, log_rows  # noqa: E402

#: ⭐ 必须用**含 todowrite / question 的真实 13 工具清单**
#:   （fixtures.tool_manifests.opencode_tools() 那份只有 12 个、没有 todowrite）
TOOLS_FILE = os.path.join(REPO, "tools", "fixtures", "opencode_tools_20261204.json")

TASK = ("帮我做三件事：① 读 /home/user/Projects/polymas-openai/README.md 的前 40 行，"
        "告诉我默认端口是多少；② 统计这个仓库里 .md 文件的数量；"
        "③ 给这个项目写一段 300 字的简介——写给谁看我还没定。"
        "做完把结果汇总给我。")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url-a", required=True)
    ap.add_argument("--url-b", required=True)
    ap.add_argument("--log-a", default="")
    ap.add_argument("--log-b", default="")
    ap.add_argument("--label-a", default="A(缺省=现状)")
    ap.add_argument("--label-b", default="B(PLAN_ASK_HINT=1)")
    ap.add_argument("--model", default="netsec-glm")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--out", default=os.path.expanduser("~/ab-plan/result.json"))
    a = ap.parse_args()

    from live_guard import require_live
    require_live(a.url_a, "ab_plan_ask.py")

    tools = json.load(open(TOOLS_FILE, encoding="utf-8"))
    names = [((t or {}).get("function") or {}).get("name") for t in tools]
    for must in ("todowrite", "question"):
        assert must in names, "工具清单里没有 %s ⇒ 这次 A/B 量不到它" % must

    key = api_key()
    system = load_system()
    print("=" * 76)
    print("同窗交错 A/B：POLYMAS_PLAN_ASK_HINT（先规划 / 该问就问）");
    print("=" * 76)
    print("工具 %d 个（含 todowrite / question）  模型 %s  每臂 n=%d ⇒ 合计 %d 次真打上游"
          % (len(tools), a.model, a.n, a.n * 2));
    print("⚠️ 每次调用都在课代表账号留一条删不掉的会话");

    arms = {"A": (a.url_a, a.label_a, a.log_a),
            "B": (a.url_b, a.label_b, a.log_b)}
    res = {"A": [], "B": []};
    rows = [];

    def dump(partial=True):
        try:
            os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True);
            with open(a.out, "w", encoding="utf-8") as f:
                json.dump({"partial": partial, "model": a.model, "n": a.n,
                           "task": TASK, "tools": names,
                           "A": {"rows": res["A"]}, "B": {"rows": res["B"]},
                           "rows": rows}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    for i in range(a.n):
        order = ("A", "B") if (i % 2 == 0) else ("B", "A");
        for arm in order:
            url, label, _lg = arms[arm];
            msgs = [{"role": "system", "content": system},
                    {"role": "user", "content": TASK}]
            r = call(url, a.model, msgs, tools, key);
            r["arm"] = arm;
            r["label"] = label;
            r["i"] = i + 1;
            r["order_pos"] = order.index(arm);
            r["todo"] = ("todowrite" in r["names"]);
            r["ask"] = ("question" in r["names"]);
            res[arm].append(r);
            rows.append(r);
            print("  r%-2d %s %7.1fs form=%-11s names=%-24s todo=%-5s ask=%-5s 正文=%d"
                  % (i + 1, arm, r["sec"], r["form"],
                     ",".join(r["names"])[:24], r["todo"], r["ask"], r["content_len"]));
            sys.stdout.flush();
            dump();
            time.sleep(1.0);

    for arm in ("A", "B"):
        lg = log_rows(arms[arm][2]);
        idx = 0;
        for r in res[arm]:
            if idx < len(lg):
                r["proto_broken"] = lg[idx].get("proto_broken");
                r["truncated"] = lg[idx].get("truncated");
                r["loose_json"] = lg[idx].get("loose_json");
                r["prompt_chars"] = lg[idx].get("prompt_chars");
                r["reason_raw"] = lg[idx].get("reasoning_chars");
                idx += 1;

    def med(xs):
        xs = [x for x in xs if x is not None];
        return int(st.median(xs)) if xs else None;

    print();
    print("=" * 76);
    stat = {};
    for arm in ("A", "B"):
        xs = res[arm];
        n = len(xs);
        todo = sum(1 for x in xs if x["todo"]);
        ask = sum(1 for x in xs if x["ask"]);
        anyt = sum(1 for x in xs if x["form"] == "tool_calls");
        pf = sum(1 for x in xs if x.get("proto_broken") or x.get("truncated"));
        lo = sum(1 for x in xs if x.get("loose_json"));
        lo95, hi95 = wilson(ask, n);
        stat[arm] = {"n": n, "todo": todo, "ask": ask, "any_tool": anyt,
                     "proto_fail": pf, "loose_json": lo,
                     "sec_med": med([x["sec"] for x in xs]),
                     "reason_med": med([x.get("reason_raw") for x in xs]),
                     "prompt_med": med([x.get("prompt_chars") for x in xs])};
        print("%-24s n=%d  todowrite %d/%d  question %d/%d  有工具 %d/%d  协议故障 %d  loose %d"
              % (arms[arm][1], n, todo, n, ask, n, anyt, n, pf, lo));
        print("   question 率 Wilson95%% [%.0f%%, %.0f%%]  耗时中位 %ss  思考中位 %s  提问中位 %s"
              % (lo95 * 100, hi95 * 100, stat[arm]["sec_med"],
                 stat[arm]["reason_med"], stat[arm]["prompt_med"]));

    pv = fisher_p(stat["A"]["ask"], len(res["A"]) - stat["A"]["ask"],
                  stat["B"]["ask"], len(res["B"]) - stat["B"]["ask"]);
    pt = fisher_p(stat["A"]["todo"], len(res["A"]) - stat["A"]["todo"],
                  stat["B"]["todo"], len(res["B"]) - stat["B"]["todo"]);
    print();
    print("Fisher（question 率）p = %.4f   Fisher（todowrite 率）p = %.4f" % (pv, pt));
    print("⚠️ n 小 ⇒ 没功效 ⇒ p 不显著**不下结论**。");
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump({"model": a.model, "n": a.n, "task": TASK, "tools": names,
                   "fisher_p_ask": pv, "fisher_p_todo": pt, "stat": stat,
                   "A": {"url": a.url_a, "log": a.log_a, "rows": res["A"]},
                   "B": {"url": a.url_b, "log": a.log_b, "rows": res["B"]},
                   "rows": rows}, f, ensure_ascii=False, indent=2);
    print("明细 → " + a.out);
    return 0;


if __name__ == "__main__":
    sys.exit(main());