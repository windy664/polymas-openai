#!/usr/bin/env python3
"""tools/mut_http.py —— 阶段 4b-2 响应外壳判据的**变异测试**（纪律⑧）。

⚠️ 变异点清单放在 tools/mut_http_spec.json（每条 = label / old / new）。
   改判据或改 handler.ts 后**必须**重跑：每一条都必须把 diff_http_ts_py.py 打红。

⚠️ streamEmptyGuardOn / fmtStreamEvents 的变异**不在这里**（它们是纯函数，
   4b-4 的流式判据才覆盖）—— 这里打它们会「逃逸」，那是判据边界的正确反映。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = os.path.join("src", "server", "handler.ts")
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_http_spec.json")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def main() -> int:
    path = os.path.join(REPO, REL)
    text = io.open(path, encoding="utf-8").read()
    muts = json.load(io.open(SPEC, encoding="utf-8"))
    red, escaped, crashed, bad_restore = 0, 0, 0, 0
    for m in muts:
        label, old, new = m["label"], m["old"], m["new"]
        if old not in text:
            print("✗ 变异点找不到: %s" % label)
            crashed += 1
            continue
        before = sha(path)
        io.open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
        try:
            proc = subprocess.run([sys.executable,
                                   os.path.join(REPO, "tools", "diff_http_ts_py.py")],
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
        print("%-42s %-16s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(muts), red, escaped, crashed, bad_restore))
    ok = (red == len(muts) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
