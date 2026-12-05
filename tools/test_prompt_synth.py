#!/usr/bin/env python3
"""tools/test_prompt_synth.py —— 阶段 2 的**合成判据**（补真实语料覆盖不到的路径）。

⭐ 为什么需要它（阶段 1 的经验）：真实语料只有 6 条 agent 路径，
   对 plain / 首轮 / no_tools / 裁剪边界 / role 混排 / 描述压缩分支 **全是盲区**。

三条判据（全部要过才绿）：
   ① **Python 基线可复现**：Python 版重跑 == fixture 里的 `want`（逐字）
   ② **TS == Python**（逐字）
   ③ **覆盖闸门**：必须覆盖 plain / first_turn / no_tools / clip / roles / desc / sw / schema

⚠️ Python 侧 `MAX_CONTEXT_CHARS` 等是 **import 期**读 env ⇒ 每个 env 组合必须用**独立子进程**
   （否则改 env 不生效，判据会假绿）。TS 侧按方案要求每次调用读 env，同样按组跑。
⚠️ 全程离线：不打上游、不碰 8402、不重启任何服务。

用法：
    python3 tools/test_prompt_synth.py                # 判据
    python3 tools/test_prompt_synth.py --fill-want    # 用 Python 版重算 want（改了用例之后）
    python3 tools/test_prompt_synth.py --render-many <file.json>   # 内部子进程入口

退出码：0 = 全绿；1 = 有不一致 / 覆盖缺口；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE = os.path.join(REPO, "tools", "fixtures", "prompt_synth_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_PROMPT_DIR = os.path.join(REPO, "src", "prompt")

#: 覆盖闸门：这些路径**必须**至少有 1 条用例（防止判据被悄悄削薄）
REQUIRED_COVERS = ("plain", "first_turn", "no_tools", "clip", "roles", "desc", "sw", "schema")

STATE_FILES = (
    os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/speed.json"),
    os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl"),
)


def state_sizes() -> dict:
    return {p: (os.path.getsize(p) if os.path.exists(p) else -1) for p in STATE_FILES}


def first_diff(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    lo = max(0, i - 60)
    return "首个差异 @%d\n    PY: %r\n    XX: %r" % (i, a[lo:i + 60], b[lo:i + 60])


def case_env(fx: dict, case: dict):
    """⇒ (要设的 env dict, 要清掉的 key list)"""
    env = dict(fx.get("base_env") or {})
    env.update(case.get("env") or {})
    unset = list(fx.get("base_unset") or []) + list(case.get("unset") or [])
    for k in unset:
        env.pop(k, None)
    return env, unset


def env_signature(env: dict, unset: list) -> str:
    return json.dumps([env, sorted(unset)], sort_keys=True, ensure_ascii=False)


def build_child_env(env: dict) -> dict:
    child = {k: v for k, v in os.environ.items() if not k.startswith("POLYMAS_")}
    child.update(env)
    return child


# ── 子进程入口：用 Python 版渲染一批用例 ─────────────────────────────────
def render_many(path: str) -> int:
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import isolate_state  # noqa: F401  —— 纪律②：先隔离再导 polymas_agent
    sys.path.insert(0, REPO)
    import polymas_agent as AGENT  # noqa: E402

    cases = json.load(io.open(path, encoding="utf-8"))
    out = {}
    for c in cases:
        msgs = c.get("messages") or []
        tools = c.get("tools")
        compact = bool(c.get("compact_lite"))
        fs = bool(c.get("forward_system"))
        quest = AGENT.pick_quest(msgs, "")[1]
        try:
            if compact:
                text = AGENT.build_plain_question(msgs, quest, forward_system=fs)
            else:
                text = AGENT.build_agent_question(msgs, tools, quest, forward_system=fs, env_extra="")
            out[c["id"]] = {"text": text}
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = {"error": "%s: %s" % (type(e).__name__, e)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


def render_env_facts(path: str) -> int:
    """format_env_facts 是纯函数（不读 env）⇒ 一个子进程即可。"""
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import isolate_state  # noqa: F401
    sys.path.insert(0, REPO)
    import polymas_agent as AGENT  # noqa: E402

    cases = json.load(io.open(path, encoding="utf-8"))["cases"]
    out = {}
    for c in cases:
        try:
            out[c["id"]] = {"text": AGENT.format_env_facts(c.get("facts") or {}, c.get("extra") or "")}
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = {"error": "%s: %s" % (type(e).__name__, e)}
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


def py_render_env_facts(cases: list) -> dict:
    tmp = tempfile.mkdtemp(prefix="polymas-synth-ef-py-")
    try:
        p = os.path.join(tmp, "cases.json")
        io.open(p, "w", encoding="utf-8").write(json.dumps({"cases": cases}, ensure_ascii=False))
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--render-env-facts", p],
                              capture_output=True, env=build_child_env({}), cwd=REPO)
        if proc.returncode != 0:
            raise RuntimeError("Python 子进程失败 exit=%d\n%s"
                               % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
        return json.loads(proc.stdout.decode("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ts_render_env_facts(cases: list, node: str) -> dict:
    tmp = tempfile.mkdtemp(prefix="polymas-synth-ef-ts-")
    try:
        p = os.path.join(tmp, "cases.json")
        io.open(p, "w", encoding="utf-8").write(json.dumps({"cases": cases}, ensure_ascii=False))
        proc = subprocess.run([node, TS_CLI, "--env-facts", p],
                              capture_output=True, env=build_child_env({}), cwd=REPO)
        if proc.returncode != 0:
            raise RuntimeError("TS 侧运行失败 exit=%d\n%s"
                               % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
        return json.loads(proc.stdout.decode("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def py_render_group(cases: list, env: dict) -> dict:
    tmp = tempfile.mkdtemp(prefix="polymas-synth-py-")
    try:
        p = os.path.join(tmp, "cases.json")
        io.open(p, "w", encoding="utf-8").write(json.dumps(cases, ensure_ascii=False))
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--render-many", p],
                              capture_output=True, env=build_child_env(env), cwd=REPO)
        if proc.returncode != 0:
            raise RuntimeError("Python 子进程失败 exit=%d\n%s"
                               % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
        return json.loads(proc.stdout.decode("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ts_render_group(cases: list, env: dict, node: str) -> dict:
    tmp = tempfile.mkdtemp(prefix="polymas-synth-ts-")
    try:
        items = []
        for c in cases:
            fn = c["id"] + ".json"
            io.open(os.path.join(tmp, fn), "w", encoding="utf-8").write(
                json.dumps(c, ensure_ascii=False))
            items.append({"id": c["id"], "file": fn})
        idx = os.path.join(tmp, "index.json")
        io.open(idx, "w", encoding="utf-8").write(json.dumps({"items": items}, ensure_ascii=False))
        proc = subprocess.run([node, TS_CLI, "--prompt-batch", idx],
                              capture_output=True, env=build_child_env(env), cwd=REPO)
        if proc.returncode != 0:
            raise RuntimeError("TS 侧运行失败 exit=%d\n%s"
                               % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
        return json.loads(proc.stdout.decode("utf-8"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def load_fixture() -> dict:
    return json.load(io.open(FIXTURE, encoding="utf-8"))


def save_fixture(fx: dict) -> None:
    io.open(FIXTURE, "w", encoding="utf-8").write(
        json.dumps(fx, ensure_ascii=False, indent=1))


def group_cases(fx: dict):
    groups = {}
    for c in fx["cases"]:
        env, unset = case_env(fx, c)
        sig = env_signature(env, unset)
        groups.setdefault(sig, {"env": env, "unset": unset, "cases": []})["cases"].append(c)
    return groups


def main(argv: list) -> int:
    if argv and argv[0] == "--render-many":
        return render_many(argv[1])
    if argv and argv[0] == "--render-env-facts":
        return render_env_facts(argv[1])

    if not os.path.isdir(TS_PROMPT_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/prompt/ 或 src/cli.ts）—— **不许当绿**")
        return 3
    node = None
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
        node = "node"
    except Exception:
        node = None
    if node is None:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = load_fixture()
    groups = group_cases(fx)
    cases = fx["cases"]
    print("合成用例 %d 条 / %d 个 env 组合" % (len(cases), len(groups)))

    before = state_sizes()
    py_all, ts_all = {}, {}
    for sig in sorted(groups):
        g = groups[sig]
        py_all.update(py_render_group(g["cases"], g["env"]))
        ts_all.update(ts_render_group(g["cases"], g["env"], node))

    ef_cases = fx.get("env_facts_cases") or []
    ef_py = py_render_env_facts(ef_cases) if ef_cases else {}

    if argv and argv[0] == "--fill-want":
        for c in cases:
            r = py_all.get(c["id"]) or {}
            if "error" in r:
                print("✗ Python 渲染失败 %s: %s" % (c["id"], r["error"]))
                return 1
            c["want"] = r["text"]
        for c in ef_cases:
            r = ef_py.get(c["id"]) or {}
            if "error" in r:
                print("✗ Python env_facts 渲染失败 %s: %s" % (c["id"], r["error"]))
                return 1
            c["want"] = r["text"]
        save_fixture(fx)
        print("已用 Python 版写入 want（%d 条 + env_facts %d 条）-> %s"
              % (len(cases), len(ef_cases), FIXTURE))
        return 0

    # ── ③ 覆盖闸门 ───────────────────────────────────────────────────────
    seen = set()
    for c in cases:
        seen.update(c.get("covers") or [])
    for c in ef_cases:
        seen.update(c.get("covers") or [])
    missing = [t for t in REQUIRED_COVERS if t not in seen]

    base_bad, ts_bad, py_err = 0, 0, 0
    for c in cases:
        cid = c["id"]
        pr = py_all.get(cid)
        tr = ts_all.get(cid)
        if pr is None or "error" in (pr or {}):
            py_err += 1
            print("✗ Python 渲染失败 %s: %s" % (cid, (pr or {}).get("error")))
            continue
        if "want" not in c:
            base_bad += 1
            print("✗ fixture 缺 want %s（先跑 --fill-want）" % cid)
        elif pr["text"] != c["want"]:
            base_bad += 1
            print("✗ 基线不可复现 %s covers=%s" % (cid, ",".join(c.get("covers") or [])))
            print("   " + first_diff(c["want"], pr["text"]))
        if tr is None:
            ts_bad += 1
            print("✗ TS 缺条目 %s" % cid)
            continue
        if tr.get("text") != pr["text"]:
            ts_bad += 1
            print("✗ TS≠PY %s covers=%s" % (cid, ",".join(c.get("covers") or [])))
            print("   " + first_diff(pr["text"], tr.get("text") or ""))

    # ── ④ format_env_facts（纯函数，独立一组）─────────────────────────────
    ef_ts = ts_render_env_facts(ef_cases, node) if ef_cases else {}
    ef_base_bad, ef_ts_bad, ef_py_err = 0, 0, 0
    for c in ef_cases:
        cid = c["id"]
        pr = ef_py.get(cid)
        tr = ef_ts.get(cid)
        if pr is None or "error" in (pr or {}):
            ef_py_err += 1
            print("✗ Python env_facts 渲染失败 %s: %s" % (cid, (pr or {}).get("error")))
            continue
        if "want" not in c:
            ef_base_bad += 1
            print("✗ fixture 缺 want %s（先跑 --fill-want）" % cid)
        elif pr["text"] != c["want"]:
            ef_base_bad += 1
            print("✗ env_facts 基线不可复现 %s" % cid)
            print("   " + first_diff(c["want"], pr["text"]))
        if tr is None:
            ef_ts_bad += 1
            print("✗ TS 缺 env_facts 条目 %s" % cid)
            continue
        if tr.get("text") != pr["text"]:
            ef_ts_bad += 1
            print("✗ env_facts TS≠PY %s" % cid)
            print("   " + first_diff(pr["text"], tr.get("text") or ""))

    after = state_sizes()
    grew = [(p, before[p], after[p]) for p in STATE_FILES if after[p] != before[p]]

    print()
    print("合成用例 %d 条 | env 组合 %d | 基线不一致 %d | TS≠PY %d | Python 报错 %d"
          % (len(cases), len(groups), base_bad, ts_bad, py_err))
    print("env_facts 用例 %d 条 | 基线不一致 %d | TS≠PY %d | Python 报错 %d"
          % (len(ef_cases), ef_base_bad, ef_ts_bad, ef_py_err))
    if missing:
        print("✗ 覆盖闸门缺口：%s" % ", ".join(missing))
    else:
        print("✓ 覆盖闸门通过（%s）" % ", ".join(REQUIRED_COVERS))
    if grew:
        print("✗ 生产状态文件被污染：")
        for p, b, a in grew:
            print("   %s  %d → %d 字节" % (p, b, a))
    else:
        print("✓ 生产状态文件 0 增长（%d 个文件）" % len(STATE_FILES))

    ok = (base_bad == 0 and ts_bad == 0 and py_err == 0 and not missing and not grew
          and ef_base_bad == 0 and ef_ts_bad == 0 and ef_py_err == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
