#!/usr/bin/env python3
"""tools/diff_tokens_ts_py.py —— 阶段 4a 的 **token 估算对拍**。

判据三层：
   ① TS == Python：23 条用例逐字段比对
   ② **独立硬编码期望**（纪律①）：round(len/4) 的**银行家舍入**与**码点长度**
      （len("ab")/4 = 0.5 ⇒ Python round 给 **0**；len("abcdef")/4 = 1.5 ⇒ **2**）
      —— 这些值是判据里**手算**的，不从被测模块取
   ③ TS 缺席 ⇒ SKIP 退出码 3（不许当绿）

⚠️ 全程离线、零网络、不碰 8402、不读真实凭证。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIX = os.path.join(REPO, "tools", "fixtures", "tokens_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "openai", "tokens.ts")
DQ = chr(34)

# ── 独立硬编码期望（手算：round(len(码点)/4)，Python round 是银行家舍入）──────
EXPECT_VALUE = {
    "tok_empty": 0,      # len 0 ⇒ 0
    "tok_none": 0,       # None ⇒ 0
    "tok_1": 0,          # 0.25 ⇒ 0
    "tok_2": 0,          # 0.5  ⇒ **0**（银行家：取偶）
    "tok_3": 1,          # 0.75 ⇒ 1
    "tok_4": 1,          # 1.0  ⇒ 1
    "tok_5": 1,          # 1.25 ⇒ 1
    "tok_6": 2,          # 1.5  ⇒ **2**（银行家：取偶）
    "tok_10": 2,         # 2.5  ⇒ **2**
    "tok_14": 4,         # 3.5  ⇒ **4**
    "tok_39": 10,        # 9.75 ⇒ 10
    "tok_40": 10,        # 10.0 ⇒ 10
    "tok_cjk": 25,       # 100 个中文字符（码点）⇒ 25
    "tok_mixed": 10,     # 42 码点 ⇒ 10.5 ⇒ **10**（银行家：取偶）
    "tok_emoji": 2,      # 9 个 emoji（Python len = 9 码点）⇒ 2.25 ⇒ 2
    "of_empty": 0,
}
EXPECT_USAGE = {
    "usage_basic": "{" + DQ + "prompt_tokens" + DQ + ": 10, " + DQ + "completion_tokens" + DQ
        + ": 5, " + DQ + "total_tokens" + DQ + ": 15}",
    "usage_empty": "{" + DQ + "prompt_tokens" + DQ + ": 0, " + DQ + "completion_tokens" + DQ
        + ": 0, " + DQ + "total_tokens" + DQ + ": 0}",
}


def py_side(out_path: str) -> int:
    import frames_harness as F

    _PO, _LOG, TOK, _H = F.import_all()
    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        out[c["id"]] = F.run_tokens_case(TOK, c)
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=True))
    return 0


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/openai/tokens.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("token 用例 %d 条" % len(cases))

    work = "/tmp/polymas-tokens-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--tokens-cases", FIX], capture_output=True, cwd=REPO)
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
                print("✗ TS≠PY %s 字段 %s: PY=%r TS=%r" % (cid, k, pr[k], tr[k]))

        if cid in EXPECT_VALUE and pr.get("value") != EXPECT_VALUE[cid]:
            indep_bad += 1
            print("✗ 硬编码期望不符 %s: 期望 %r 实际 %r" % (cid, EXPECT_VALUE[cid], pr.get("value")))
        if cid in EXPECT_USAGE and pr.get("dumped") != EXPECT_USAGE[cid]:
            indep_bad += 1
            print("✗ 硬编码 usage 不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_USAGE[cid], pr.get("dumped")))

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
