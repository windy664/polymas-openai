#!/usr/bin/env python3
"""tools/mut_frames.py —— 阶段 4a 帧判据的**变异测试**（纪律⑧）。

⭐ 判据写完必须确认它能红：把 TS 源码**临时改坏** ⇒ 对拍必须 FAIL（退出码 1）。
   · 退出码 0 ⇒ **逃逸**（判据没抓到）⇒ 判据不合格
   · 退出码 3 ⇒ SKIP（TS 缺席）⇒ 不算红
   · 其它（崩溃）⇒ 单独记，不算红
   · 还原后 sha256 必须与改前一致

⚠️ 故意**不进 CI**（会临时改坏 src/*.ts，CI 中断会留残留）。开发时跑。
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DQ = chr(34)
BS = chr(92)


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def build_mutations() -> list:
    pydump = os.path.join("src", "openai", "pydump.ts")
    frames = os.path.join("src", "openai", "frames.ts")
    return [
        ("分隔符去掉空格（Python 逗号后有空格）", pydump,
         "parts.join(" + DQ + ", " + DQ + ")",
         "parts.join(" + DQ + "," + DQ + ")"),
        ("控制字符转义改大写十六进制", pydump,
         "out += " + DQ + BS + BS + "u" + DQ + " + c.toString(16).padStart(4, " + DQ + "0" + DQ + ");",
         "out += " + DQ + BS + BS + "u" + DQ + " + c.toString(16).toUpperCase().padStart(4, " + DQ + "0" + DQ + ");"),
        ("孤立代理区间合并退化成逐个报", pydump,
         "if (end === start) {", "if (true) {"),
        ("切块宽度 40 → 41", frames,
         "STREAM_CHUNK_CHARS = 40;", "STREAM_CHUNK_CHARS = 41;"),
        ("tool_call 空 call_id 也写 id/type", frames,
         "if (callId) {", "if (true) {"),
        ("tool_call 空 name 也写 name", frames,
         "if (name) func.set(" + DQ + "name" + DQ + ", name);",
         "if (true) func.set(" + DQ + "name" + DQ + ", name);"),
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
            proc = subprocess.run([sys.executable, os.path.join(REPO, "tools", "diff_frames_ts_py.py")],
                                  capture_output=True, cwd=REPO)
            rc = proc.returncode
        finally:
            io.open(path, "w", encoding="utf-8").write(text)
        after = sha(path)
        restored = (before == after)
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
        print("%-40s %-22s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(muts), red, escaped, crashed, bad_restore))
    ok = (red == len(muts) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
