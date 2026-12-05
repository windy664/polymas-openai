#!/usr/bin/env python3
"""TS 合成判据 —— 补 199 条生产语料对 11 个修复器的盲区。

背景（2026-12-05 实测）：把 Python 侧这些函数逐个改成「恒等 / 空」，
199 条语料的输出**一条都不变** ⇒ tools/diff_ts_py.py 全绿**证明不了**它们搬对了：
  _repair_raw_newlines / _repair_bad_escapes / _repair_single_quotes / _repair_smart_quotes /
  _strip_outer_fence / _fence_contents / _json_has_protocol_hint / _deepest_content /
  _peek_names / _looks_like_call_attempt / _complete_brackets
而它们恰恰是历史生产真 bug（裸换行 / 坏转义 / 单引号 / 弯引号 / 只补右括号）。

· 输入：tools/fixtures/ts_synth_cases.json（用例 + 每条覆盖的路径）
· 期望：Python 版 parse_agent_reply_safe 的输出（与 diff_ts_py.py 同源；**不硬编码**）
· 被测：TS 版 node src/cli.ts --batch <临时 index.json>
        （用例落成临时语料目录，用完即删；不进仓库、不碰生产状态文件）
· 退出码：0 全一致 / 1 有不一致 / 3 TS 侧缺席或跑不起来（**不许把 SKIP 当绿**）
          2 判据自身跑不起来（fixture 缺失 / 用例不合规）
"""
import io
import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(REPO, "tools", "fixtures", "ts_synth_cases.json")
CLI = os.path.join(REPO, "src", "cli.ts")

SWITCH_KEYS = ("POLYMAS_TOOL_FENCE", "POLYMAS_PLAIN_FINAL", "POLYMAS_BRACKET_COMPLETE")
ENVS = [
    ("default", {}),
    ("POLYMAS_TOOL_FENCE=1", {"POLYMAS_TOOL_FENCE": "1"}),
    ("POLYMAS_PLAIN_FINAL=1", {"POLYMAS_PLAIN_FINAL": "1"}),
    ("POLYMAS_BRACKET_COMPLETE=1", {"POLYMAS_BRACKET_COMPLETE": "1"}),
    ("三个开关全开", {"POLYMAS_TOOL_FENCE": "1", "POLYMAS_PLAIN_FINAL": "1",
                      "POLYMAS_BRACKET_COMPLETE": "1"}),
]


def load_cases():
    if not os.path.exists(CASES):
        print("判据自身跑不起来：fixture 不存在 %s" % CASES)
        return None
    req = json.load(io.open(CASES, encoding="utf-8"))
    cases = req.get("cases") or []
    if not cases:
        print("判据自身跑不起来：fixture 里没有用例")
        return None
    for c in cases:
        if not c.get("path"):
            print("判据自身跑不起来：用例 %s 没有 path 标注" % c.get("id"))
            return None
        if "\r" in (c.get("text") or ""):
            # Python 侧直接吃内存里的串，TS 侧过文件（universal newlines）⇒ 含 \r 就不等价
            print("判据自身跑不起来：用例 %s 含 \\r（两侧读法不等价）" % c["id"])
            return None
    return req["allowed"], cases


def py_run(text, allowed):
    sys.path.insert(0, REPO)
    import polymas_agent as A
    d = {}
    kind, val = A.parse_agent_reply_safe(text, list(allowed), d)
    out = {"kind": kind, "diag": d}
    if kind == "calls":
        out["calls"] = [[n, a] for (n, a) in val]
    else:
        out["text"] = val
    return out


def diff(a, b):
    """字段级差异列表（空 = 一致）；与 tools/diff_ts_py.py 同口径。"""
    bad = []
    if a.get("kind") != b.get("kind"):
        return ["kind: py=%s ts=%s" % (a.get("kind"), b.get("kind"))]
    if a.get("kind") == "calls":
        ca, cb = a.get("calls") or [], b.get("calls") or []
        if len(ca) != len(cb):
            bad.append("calls 条数: py=%d ts=%d" % (len(ca), len(cb)))
        else:
            for i, (x, y) in enumerate(zip(ca, cb)):
                if x[0] != y[0]:
                    bad.append("calls[%d] 工具名: py=%s ts=%s" % (i, x[0], y[0]))
                if x[1] != y[1]:
                    bad.append("calls[%d] args 不逐字一致（py %d 字 / ts %d 字）"
                               % (i, len(x[1]), len(y[1])))
    else:
        if (a.get("text") or "") != (b.get("text") or ""):
            bad.append("text 不逐字一致（py %d 字 / ts %d 字）"
                       % (len(a.get("text") or ""), len(b.get("text") or "")))
    da, db = a.get("diag") or {}, b.get("diag") or {}
    for k in sorted(set(da) | set(db)):
        if da.get(k) != db.get(k):
            bad.append("diag.%s: py=%r ts=%r" % (k, da.get(k), db.get(k)))
    return bad


