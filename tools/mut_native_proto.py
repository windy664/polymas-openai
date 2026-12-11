#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/mut_native_proto.py —— 原生信封解析判据的**变异测试**（纪律⑧）。

变异点清单：tools/fixtures/mut_native_proto_spec.json（label / old / new / file / why）。
判据：tools/test_native_proto.py。

⭐ 为什么必须有这一套（2026-12-07 用户质疑）：
   DSML 判据此前有 21 条，但 src/protocol/native.ts **一个变异点都没有** ⇒
   「判据能不能红」从来没被证明过。而 DSML 是上游写残最频繁的信封，
   三次线上事故（弯引号 / 无名闭合 / invoke 整行丢失）全是事后补判据。
   ⇒ 这套把 8 个守卫逐个改坏，任何一个逃逸都说明对应判据是假绿。

⭐ 2026-12-06 用户要求：**所有测试都在 GitHub Actions 上跑，不在本机跑**
   ⇒ 这 8 个变异原先是在开发机上手工验的，现在搬进 workflow 的 mutation job。

⭐ 严标准（与 mut_ts_gateway.py / mut_smoke_tier.py 同级）：
   · 判据崩溃（退出码 3 / Traceback / 看不到结论行）算**崩溃**，不算红
   · 判据结论是「通过」算**逃逸**
   · 锚点不唯一 / 找不到都算**崩溃**；每次变异后必须逐字节还原（sha256 校验）
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_native_proto_spec.json")
CHECK = os.path.join(REPO, "tools", "test_native_proto.py")
PASS_MARK = "ALL OK"
FAIL_MARK = "FAILED"
CRASH_MARK = "探针崩了"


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
        rel = m["file"]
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
        # 2026-12-08: 一条变异可指定自己的判据（同一个套件里跑多个判据文件），
        #   否则改坏了 A 判据的守卫、却只跑 B 判据 => 必然逃逸。
        check_path = os.path.join(REPO, m["check"]) if m.get("check") else CHECK
        # 每个变异可自带结论词（不同判据文件的收尾文案不一样：有的打 FAILED，
        # 有的打「❌ N 项失败」）⇒ 不写死，交给 spec 指。
        pass_mark = m.get("pass_mark") or PASS_MARK
        fail_mark = m.get("fail_mark") or FAIL_MARK
        before = sha(path)
        io.open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))
        try:
            proc = subprocess.run([sys.executable, "-u", check_path],
                                  capture_output=True, cwd=REPO, timeout=600)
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
        elif pass_mark in out and rc == 0:
            escaped += 1
            verdict = "**逃逸** ✗"
        elif fail_mark in out:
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
