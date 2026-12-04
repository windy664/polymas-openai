#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⇒ 判据：`watch_log.py --sent`（入站正文视图）必须真的把「opencode 发了什么」打出来。

为什么要有（2026-12-04 用户要求）：
    「日志里我更想看到每次 opencode 给网关到底发了什么」⇒ 新增 `--sent` 视图。
    数据源是 trace 的 `incoming` 记录（顶层已存完整 messages/tools）。

⭐ 本判据**不看实现**，只看**用户能看到的输出**：
    ① 回放只打出站，且 N 只数入站记录；
    ② 输出里必须出现「工具声明」与「消息原文」的**真实内容**（不是只有壳）；
    ③ **上游返回不得混进来**（这是 --incoming/--sent 的立身之本）。

⭐ 期望值**独立硬编码**（不与被测对象共表）⇒ 避免自证型假绿。
⭐ 全离线：不触网、不打上游、不碰生产文件。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = os.path.join(HERE, "watch_log.py")


def _incoming(ts, n_msgs):
    return {
        "kind": "incoming",
        "ts": ts,
        "agent": True,
        "top": {"model": "netsec-glm", "stream": True, "max_completion_tokens": 8192},
        "top_keys": ["max_completion_tokens", "messages", "model", "stream", "tools"],
        "msgs_count": n_msgs,
        "roles": ["system", "user", "assistant", "tool"],
        "chars_by_role": {"system": 100, "user": 200, "assistant": 300, "tool": 400},
        "system_len": 100,
        "system": "SYSTEM_BODY_MARKER",
        "last_user": "USER_TASK_MARKER",
        "tools_names": ["shell", "read"],
        "tools": [
            {"type": "function", "function": {
                "name": "shell",
                "description": "Execute a shell command",
                "parameters": {"type": "object",
                              "properties": {"command": {"type": "string"},
                                            "workdir": {"type": "string"}}}}}],
        "messages": [
            {"role": "user", "content": "USER_TASK_MARKER 请帮我看目录"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"function": {"name": "shell",
                                     "arguments": {"command": "ls -la"}}}]},
            {"role": "tool", "content": "TOOL_OUT_MARKER total 42"},
        ],
    }


def _other(kind, ts):
    return {"kind": kind, "ts": ts, "text": "UPSTREAM_%s_MARKER" % kind, "len": 40}


def _write(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _nrec(out: str) -> int:
    """⇒ 记录条数（只数记录起始行「━━」）。"""
    return sum(1 for ln in (out or "").splitlines() if ln.startswith("━━"))


def _run(args, timeout=30):
    p = subprocess.run([sys.executable, "-u", WATCH] + args,
                       capture_output=True, text=True, timeout=timeout)
    return p.stdout, p.stderr, p.returncode


def main():
    fails = []
    tmp = tempfile.mkdtemp(prefix="watchsent-")
    trace_dir = os.path.join(tmp, "trace")
    os.makedirs(trace_dir, exist_ok=True)
    path = os.path.join(trace_dir, "upstream.jsonl")

    # 末尾是上游记录 ⇒ 测「先过滤再取最后 N」
    _write(path, [
        _incoming(1000.0, 3),
        _other("question", 1001.0),
        _other("reasoning", 1002.0),
        _other("answer", 1003.0),
    ])

    out, err, rc = _run(["--trace", trace_dir, "--sent", "--last", "1", "--once"])

    checks = [
        ("① --sent 输出一条记录", _nrec(out) == 1),
        ("① --sent 不含上游记录", "UPSTREAM_reasoning_MARKER" not in out
                              and "UPSTREAM_answer_MARKER" not in out),
        ("① --sent 不含上游 kind 头", "∴" not in out and "✓" not in out),
        ("② 打出工具名", "shell" in out),
        ("② 打出工具说明", "Execute a shell command" in out),
        ("② 打出工具参数名", "workdir" in out),
        ("② 打出用户消息正文", "USER_TASK_MARKER" in out),
        ("② 打出工具结果正文", "TOOL_OUT_MARKER" in out),
        ("② 打出 assistant 的工具调用名", "shell" in out),
        ("② 打出模型名", "netsec-glm" in out),
        ("② 打出 max_completion_tokens", "8192" in out),
        ("② 打出消息条数", "msgs=3" in out),
    ]

    # ③ --sent-msgs 控制条数：只看 1 条 ⇒ 只出现最后那条（tool）
    out1m, _, _ = _run(["--trace", trace_dir, "--sent", "--last", "1",
                        "--once", "--sent-msgs", "1"])
    checks += [
        ("③ --sent-msgs 1 只显示一条消息", out1m.count("│ [") == 1),
        ("③ --sent-msgs 1 是最后那条", "TOOL_OUT_MARKER" in out1m),
        ("③ --sent-msgs 1 不含更早的消息", "USER_TASK_MARKER" not in out1m),
    ]

    # ④ --sent-system 才打 system（默认不打，避免刷屏）
    outs, _, _ = _run(["--trace", trace_dir, "--sent", "--last", "1",
                       "--once", "--sent-system"])
    checks += [
        ("④ --sent-system 打出 system", "SYSTEM_BODY_MARKER" in outs),
        ("④ 默认不打 system", "SYSTEM_BODY_MARKER" not in out),
    ]

    # ⑤ 跟读：--sent 也必须只打出站（曾踩过「跟读写死 fmt_trace_line」的坑）
    import threading
    import time
    res = {}

    def _follow():
        try:
            res["out"], res["err"], res["rc"] = _run(
                ["--trace", trace_dir, "--sent"], timeout=12)
        except subprocess.TimeoutExpired as e:
            res["out"] = (e.stdout or b"").decode("utf-8", "replace")
            res["err"] = ""
            res["rc"] = -1

    th = threading.Thread(target=_follow, daemon=True)
    th.start()
    time.sleep(2.0)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(_incoming(1007.0, 4), ensure_ascii=False) + "\n")
        f.write(json.dumps(_other("reasoning", 1008.0), ensure_ascii=False) + "\n")
    th.join(timeout=14)
    fout = res.get("out", "")
    checks += [
        ("⑤ 跟读能打出站", _nrec(fout) >= 1),
        ("⑤ 跟读只出 1 条入站", _nrec(fout) == 1),
        ("⑤ 跟读不含上游标记", "UPSTREAM_reasoning_MARKER" not in fout),
    ]

    for name, ok in checks:
        print(("PASS  " if ok else "FAIL  ") + name)
        if not ok:
            fails.append(name)

    print("—— %d/%d 通过 ——" % (len(checks) - len(fails), len(checks)))
    if fails:
        print("失败项: " + ", ".join(fails))
        print("（输出片段）\n" + out[:1200])
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
