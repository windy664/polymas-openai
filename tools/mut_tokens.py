#!/usr/bin/env python3
"""tools/mut_tokens.py —— 阶段 4a token 判据的**变异测试**（纪律⑧）。

⭐ 三个最容易做错的点各打一枪：
   ① 换算系数 4（opencode 口径）
   ② 银行家舍入（round(0.5)=0 / round(1.5)=2）
   ③ len() 数**码点**而不是 UTF-16 长度（emoji）
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOK = os.path.join("src", "openai", "tokens.ts")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


MUTATIONS = [
    ("换算系数 4 → 5", "CHARS_PER_TOKEN = 4;", "CHARS_PER_TOKEN = 5;"),
    ("银行家舍入退化成五入",
     "return f % 2 === 0 ? f : f + 1;", "return f + 1;"),
    ("码点长度退化成 UTF-16 长度",
     "pyLen(text) / CHARS_PER_TOKEN", "text.length / CHARS_PER_TOKEN"),
]


def main() -> int:
    path = os.path.join(REPO, TOK)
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
                                   os.path.join(REPO, "tools", "diff_tokens_ts_py.py")],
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
