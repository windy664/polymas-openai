#!/usr/bin/env python3
"""tools/mut_http.py —— 阶段 4b-2 响应外壳判据的**变异测试**（纪律⑧）。

⚠️ 只打 HTTP 外壳相关的变异。streamEmptyGuardOn / fmtStreamEvents 的变异
   **不在这里**（它们是纯函数，4b-4 的流式判据才覆盖）——
   这里打它们会「逃逸」，那是判据边界的正确反映，不是缺陷。
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = os.path.join("src", "server", "handler.ts")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


MUTATIONS = [
    ("Content-Type 少了 charset",
     "application/json; charset=utf-8", "application/json"),
    ("401 文案被改",
     "无效的 API key", "无效 key"),
    ("header 查找退化成大小写敏感",
     "if (k.toLowerCase() === want) return h[k];", "if (k === name) return h[k];"),
    ("clean_time 未知值不再当 off",
     "return s === " + chr(34) + "off" + chr(34) + " || s === " + chr(34) + "agent" + chr(34)
     + " || s === " + chr(34) + "always" + chr(34) + " ? s : " + chr(34) + "off" + chr(34) + ";",
     "return s;"),
    ("Content-Length 与实际字节数不符",
     "String(raw.length)", "String(raw.length + 1)"),
    ("404 文案大小写变了",
     "d.set(" + chr(34) + "error" + chr(34) + ", " + chr(34) + "not found" + chr(34) + ");",
     "d.set(" + chr(34) + "error" + chr(34) + ", " + chr(34) + "Not Found" + chr(34) + ");"),
]


def main() -> int:
    path = os.path.join(REPO, REL)
    text = io.open(path, encoding="utf-8").read()
    red, escaped, crashed, bad_restore = 0, 0, 0, 0
    for label, old, new in MUTATIONS:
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
        print("%-34s %-16s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(MUTATIONS), red, escaped, crashed, bad_restore))
    ok = (red == len(MUTATIONS) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
