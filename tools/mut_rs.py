#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/mut_rs.py —— **Rust** 判据的变异测试（纪律⑧），一条命令跑全部 Rust 套件。

变异点清单：tools/fixtures/mut_rs_spec.json
   每条形如 {label, file, old, new, why, test}；`test` 是 cargo 测试目标
   （`openai_vectors` / `log_vectors` …）。
   判据文件：rs/tests/<test>.rs。

⭐ 为什么要有这一套：
   这些判据验的是**客户端看得见的东西**（响应帧字节、日志行、隐私摘要）。
   判据绿不代表判据有效 —— 必须逐个把实现改坏，证明它真的会红。

⭐ 严标准（与 mut_bareargs.py / mut_ts_gateway.py 同级）：
   · 变异后**编译不过**算崩溃（不是红）：那说明变异打偏了，不是判据抓住了
   · 判据全部通过（`test result: ok.`）算**逃逸**
   · 看不到 `test result:` 行也算崩溃
   · 锚点必须**唯一**；每次变异后必须逐字节还原（sha256 校验）
   · 基线不绿直接退 2（否则后面的「红」可能全是别的原因）

用法：
   python3 tools/mut_rs.py                      # 全部跑
   python3 tools/mut_rs.py --only=fixed1-half-up,frame-id
   python3 tools/mut_rs.py --test=log_vectors   # 只跑某个套件
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_rs_spec.json")
RS = os.path.join(REPO, "rs")


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def run_judge(test: str):
    proc = subprocess.run(
        ["cargo", "test", "--test", test],
        capture_output=True, cwd=RS, timeout=1800,
    )
    out = (proc.stdout or b"").decode("utf-8", "replace")
    err = (proc.stderr or b"").decode("utf-8", "replace")
    return proc.returncode, out, err


def main(argv) -> int:
    spec = json.load(io.open(SPEC, encoding="utf-8"))
    muts = spec["mutations"]
    only = None
    want_test = None
    for a in argv:
        if a.startswith("--only="):
            only = set(x for x in a[len("--only="):].split(",") if x)
        elif a.startswith("--test="):
            want_test = a[len("--test="):]
    if only is not None:
        miss = sorted(only - set(m["label"] for m in muts))
        if miss:
            print("✗ --only 里的标签不存在: %s" % (miss,))
            return 2
        muts = [m for m in muts if m["label"] in only]
    if want_test is not None:
        muts = [m for m in muts if m["test"] == want_test]

    # 基线：未变异时必须全绿
    for test in sorted(set(m["test"] for m in muts)):
        rc, out, err = run_judge(test)
        if rc != 0 or "test result: ok." not in out:
            print("✗ 基线不绿（%s），先修判据再谈变异（rc=%s）" % (test, rc))
            print(out[-2000:])
            print(err[-2000:])
            return 2

    red, escaped, crashed, bad_restore = 0, 0, 0, 0
    for m in muts:
        rel, label, old, new, test = m["file"], m["label"], m["old"], m["new"], m["test"]
        path = os.path.join(REPO, rel)
        before = sha(path)
        text = io.open(path, encoding="utf-8").read()
        n = text.count(old)
        if n != 1:
            crashed += 1
            print("%-38s %-22s 锚点出现 %d 次" % (label, "**崩溃(锚点不唯一)** ✗", n))
            continue
        try:
            io.open(path, "w", encoding="utf-8").write(text.replace(old, new))
            rc, out, err = run_judge(test)
        finally:
            io.open(path, "w", encoding="utf-8").write(text)
        restored = before == sha(path)
        if not restored:
            bad_restore += 1
        blob = out + err
        if "could not compile" in blob:
            crashed += 1
            verdict = "**崩溃(编译不过=变异打偏)** ✗"
            print("    ↳ %s" % blob[-500:].replace("\n", " ⏎ "))
        elif "test result: FAILED" in out:
            red += 1
            verdict = "红 ✓"
        elif "test result: ok." in out and rc == 0:
            escaped += 1
            verdict = "**逃逸** ✗"
        else:
            crashed += 1
            verdict = "崩溃(无结论行, rc=%s) ✗" % rc
            print("    ↳ stdout 尾: %s" % out[-300:].replace("\n", " ⏎ "))
        print("%-38s %-22s 还原%s" % (label, verdict, "一致" if restored else "**不一致**"))

    print()
    print("变异 %d 个 | 红 %d | 逃逸 %d | 崩溃 %d | 还原不一致 %d"
          % (len(muts), red, escaped, crashed, bad_restore))
    ok = (red == len(muts) and bad_restore == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
