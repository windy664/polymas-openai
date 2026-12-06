#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/check_undeclared.py —— 静态闸门：源码里**不许有未声明的标识符**（TS2304）。

⭐ 为什么需要：2026-12-07 生产事故 —— `src/server/stream.ts` 用了**从未声明**的 `tailErr`
   ⇒ 运行时 ReferenceError ⇒ 被 `catch { /* pass */ }` 吞掉 ⇒ 流式请求「答复照给、日志全丢」。
   node 直跑 .ts（只剥类型、**不做类型检查**）⇒ 这类错误编译期没人管，只会在运行时炸。

⭐ 怎么查：`deno check --no-lock src/main.ts`（会拉进整个依赖图），只认 **TS2304**。
   仓库里还有二十多个其它类型噪声（TS2345 / TS2339 / TS2531 …）——那些是既有的松散类型，
   与运行时无关，**不**纳入门槛（否则门槛永远红，等于没有）。

⚠️ 不用 `cmd | grep -q`（CI 里的 SIGPIPE 陷阱）：先落文件再数。
⚠️ 本机没有 deno ⇒ **明确失败**，不许静默跳过（纪律③：静默失败不许静默）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = "src/main.ts"
# ⭐ 硬编码期望（纪律①）：不引用被测模块的任何常量
WANT_UNDECLARED = 0

PAT = re.compile(r"TS2304[^\n]*Cannot find name '([^']+)'")


def main() -> int:
    deno = shutil.which("deno")
    if not deno:
        print("❌ 本机没有 deno ⇒ 静态闸门跑不了（不许静默跳过，装 deno 或在 CI 里加 setup-deno）")
        return 2

    fd, path = tempfile.mkstemp(suffix=".deno-check.log")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            proc = subprocess.run(
                [deno, "check", "--no-lock", ENTRY],
                cwd=REPO, stdout=fh, stderr=subprocess.STDOUT, timeout=900,
            )
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass

    hits = PAT.findall(text)
    names = sorted(set(hits))
    print("deno check 退出码 %s（其它类型噪声不计入）；TS2304 命中 %d 处" % (proc.returncode, len(hits)))
    for n in names:
        print("  ❌ 未声明标识符：%s" % n)

    if len(hits) != WANT_UNDECLARED:
        print("❌ 静态闸门失败：未声明标识符 %d 处（期望 %d）" % (len(hits), WANT_UNDECLARED))
        return 1
    print("✅ 源码里没有未声明的标识符")
    return 0


if __name__ == "__main__":
    sys.exit(main())
