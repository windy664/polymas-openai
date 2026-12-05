#!/usr/bin/env python3
"""tools/mut_reasoning.py —— 思考链闸门判据的**变异测试**（纪律⑧）。

⭐ 重点打三处最容易错的地方：
   · hold=32 的放行边界
   · 长度/切片必须按**码点**（思考里有 emoji）
   · 连续孤立代理的区间合并（与 frames 共用的坑）
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REL = os.path.join("src", "reasoning", "gate.ts")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


MUTATIONS = [
    ("hold 余量 32 → 16",
     "export const GATE_HOLD = 32;", "export const GATE_HOLD = 16;"),
    ("封顶 keep 不减已放行字数",
     "const keep = Math.max(0, this.cap - this.sent);", "const keep = this.cap;"),
    ("sent 按 UTF-16 长度累加",
     "this.sent += pyLen(head);", "this.sent += head.length;"),
    ("hold 切片按码元（emoji 会漂）",
     "out.push(pySlice(this.buf, 0, n - this.hold));",
     "out.push(this.buf.slice(0, n - this.hold));"),
    ("pending 尾巴不再丢弃（漏半个草稿）",
     "if (this.pending) {", "if (false) {"),
    ("草稿占位串被改字",
     "已隐藏", "已隐藏X"),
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
                                   os.path.join(REPO, "tools", "diff_reasoning_ts_py.py")],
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
        print("%-32s %-16s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(MUTATIONS), red, escaped, crashed, bad_restore))
    ok = (red == len(MUTATIONS) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
