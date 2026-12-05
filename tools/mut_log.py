#!/usr/bin/env python3
"""tools/mut_log.py —— 阶段 4a 日志层判据的**变异测试**（纪律⑧）。

⭐ 把 src/log/*.ts 临时改坏 ⇒ tools/diff_log_ts_py.py 必须 FAIL（退出码 1）。
   逃逸（0）/ SKIP（3）/ 崩溃都不算红；还原后 sha256 必须一致。
⚠️ 故意不进 CI（会临时改坏源码）。
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DQ = chr(34)


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def build_mutations() -> list:
    fmt = os.path.join("src", "log", "format.ts")
    human = os.path.join("src", "log", "human.ts")
    paths = os.path.join("src", "log", "paths.ts")
    summ = os.path.join("src", "log", "summarize.ts")
    return [
        ("万字阈值 10000 → 100000", fmt,
         "if (n >= 10000n) return", "if (n >= 100000n) return"),
        ("human 分段分隔符 竖线 → |", human,
         "segs.join(" + DQ + " │ " + DQ + ")", "segs.join(" + DQ + "|" + DQ + ")"),
        ("off 档少认 none 与 -", paths,
         "e === " + DQ + "off" + DQ + " || e === " + DQ + "none" + DQ + " || e === " + DQ + "-" + DQ,
         "e === " + DQ + "off" + DQ),
        ("preview 截断 200 → 100", summ,
         "pySlice(pyStrip(c), 0, 200)", "pySlice(pyStrip(c), 0, 100)"),
        ("ignored_keys 不过滤", summ,
         "top.filter((k) => !READ_KEYS.includes(k))", "top"),
        ("永远 OK 不报 FAIL", human,
         "ok !== 0n ? " + DQ + "OK " + DQ + " : " + DQ + "FAIL" + DQ,
         DQ + "OK " + DQ),
    ]


def main() -> int:
    muts = build_mutations()
    red, escaped, crashed, bad_restore = 0, 0, 0, 0
    for label, rel, old, new in muts:
        path = os.path.join(REPO, rel)
        text = io.open(path, encoding="utf-8").read()
        if old not in text:
            print("✗ 变异点找不到（源码已变？）: %s / %s" % (label, rel))
            crashed += 1
            continue
        before = sha(path)
        io.open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
        try:
            proc = subprocess.run([sys.executable,
                                   os.path.join(REPO, "tools", "diff_log_ts_py.py")],
                                  capture_output=True, cwd=REPO)
            rc = proc.returncode
        finally:
            io.open(path, "w", encoding="utf-8").write(text)
        restored = (before == sha(path))
        if not restored:
            bad_restore += 1
        if rc == 1:
            red += 1
            verdict = "红 ✓"
        elif rc == 0:
            escaped += 1
            verdict = "**逃逸** ✗"
        elif rc == 3:
            escaped += 1
            verdict = "**SKIP** ✗"
        else:
            crashed += 1
            verdict = "崩溃(%d) ✗" % rc
        print("%-38s %-16s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(muts), red, escaped, crashed, bad_restore))
    ok = (red == len(muts) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
