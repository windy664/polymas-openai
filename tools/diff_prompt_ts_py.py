#!/usr/bin/env python3
"""tools/diff_prompt_ts_py.py —— 阶段 2（提示词装配搬 TS）的对拍判据。

⭐ 三条判据（全部要过才绿）：
   ① **Python 基线可复现**：Python 版重跑 == 语料里的 `want`（逐字）
   ② **TS 与 Python 逐字一致**：node src/cli.ts --prompt-batch 渲染 == Python 版渲染
   ③ **TS 与 want 逐字一致**（② 的交叉锁，防止两边同时跑偏）

⚠️ 全程离线：不打上游、不碰 8402、不重启任何服务。
⚠️ 纪律②：导入 polymas_agent 之前先 isolate_state，且跑完核对生产文件 0 增长。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(REPO, "corpus", "prompts")
ENVFILE = os.path.expanduser("~/.config/polymas-openai/env")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_PROMPT_DIR = os.path.join(REPO, "src", "prompt")

#: 提示词装配层真正会读的开关（用来断言「生产 env 没漂」）
PROMPT_KEYS = (
    "POLYMAS_FORWARD_SYSTEM", "POLYMAS_PLAIN_FINAL", "POLYMAS_TOOL_FENCE",
    "POLYMAS_BRACKET_COMPLETE", "POLYMAS_TOOL_WORDING", "POLYMAS_DESC_COMPRESS",
    "POLYMAS_DESC_BUDGET", "POLYMAS_TOOL_ORDER", "POLYMAS_MAX_PARAMS_CHARS",
    "POLYMAS_CONTEXT_HEAD_RATIO", "POLYMAS_MAX_CONTEXT_CHARS",
    "POLYMAS_AGENT_SOFT_PROTOCOL", "POLYMAS_QUEST_REAL_USER",
    "POLYMAS_PLAN_ASK_HINT", "POLYMAS_TOOL_SCAFFOLD",
    "POLYMAS_AGENT_TOOL_HINT", "POLYMAS_AGENT_EXTRA_PROMPT",
    "POLYMAS_MAX_DESC_CHARS", "POLYMAS_KEEP_DESC_FULL", "POLYMAS_TOOL_BLOCK_AT",
)

#: 判据关心的生产状态文件（跑前跑后 stat 比对，证明没污染）
STATE_FILES = (
    os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/speed.json"),
    os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl"),
)


def load_prod_env() -> dict:
    """⭐ **优先读语料自带的 env 快照**（语料必须自包含 ⇒ CI 上没有开发机 env 文件也能跑）；
    语料没带才回退到开发机的生产 env 文件。

    ⚠️ 快照里**只有提示词相关开关**，刻意不含任何凭证变量（语料要进 git）。
    """
    try:
        idx = json.load(io.open(os.path.join(CORPUS, "index.json"), encoding="utf-8"))
        snap = idx.get("env")
        if isinstance(snap, dict) and snap:
            return dict(snap)
    except Exception:
        pass
    if not os.path.exists(ENVFILE):
        print("!! 语料没有 env 快照，且开发机生产 env 文件不存在 ⇒ 无法判定（不许当绿）")
        raise SystemExit(2)
    out = {}
    for line in io.open(ENVFILE, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def state_sizes() -> dict:
    return {p: (os.path.getsize(p) if os.path.exists(p) else -1) for p in STATE_FILES}


def first_diff(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    lo = max(0, i - 60)
    return ("首个差异 @%d\n    PY: %r\n    XX: %r"
            % (i, a[lo:i + 60], b[lo:i + 60]))


def main() -> int:
    if not os.path.isdir(TS_PROMPT_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/prompt/ 或 src/cli.ts）—— **不许当绿**")
        return 3
    node = None
    for cand in ("node",):
        try:
            subprocess.run([cand, "--version"], capture_output=True, check=True)
            node = cand
            break
        except Exception:
            continue
    if node is None:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    before = state_sizes()

    # ── 纪律②：先隔离，再导 polymas_agent ────────────────────────────────
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import isolate_state  # noqa: F401

    prod = load_prod_env()
    for k in list(os.environ):
        if k.startswith("POLYMAS_"):
            del os.environ[k]
    os.environ.update(prod)

    print("── 生产 env（提示词相关）──")
    for k in PROMPT_KEYS:
        print("   %-34s = %s" % (k, os.environ.get(k, "<未设>")))

    sys.path.insert(0, REPO)
    import polymas_agent as AGENT  # noqa: E402

    idx = json.load(io.open(os.path.join(CORPUS, "index.json"), encoding="utf-8"))
    items = idx["items"]

    # ── ① Python 基线可复现 + 收集 Python 渲染 ───────────────────────────
    py_texts = {}
    recs = {}
    base_bad = 0
    for it in items:
        rec = json.load(io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8"))
        recs[it["id"]] = rec
        msgs = rec.get("messages") or []
        tools = rec.get("tools")
        compact = bool(rec.get("compact_lite"))
        fs = bool(rec.get("forward_system"))
        quest = AGENT.pick_quest(msgs, "")[1]
        got = (AGENT.build_plain_question(msgs, quest, forward_system=fs) if compact
               else AGENT.build_agent_question(msgs, tools, quest, forward_system=fs, env_extra=""))
        py_texts[it["id"]] = got
        if got != rec["want"]:
            base_bad += 1
            print("✗ 基线不可复现 %s (%s)" % (it["id"], it["file"]))
            print("   " + first_diff(rec["want"], got))
        else:
            print("✓ 基线可复现 %s  %d 字  sha256=%s"
                  % (it["id"], len(got), hashlib.sha256(got.encode()).hexdigest()[:16]))

    # ── ② TS 渲染 ───────────────────────────────────────────────────────
    child_env = dict(os.environ)
    proc = subprocess.run([node, TS_CLI, "--prompt-batch", os.path.join(CORPUS, "index.json")],
                          capture_output=True, env=child_env, cwd=REPO)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败（exit=%d）—— 这是红，不是 SKIP" % proc.returncode)
        sys.stderr.write(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    try:
        ts = json.loads(proc.stdout.decode("utf-8"))
    except Exception as e:
        print("✗ TS 侧输出不是 JSON：%r" % (e,))
        sys.stderr.write(proc.stdout.decode("utf-8", "replace")[:2000])
        return 1

    ts_bad = 0
    cross_bad = 0
    for it in items:
        cid = it["id"]
        if cid not in ts:
            ts_bad += 1
            print("✗ TS 缺条目 %s" % cid)
            continue
        got = ts[cid].get("text")
        want = py_texts[cid]
        if got != want:
            ts_bad += 1
            print("✗ TS≠PY %s" % cid)
            print("   " + first_diff(want, got or ""))
        else:
            print("✓ TS==PY %s  %d 字  sha256=%s"
                  % (cid, len(got), hashlib.sha256(got.encode()).hexdigest()[:16]))
        if got != recs[cid]["want"]:
            cross_bad += 1
            print("✗ TS≠want %s" % cid)

    # ── 纪律②：生产状态文件必须 0 增长 ──────────────────────────────────
    after = state_sizes()
    grew = [(p, before[p], after[p]) for p in STATE_FILES if after[p] != before[p]]

    print()
    print("真实语料 %d 条 | 基线不一致 %d | TS≠PY %d | TS≠want %d"
          % (len(items), base_bad, ts_bad, cross_bad))
    if grew:
        print("✗ 生产状态文件被污染：")
        for p, b, a in grew:
            print("   %s  %d → %d 字节" % (p, b, a))
    else:
        print("✓ 生产状态文件 0 增长（%d 个文件）" % len(STATE_FILES))

    ok = (base_bad == 0 and ts_bad == 0 and cross_bad == 0 and not grew)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
