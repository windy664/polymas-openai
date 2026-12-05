#!/usr/bin/env python3
"""tools/test_upstream_synth.py —— 阶段 3a（上游客户端搬 TS）的**合成判据**。

⭐ 四条判据（全部要过才绿）：
   ① **Python 基线可复现**：Python 版重跑 == fixture 里的 want（逐字）
   ② **TS == Python**（逐字；错误用例比归一化后的 error 码）
   ③ **覆盖闸门**：SSE 全部风险点 / 凭证三级 / 超时分档 / 解码语义 必须各有用例
   ④ **decode 全量扫**：1 字节 + 2 字节全组合 + 3/4 字节边界网格（TS == Python）

⚠️ 全程离线：子进程里装了**网络绊线**（urlopen / subprocess.run / 所有 PO 触网入口
   全换成「立刻抛」）⇒ 判据能跑完 = 零网络、零 ssh、不碰 8402。
⚠️ 全部凭证都是 FAKE_* 占位符，cookie 文件写在固定的合成临时目录里；
   **绝不读** ~/.local/share/polymas-openai/cookies.json。
⚠️ 纪律②：先 isolate_state 再导 polymas_openai；跑完核对生产四个状态文件 0 增长。

用法：
    python3 tools/test_upstream_synth.py                # 判据
    python3 tools/test_upstream_synth.py --fill-want    # 用 Python 版重算 want

退出码：0 = 全绿；1 = 有不一致 / 覆盖缺口；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIXTURE = os.path.join(REPO, "tools", "fixtures", "upstream_synth_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_UPSTREAM_DIR = os.path.join(REPO, "src", "upstream")

#: 固定合成临时目录（**路径要稳定** ⇒ creds 的 want 里含它）
TMP = "/tmp/polymas-upstream-synth"
#: 子进程工作目录（**不能放在 TMP 里** ⇒ 否则会被 restore_tmp 当垃圾清掉）
WORK = "/tmp/polymas-upstream-synth-work"

#: 覆盖闸门：这些路径**必须**至少有 1 条用例（防止判据被悄悄削薄）
REQUIRED_COVERS = (
    "body", "headers", "headers_sse", "clean_time", "model", "timeout_or", "timeout",
    "unicode", "post_json_path",
    "sse_dispatch", "sse_accum", "sse_chunk", "sse_blank", "sse_case", "sse_reset",
    "sse_nonutf8", "sse_nondict", "chat_once",
    "decode", "splitlines", "unquote", "sysprompt", "config_error",
    "creds_env", "creds_file", "creds_sidecar", "creds_none", "creds_priority",
    "school_id", "cookie_file", "cookie_value", "jwt_field", "b64", "uinfo_field",
    "auth_expired", "json_or_sse", "post_json", "error_class",
)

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
    return ("首个差异 @%d\n    PY: %r\n    XX: %r" % (i, a[lo:i + 60], b[lo:i + 60]))


# ── 子进程入口：用 Python 版跑一批用例（**装了网络绊线**）───────────────────
def run_group(cases_path: str, out_path: str) -> int:
    import upstream_harness as H

    PO = H.import_gateway()
    H.install_tripwire(PO)

    fx = json.load(io.open(cases_path, encoding="utf-8"))
    tmp = os.environ.get("UPSTREAM_SYNTH_TMP") or ""
    out = {}
    for c in fx["cases"]:
        try:
            out[c["id"]] = H.run_case(PO, c, tmp)
        except H.NetworkTripwire as e:
            out[c["id"]] = {"_py_exc": "NETWORK_TRIPWIRE: %s" % e}
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = {"_py_exc": "%s: %s" % (type(e).__name__, e)}
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
    return 0


def build_child_env(env: dict) -> dict:
    child = {k: v for k, v in os.environ.items() if not k.startswith("POLYMAS_")}
    child.update(env)
    child["UPSTREAM_SYNTH_TMP"] = TMP
    return child


def case_env(fx: dict, case: dict):
    env = dict(fx.get("base_env") or {})
    env.update(case.get("env") or {})
    # ⚠️ 用例自带 cookie 文件 ⇒ 把 POLYMAS_COOKIE_FILE 指到它（否则读的是缺省路径）
    if case.get("cookie_file") and "POLYMAS_COOKIE_FILE" not in (case.get("env") or {}):
        env["POLYMAS_COOKIE_FILE"] = "__TMP__/" + case["cookie_file"]
    unset = list(fx.get("base_unset") or []) + list(case.get("unset") or [])
    for k in unset:
        env.pop(k, None)
    env = {k: str(v).replace("__TMP__", TMP) for k, v in env.items()}
    return env, unset


def env_signature(env: dict, unset: list) -> str:
    return json.dumps([env, sorted(unset)], sort_keys=True, ensure_ascii=False)


def group_cases(fx: dict):
    groups = {}
    for c in fx["cases"]:
        env, unset = case_env(fx, c)
        sig = env_signature(env, unset)
        groups.setdefault(sig, {"env": env, "unset": unset, "cases": []})["cases"].append(c)
    return groups


def prepare_tmp(cases: list) -> dict:
    """建合成临时目录 + 写各用例的假 cookie 文件，返回快照（供还原）。"""
    shutil.rmtree(TMP, ignore_errors=True)
    os.makedirs(TMP, exist_ok=True)
    snap = {}
    for c in cases:
        name = c.get("cookie_file")
        content = c.get("cookie_file_content")
        if not name:
            continue
        if content is not None:
            io.open(os.path.join(TMP, name), "w", encoding="utf-8").write(content)
            snap[name] = content
        else:
            snap[name] = None
    return snap


def restore_tmp(snap: dict) -> None:
    """⭐ 把 tmp 目录还原成初始状态。

    ⚠️ 必须做：Python 的 sidecar 分支会**落盘** cookie 文件（load_credentials 的副作用），
    若不还原，随后跑的 TS 子进程就会看到这份文件 ⇒ 走「文件级」而不是「sidecar 级」
    ⇒ 判据假红（实测踩到）。
    """
    for f in os.listdir(TMP):
        if f not in snap:
            os.remove(os.path.join(TMP, f))
    for name, content in snap.items():
        p = os.path.join(TMP, name)
        if content is None:
            if os.path.exists(p):
                os.remove(p)
        else:
            io.open(p, "w", encoding="utf-8").write(content)


def py_run_group(cases: list, env: dict) -> dict:
    work = WORK
    os.makedirs(work, exist_ok=True)
    cp = os.path.join(work, "cases.json")
    op = os.path.join(work, "py_out.json")
    io.open(cp, "w", encoding="utf-8").write(json.dumps({"cases": cases}, ensure_ascii=False))
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--run-group", cp, op],
                          capture_output=True, env=build_child_env(env), cwd=REPO)
    if proc.returncode != 0:
        raise RuntimeError("Python 子进程失败 exit=%d\n%s"
                           % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
    return json.loads(io.open(op, encoding="utf-8").read())


def ts_run_group(cases: list, env: dict, node: str) -> dict:
    work = WORK
    os.makedirs(work, exist_ok=True)
    cp = os.path.join(work, "ts_cases.json")
    io.open(cp, "w", encoding="utf-8").write(json.dumps({"cases": cases}, ensure_ascii=False))
    proc = subprocess.run([node, TS_CLI, "--upstream-cases", cp],
                          capture_output=True, env=build_child_env(env), cwd=REPO)
    if proc.returncode != 0:
        raise RuntimeError("TS 侧运行失败 exit=%d\n%s"
                           % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
    return json.loads(proc.stdout.decode("utf-8"))


def sweep_cases() -> list:
    """decode 全量扫：1 字节 + 2 字节全组合 + 3/4 字节边界网格。"""
    out = []
    for b in range(256):
        out.append({"id": "sw1_%02x" % b, "kind": "decode", "covers": ["decode"],
                    "bytes_hex": "%02x" % b})
    for a in range(256):
        for b in range(256):
            out.append({"id": "sw2_%02x%02x" % (a, b), "kind": "decode",
                        "covers": ["decode"], "bytes_hex": "%02x%02x" % (a, b)})
    thirds = (0x00, 0x7F, 0x80, 0xBF, 0xC0, 0xFF)
    for a in (0xE0, 0xE1, 0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF3, 0xF4, 0xF5, 0xC2, 0xDF):
        for b in range(256):
            for t in thirds:
                out.append({"id": "sw3_%02x%02x%02x" % (a, b, t), "kind": "decode",
                            "covers": ["decode"], "bytes_hex": "%02x%02x%02x" % (a, b, t)})
    for pre in ((0xF0, 0x90), (0xF4, 0x8F), (0xF1, 0x80), (0xF0, 0x80), (0xF4, 0x90)):
        for t in thirds:
            for u in thirds:
                out.append({"id": "sw4_%02x%02x%02x%02x" % (pre[0], pre[1], t, u),
                            "kind": "decode", "covers": ["decode"],
                            "bytes_hex": "%02x%02x%02x%02x" % (pre[0], pre[1], t, u)})
    return out


def main(argv: list) -> int:
    if argv and argv[0] == "--run-group":
        return run_group(argv[1], argv[2])

    if not os.path.isdir(TS_UPSTREAM_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/upstream/ 或 src/cli.ts）—— **不许当绿**")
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

    fx = json.load(io.open(FIXTURE, encoding="utf-8"))
    cases = fx["cases"]
    groups = group_cases(fx)
    print("合成用例 %d 条 / %d 个 env 组合" % (len(cases), len(groups)))

    before = state_sizes()
    snap = prepare_tmp(cases)

    py_all, ts_all = {}, {}
    for sig in sorted(groups):
        g = groups[sig]
        py_all.update(py_run_group(g["cases"], g["env"]))
        restore_tmp(snap)
        ts_all.update(ts_run_group(g["cases"], g["env"], node))
        restore_tmp(snap)

    if argv and argv[0] == "--fill-want":
        bad = 0
        for c in cases:
            r = py_all.get(c["id"]) or {}
            if "_py_exc" in r:
                bad += 1
                print("✗ Python 跑失败 %s: %s" % (c["id"], r["_py_exc"]))
                continue
            c["want"] = r
        io.open(FIXTURE, "w", encoding="utf-8").write(
            json.dumps(fx, ensure_ascii=False, indent=1))
        print("已用 Python 版写入 want（%d 条，失败 %d）-> %s" % (len(cases), bad, FIXTURE))
        return 1 if bad else 0

    # ── ③ 覆盖闸门 ───────────────────────────────────────────────────────
    seen = set()
    for c in cases:
        seen.update(c.get("covers") or [])
    missing = [t for t in REQUIRED_COVERS if t not in seen]

    base_bad, ts_bad, py_err = 0, 0, 0
    for c in cases:
        cid = c["id"]
        pr = py_all.get(cid)
        tr = ts_all.get(cid)
        if pr is None:
            py_err += 1
            print("✗ Python 缺条目 %s" % cid)
            continue
        exc = pr.get("_py_exc")
        if exc:
            py_err += 1
            print("✗ Python 抛异常/触网 %s: %s" % (cid, exc))
            continue
        if "want" not in c:
            base_bad += 1
            print("✗ fixture 缺 want %s（先跑 --fill-want）" % cid)
        elif pr != c["want"]:
            base_bad += 1
            print("✗ 基线不可复现 %s covers=%s" % (cid, ",".join(c.get("covers") or [])))
            print("   " + first_diff(json.dumps(c["want"], ensure_ascii=False, sort_keys=True),
                                    json.dumps(pr, ensure_ascii=False, sort_keys=True)))
        if tr is None:
            ts_bad += 1
            print("✗ TS 缺条目 %s" % cid)
            continue
        if tr != pr:
            ts_bad += 1
            print("✗ TS≠PY %s covers=%s" % (cid, ",".join(c.get("covers") or [])))
            print("   " + first_diff(json.dumps(pr, ensure_ascii=False, sort_keys=True),
                                    json.dumps(tr, ensure_ascii=False, sort_keys=True)))

    # ── ④ decode 全量扫 ─────────────────────────────────────────────────
    sweep = sweep_cases()
    sweep_env = dict(fx.get("base_env") or {})
    sweep_env = {k: str(v).replace("__TMP__", TMP) for k, v in sweep_env.items()}
    sw_py = py_run_group(sweep, sweep_env)
    sw_ts = ts_run_group(sweep, sweep_env, node)
    sw_bad = 0
    for c in sweep:
        cid = c["id"]
        if sw_py.get(cid) != sw_ts.get(cid):
            sw_bad += 1
            if sw_bad <= 5:
                print("✗ decode 扫不一致 %s: PY=%r TS=%r"
                      % (cid, sw_py.get(cid), sw_ts.get(cid)))

    after = state_sizes()
    grew = [(p, before[p], after[p]) for p in STATE_FILES if after[p] != before[p]]

    print()
    print("合成用例 %d 条 | env 组合 %d | 基线不一致 %d | TS≠PY %d | Python 异常 %d"
          % (len(cases), len(groups), base_bad, ts_bad, py_err))
    print("decode 全量扫 %d 条 | 不一致 %d" % (len(sweep), sw_bad))
    if missing:
        print("✗ 覆盖闸门缺口：%s" % ", ".join(missing))
    else:
        print("✓ 覆盖闸门通过（%d 个标签）" % len(REQUIRED_COVERS))
    if grew:
        print("✗ 生产状态文件被污染：")
        for p, b, a in grew:
            print("   %s  %d → %d 字节" % (p, b, a))
    else:
        print("✓ 生产状态文件 0 增长（%d 个文件）" % len(STATE_FILES))

    ok = (base_bad == 0 and ts_bad == 0 and py_err == 0 and sw_bad == 0
          and not missing and not grew)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
