#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⇒ 判据：watch_log.py 的「只看出站」视图（--incoming）必须真的只打出站。

为什么要有这个判据（2026-12-04）：
    --incoming 是用户明确要求的视图（「我要看到的是 opencode 给网关传了什么，
    上游给什么我不管」）。这类"过滤型开关"最容易**静默失效**：
    过滤写错时不会报错，只会「什么都不打印」或「把上游也打出来」。

本判据钉死三件事：
    ① 回放（--last N --once）只打出站，且 N 只数入站记录；
    ② 跟读（follow）只打出站（⛔ 这条曾经真的坏过：跟读循环写死 fmt_trace_line，
       没走 show() 分派 ⇒ --incoming 只在回放生效、实时跟读时会把上游也打出来）；
    ③ 裁剪真的裁了（_clip(tail=0) 的 Python 坑：t[-0:] == 整段 ⇒ 曾把全文又拼一遍）。

⭐ 全离线：不触网、不打上游、不碰生产文件（只用 tmp 目录）。
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WATCH = os.path.join(HERE, "watch_log.py")


def _incoming(ts, n_msgs):
    return {
        "kind": "incoming",
        "ts": ts,
        "agent": True,
        "top": {"model": "netsec-glm", "stream": True, "max_completion_tokens": 8192},
        "top_keys": ["max_completion_tokens", "messages", "model", "stream",
                     "stream_options", "tools"],
        "msgs_count": n_msgs,
        "roles": ["system", "user", "assistant", "tool"],
        "chars_by_role": {"system": 128789, "user": 100, "assistant": 50, "tool": 200},
        "system_len": 128789,
        "system": "SYSTEM_HEAD_MARKER " + ("x" * 5000) + " SYSTEM_TAIL_MARKER",
        "last_user": "USER_TASK_MARKER",
        "tools_names": ["edit", "shell", "write"],
        "messages": [
            {"role": "assistant", "content": "",
             "tool_calls": [{"function": {"name": "shell", "arguments": "{}"}}]},
            {"role": "tool", "content": "TOOL_RESULT_MARKER " + ("y" * 5000)},
            {"role": "user", "content": "USER_TASK_MARKER"},
        ],
    }


def _other(kind, ts):
    return {"kind": kind, "ts": ts, "text": "UPSTREAM_%s_MARKER" % kind, "len": 40}


def _write(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _nrec(out: str) -> int:
    """⇒ 记录条数。⚠️ 只数记录起始行「━━」⇒ 不能数子串
       （表头那行「# 只看入站：opencode → 网关…」也含同样的子串 ⇒ 曾把判据数错）。"""
    return sum(1 for ln in (out or "").splitlines() if ln.startswith("━━"))


def _run(args, timeout=30):
    p = subprocess.run([sys.executable, "-u", WATCH] + args,
                       capture_output=True, text=True, timeout=timeout)
    return p.stdout, p.stderr, p.returncode


def main():
    fails = []
    tmp = tempfile.mkdtemp(prefix="watchin-")
    trace_dir = os.path.join(tmp, "trace")
    os.makedirs(trace_dir, exist_ok=True)
    path = os.path.join(trace_dir, "upstream.jsonl")

    # 交错：incoming / question / reasoning / answer …（上游记录夹在入站之间）
    rows = [
        _incoming(1000.0, 574),
        _other("question", 1001.0),
        _other("reasoning", 1002.0),
        _other("answer", 1003.0),
        _incoming(1004.0, 575),
        _other("reasoning", 1005.0),
    ]
    _write(path, rows)

    # ① 回放：--last 1 只出一条入站（末尾是上游记录 ⇒ 若先取最后 1 行再过滤 ⇒ 空输出）
    out, err, rc = _run(["--trace", trace_dir, "--incoming", "--last", "1", "--once"])
    checks = [
        ("① 回放 --last 1 输出非空", _nrec(out) == 1),
        ("① 回放不含上游标记", "UPSTREAM_reasoning_MARKER" not in out
                              and "UPSTREAM_answer_MARKER" not in out),
        ("① 回放不含上游 kind 头", "reasoning " not in out and "answer " not in out),
    ]

    # ② 跟读：追加一条 reasoning + 一条 incoming ⇒ 只应打出站那一条
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(_other("reasoning", 1006.0), ensure_ascii=False) + "\n")
    import threading
    import time
    res = {}

    def _follow():
        try:
            res["out"], res["err"], res["rc"] = _run(
                ["--trace", trace_dir, "--incoming"], timeout=12)
        except subprocess.TimeoutExpired as e:
            res["out"] = (e.stdout or b"").decode("utf-8", "replace")
            res["err"] = ""
            res["rc"] = -1

    th = threading.Thread(target=_follow, daemon=True)
    th.start()
    time.sleep(2.0)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(_incoming(1007.0, 576), ensure_ascii=False) + "\n")
    th.join(timeout=14)
    fout = res.get("out", "")
    checks += [
        ("② 跟读能打出站", _nrec(fout) >= 1),
        ("② 跟读只出 1 条入站", _nrec(fout) == 1),
        ("② 跟读不含上游标记", "UPSTREAM_reasoning_MARKER" not in fout),
    ]

    # ③ 裁剪：_clip(tail=0) 不得把全文拼回来
    sys.path.insert(0, HERE)
    import watch_log as W
    long = "A" * 5000 + "TAIL"
    c = W._clip(long, head=400, tail=0)
    checks += [
        ("③ _clip(tail=0) 长度受控", len(c) < 1000),
        ("③ _clip(tail=0) 不含尾部", "TAIL" not in c),
        ("③ _clip(tail=0) 含头部", c.startswith("A" * 100)),
        ("③ _clip(tail>0) 仍带尾", "TAIL" in W._clip(long, head=400, tail=50)),
    ]

    # ④ 视图内容要素齐（这是用户要看的「opencode 给了什么」）
    out1, _, _ = _run(["--trace", trace_dir, "--incoming", "--last", "1", "--once"])
    for token, name in [("model=netsec-glm", "模型名"),
                         ("max_completion_tokens=8192", "max token"),
                         ("USER_TASK_MARKER", "用户任务"),
                         ("SYSTEM_HEAD_MARKER", "system 头"),
                         ("shell", "工具名")]:
        checks.append(("④ 视图含%s" % name, token in out1))

    for name, ok in checks:
        print(("PASS  " if ok else "FAIL  ") + name)
        if not ok:
            fails.append(name)

    print("—— %d/%d 通过 ——" % (len(checks) - len(fails), len(checks)))
    if fails:
        print("失败项: " + ", ".join(fails))
        print("（回放输出片段）\n" + out1[:800])
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
