#!/usr/bin/env python3
"""tools/diff_reasoning_ts_py.py —— 阶段 4b 的**思考链闸门对拍**。

判据三层：
   ① TS == Python：35 条用例逐字段比对（含跨块 / astral / 封顶 / pending）
   ② **独立硬编码期望**（纪律①）：草稿占位串 / hold=32 的放行边界 /
      cap 封顶的 keep 计算 / tool_calls 的 id 形状 —— 全部手写
   ③ TS 缺席 ⇒ SKIP 退出码 3（不许当绿）

⚠️ 全程离线：只 import polymas_agent（纯函数），不导网关、不触网、不写任何状态文件。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tools", "fixtures", "reasoning_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "reasoning", "gate.ts")
DQ = chr(34)
NL = chr(10)
EMOJI = chr(0x1F600)

#: 草稿占位串（**硬编码**，不引用被测模块的常量）
MARKER = NL + "…（此处是上游的 JSON 草稿，已隐藏）" + NL

EXPECT_STRIP = {
    "strip_empty": ("", 0),
    "strip_none": ("普通思考，没有草稿", 0),
    "strip_one": ("前缀" + MARKER + "后缀", 1),
    "strip_multi": ("a" + MARKER + "b" + MARKER + "c", 2),
    "strip_broken": ("前缀" + MARKER, 1),
    "strip_astral": ((EMOJI + EMOJI) + MARKER + EMOJI, 1),
    "strip_sq": (MARKER, 1),
    "strip_ws": (MARKER, 1),
}
EXPECT_SAN = {
    "san_empty": "",
    "san_plain": "abc",
    "san_cap": "a" * 10,
    "san_cap0": "abc",
    "san_rstrip": "abc",
    "san_astral_cap": EMOJI * 5,
}
EXPECT_TC = {
    "tc_empty": "[]",
    "tc_one": "[{" + DQ + "id" + DQ + ": " + DQ + "call_0_123" + DQ + ", " + DQ + "type" + DQ
        + ": " + DQ + "function" + DQ + ", " + DQ + "function" + DQ + ": {" + DQ + "name" + DQ
        + ": " + DQ + "read" + DQ + ", " + DQ + "arguments" + DQ + ": " + DQ + "{}" + DQ + "}}]",
}
#: gate 的硬编码期望（hold=32 ⇒ 不足 32 码点一律不放行）
EXPECT_GATE = {
    "gate_basic": {"outs": ["", "", ""], "flush": "abc", "sent": 3, "cut": False},
    "gate_long": {"outs": ["a" * 18], "flush": "a" * 32, "sent": 50},
    "gate_hold31": {"outs": [""], "flush": "x" * 31},
    "gate_hold32": {"outs": [""], "flush": "x" * 32},
    "gate_hold33": {"outs": ["x"], "flush": "x" * 32},
    "gate_pending": {"outs": ["前缀"], "flush": MARKER, "drafts": 1},
    "gate_cap": {"outs": ["", "a" * 15 + "b" * 5, ""], "flush": "", "cut": True, "sent": 20},
    "gate_after_cut": {"outs": ["a" * 10, ""], "flush": "", "cut": True, "sent": 10},
    "gate_total": {"cut": True, "sent": 5, "cut_info": {"cut": True, "shown": 5, "total": 999}},
    "gate_cap_after_send": {"outs": ["a" * 8, "a" * 32 + "b" * 10], "flush": "",
                             "cut": True, "sent": 50},
    "gate_pending_astral": {"outs": [EMOJI + EMOJI], "flush": MARKER, "sent": 2},
    # ⚠️ sent 是 **flush 之后**读的：feed 放行 8 + flush 放行 32 = 40
    "gate_hold_astral": {"outs": [EMOJI * 8], "flush": EMOJI * 32, "sent": 40},
}


def py_side(out_path: str) -> int:
    sys.path.insert(0, REPO)
    import polymas_agent as A

    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        kind = c["kind"]
        if kind == "strip":
            o, n = A.strip_reasoning_drafts(c.get("text") or "")
            out[c["id"]] = {"out": o, "n": n}
        elif kind == "sanitize":
            info = {} if c.get("want_info") else None
            o = A.sanitize_reasoning(c.get("text") or "", c.get("cap"), info)
            out[c["id"]] = {"out": o, "info": info}
        elif kind == "gate":
            g = A.ReasoningGate(c.get("cap"))
            outs = [g.feed(x) for x in (c.get("chunks") or [])]
            fl = g.flush()
            out[c["id"]] = {"outs": outs, "flush": fl, "drafts": g.drafts,
                            "sent": g.sent, "cut": g.cut,
                            "cut_info": g.cut_info(c.get("total"))}
        elif kind == "tool_calls":
            calls = [tuple(x) for x in (c.get("calls") or [])]
            out[c["id"]] = {"dumped": json.dumps(
                A.tool_calls_of(calls, c.get("stamp") or ""), ensure_ascii=False)}
        else:
            raise AssertionError("未知 kind: %r" % (kind,))
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=True))
    return 0


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/reasoning/gate.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("思考链用例 %d 条" % len(cases))

    work = "/tmp/polymas-reasoning-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--reasoning-cases", FIX], capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    ts = json.loads(proc.stdout.decode("utf-8"))

    bad, indep_bad, cover = 0, 0, {}
    for c in cases:
        cid = c["id"]
        for t in (c.get("covers") or []):
            cover[t] = cover.get(t, 0) + 1
        pr, tr = py.get(cid), ts.get(cid)
        if pr is None or tr is None:
            bad += 1
            print("✗ 缺条目 %s (PY=%s TS=%s)" % (cid, pr is not None, tr is not None))
            continue
        if sorted(pr.keys()) != sorted(tr.keys()):
            bad += 1
            print("✗ 字段集不同 %s: PY=%s TS=%s" % (cid, sorted(pr.keys()), sorted(tr.keys())))
            continue
        for k in pr:
            if pr[k] != tr[k]:
                bad += 1
                print("✗ TS≠PY %s 字段 %s" % (cid, k))
                print("   PY=%r" % (pr[k],))
                print("   TS=%r" % (tr[k],))

        # ── ② 独立硬编码期望 ──
        if cid in EXPECT_STRIP:
            eo, en = EXPECT_STRIP[cid]
            if (pr.get("out"), pr.get("n")) != (eo, en):
                indep_bad += 1
                print("✗ 硬编码 strip 不符 %s: 期望 %r 实际 %r"
                      % (cid, (eo, en), (pr.get("out"), pr.get("n"))))
        if cid in EXPECT_SAN and pr.get("out") != EXPECT_SAN[cid]:
            indep_bad += 1
            print("✗ 硬编码 sanitize 不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_SAN[cid], pr.get("out")))
        if cid == "san_info":
            want = {"cut": True, "shown": 10, "total": 50, "cap": 10}
            if pr.get("info") != want:
                indep_bad += 1
                print("✗ 硬编码 info 不符: 期望 %r 实际 %r" % (want, pr.get("info")))
        if cid in EXPECT_TC and pr.get("dumped") != EXPECT_TC[cid]:
            indep_bad += 1
            print("✗ 硬编码 tool_calls 不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_TC[cid], pr.get("dumped")))
        if cid in EXPECT_GATE:
            for k, v in EXPECT_GATE[cid].items():
                if pr.get(k) != v:
                    indep_bad += 1
                    print("✗ 硬编码 gate 不符 %s.%s: 期望 %r 实际 %r" % (cid, k, v, pr.get(k)))

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