def ts_batch(cases, allowed, env):
    """跑 TS 批量解析；返回 ({id: 结果}, None) 或 (None, 缺席原因)。"""
    if not os.path.exists(CLI):
        return None, "TS 侧缺席：%s 不存在" % CLI
    with tempfile.TemporaryDirectory() as td:
        os.makedirs(os.path.join(td, "cases"))
        items = []
        for c in cases:
            fn = "cases/%s.txt" % c["id"]
            with io.open(os.path.join(td, fn), "w", encoding="utf-8", newline="") as f:
                f.write(c["text"])
            items.append({"id": c["id"], "file": fn})
        ip = os.path.join(td, "index.json")
        io.open(ip, "w", encoding="utf-8").write(
            json.dumps({"allowed": allowed, "items": items}, ensure_ascii=False))
        e = dict(os.environ)
        e.update(env)
        try:
            p = subprocess.run(["node", CLI, "--batch", ip], capture_output=True,
                               text=True, timeout=300, cwd=REPO, env=e)
        except Exception as ex:
            return None, "TS 侧跑不起来：%r" % (ex,)
        if p.returncode != 0:
            return None, "TS 侧退出码 %d：%s" % (p.returncode, (p.stderr or "")[-600:])
        try:
            return json.loads(p.stdout), None
        except Exception as ex:
            return None, "TS 侧输出不是 JSON：%r" % (ex,)


def main():
    loaded = load_cases()
    if loaded is None:
        return 2
    allowed, cases = loaded
    print("=== TS 合成判据（tools/fixtures/ts_synth_cases.json）===")
    print("用例 %d 条 × 开关组合 %d 种 = %d 次对拍；ALLOWED %d 个"
          % (len(cases), len(ENVS), len(cases) * len(ENVS), len(allowed)))

    print()
    print("── 覆盖表：哪条路径有判据保护 ──")
    groups = {}
    for c in cases:
        groups.setdefault(c["path"], []).append(c)
    for path in sorted(groups):
        cs = groups[path]
        sw = sorted({s for c in cs for s in (c.get("switch") or [])})
        tail = ("  [需 %s]" % ",".join(sw)) if sw else ""
        print("  %2d 条  %s" % (len(cs), path))
        print("          %s%s" % (", ".join(c["id"] for c in cs), tail))

    print()
    print("── 逐组合对拍 ──")
    total_bad = 0
    for label, env in ENVS:
        for k in SWITCH_KEYS:
            os.environ.pop(k, None)
        os.environ.update(env)
        py = {c["id"]: py_run(c["text"], allowed) for c in cases}
        ts, err = ts_batch(cases, allowed, env)
        if ts is None:
            for k in SWITCH_KEYS:
                os.environ.pop(k, None)
            print("  %-24s SKIP：%s" % (label, err))
            print()
            print("=== 合成判据：SKIP（TS 侧缺席 / 跑不起来）===")
            print("（不许当绿；TS 实现落地后本判据才真正生效）")
            return 3
        bad = []
        for c in cases:
            got = ts.get(c["id"])
            if got is None:
                bad.append((c, ["TS 没输出这一条"]))
                continue
            d = diff(py[c["id"]], got)
            if d:
                bad.append((c, d))
        total_bad += len(bad)
        print("  %-24s %d 条中 %d 条不一致" % (label, len(cases), len(bad)))
        for c, d in bad[:10]:
            print("     FAIL %s  ← %s" % (c["id"], c["path"]))
            for line in d[:4]:
                print("          %s" % line)
    for k in SWITCH_KEYS:
        os.environ.pop(k, None)

    print()
    if total_bad:
        print("❌ 合成判据不合格（%d 次对拍不一致）" % total_bad)
        return 1
    print("✅ 合成判据全部一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
