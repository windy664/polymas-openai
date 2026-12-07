#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/mut_smoke_tier.py —— 「真上游 fast 层」判据的**变异测试**（纪律⑧）。

⚠️ 变异点清单在 tools/fixtures/mut_smoke_tier_spec.json（label / old / new / file）。
   改 tools/ci_smoke.py 的 tier 分层逻辑、或改 tools/test_smoke_tier.py 后**必须**重跑。

⭐ 严标准（与 mut_runtime.py / mut_select.py 同级）：
   · 判据**崩溃**（退出码 3 / 输出里有 Traceback / 看不到结论行）算**崩溃**，**不算红**
   · 判据跑完但结论是「通过」算**逃逸**
   · **锚点不唯一**（old 出现 >= 2 次）与**锚点找不到**都算**崩溃**
   · 每次变异后必须**逐字节还原**（sha256 校验）

用法：
   python3 -u tools/mut_smoke_tier.py                 # 全量（CI 跑这个）
   python3 -u tools/mut_smoke_tier.py --only=a,b      # 局部
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REL = os.path.join("tools", "ci_smoke.py")
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_smoke_tier_spec.json")
CHECK = os.path.join(REPO, "tools", "test_smoke_tier.py")
PASS_MARK = "fast 层判据自检通过"
FAIL_MARK = "自检失败"
CRASH_MARK = "自检崩了"


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def main(argv) -> int:
    muts = json.load(io.open(SPEC, encoding="utf-8"))
    only = None
    for a in argv:
        if a.startswith("--only="):
            only = set(x for x in a[len("--only="):].split(",") if x)
    if only is not None:
        miss = sorted(only - set(m["label"] for m in muts))
        if miss:
            print("✗ --only 里的标签不存在: %s" % (miss,))
            return 2
        muts = [m for m in muts if m["label"] in only]

    cache: dict = {}
    red, escaped, crashed, bad_restore = 0, 0, 0, 0
    for m in muts:
        rel = m.get("file") or DEFAULT_REL
        path = os.path.join(REPO, rel)
        if rel not in cache:
            cache[rel] = io.open(path, encoding="utf-8").read()
        text = cache[rel]
        label, old, new = m["label"], m["old"], m["new"]
        n = text.count(old)
        if n == 0:
            print("✗ 变异点找不到: %s (%s)" % (label, rel))
            crashed += 1
            continue
        if n > 1:
            print("✗ 锚点不唯一(%d 处): %s (%s)" % (n, label, rel))
            crashed += 1
            continue
        before = sha(path)
        io.open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
        try:
            proc = subprocess.run([sys.executable, "-u", CHECK],
                                  capture_output=True, cwd=REPO, timeout=900)
            rc = proc.returncode
            out = (proc.stdout or b"").decode("utf-8", "replace")
            err = (proc.stderr or b"").decode("utf-8", "replace")
        finally:
            io.open(path, "w", encoding="utf-8").write(text)
        restored = (before == sha(path))
        if not restored:
            bad_restore += 1
        if rc == 3 or CRASH_MARK in out or "Traceback" in out or "Traceback" in err:
            crashed += 1
            verdict = "**崩溃(判据没跑完)** ✗"
            # 纪律③：崩溃不许沉默 —— 不打印原因的话，CI 上只能看到「崩溃」两个字，
            # 定位不了是判据脆弱还是被测代码真坏（2026-12-07 m_body_empty 就是这样卡住的）。
            print("    ↳ 判据退出码 %s；stdout 尾: %s"
                  % (rc, out[-400:].replace("\n", " ⏎ ")))
            if err.strip():
                print("    ↳ stderr 尾: %s" % err[-400:].replace("\n", " ⏎ "))
        elif PASS_MARK in out and rc == 0:
            escaped += 1
            verdict = "**逃逸** ✗"
        elif FAIL_MARK in out:
            red += 1
            verdict = "红 ✓"
        else:
            crashed += 1
            verdict = "崩溃(无结论行, rc=%s) ✗" % rc
        print("%-40s %-22s 还原%s"
              % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(muts), red, escaped, crashed, bad_restore))
    ok = (red == len(muts) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
