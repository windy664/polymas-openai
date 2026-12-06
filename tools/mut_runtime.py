#!/usr/bin/env python3
"""tools/mut_runtime.py —— 阶段 5d-1「Gateway 运行时层」判据的**变异测试**（纪律⑧）。

⚠️ 变异点清单放在 tools/fixtures/mut_runtime_spec.json（每条 = label / old / new / file）。
   改判据或改 src/gateway/runtime.ts 后**必须**重跑：每一条都必须把
   diff_runtime_ts_py.py 打红。

⭐ 严标准（与 mut_select.py / mut_catalog.py / mut_speed.py 同级）：
   · TS / Python 侧**运行失败**算**崩溃**，**不算红**
   · SKIP / 退出码 0 算**逃逸**
   · **锚点不唯一**（old 出现 >= 2 次）与**锚点找不到**都算**崩溃**

用法：
   python3 -u tools/mut_runtime.py                    # 全量（CI 跑这个）
   python3 -u tools/mut_runtime.py --only=a,b,c       # 局部消逃逸
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REL = os.path.join("src", "gateway", "runtime.ts")
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_runtime_spec.json")
DIFF = os.path.join(REPO, "tools", "diff_runtime_ts_py.py")
RUN_FAIL = ("TS 侧运行失败", "TS 侧输出不是合法 JSON", "TS 侧缺用例")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def main(argv) -> int:
    muts = json.load(io.open(SPEC, encoding="utf-8"))
    # --only=a,b,c ⇒ 只跑指定标签（局部消逃逸时用；**完整套件仍交给 CI**）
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
            proc = subprocess.run([sys.executable, DIFF], capture_output=True, cwd=REPO)
            rc = proc.returncode
            out = proc.stdout.decode("utf-8", "replace")
        finally:
            io.open(path, "w", encoding="utf-8").write(text)
        restored = (before == sha(path))
        if not restored:
            bad_restore += 1
        if any(k in out for k in RUN_FAIL):
            crashed += 1
            verdict = "**崩溃(运行失败)** ✗"
        elif rc == 1:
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
