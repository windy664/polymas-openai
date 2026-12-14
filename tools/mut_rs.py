#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/mut_rs.py —— **Rust** 判据的变异测试（纪律⑧），一条命令跑全部 Rust 套件。

变异点清单：tools/fixtures/mut_rs_spec.json
   每条形如 {label, file, old, new, why, test}；`test` 是 cargo 测试目标
   （`openai_vectors` / `log_vectors` / `log_io_vectors` …）。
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

⭐ 强杀保护（2026-12-13 加，已被真实事故逼出来两次）：
   变异是「改源文件 → 跑测试 → 改回来」。如果进程被 SIGKILL / 前台超时取消，
   `finally` 根本没机会跑 ⇒ 源码里会**永久留下变异版**，下一次运行会把
   「变异版」当基线，判据全绿而实际全是假的。
   ⇒ 变异前先写 `<file>.mutbak`（原文），还原成功后删除；
      启动时先扫一遍 `.mutbak`，有就无条件还原并报出来。
   ⇒ 另装 SIGTERM/SIGINT 处理器转 SystemExit，让 `finally` 有机会执行。

用法：
   python3 tools/mut_rs.py                      # 全部跑
   python3 tools/mut_rs.py --only=fixed1-half-up,frame-id
   python3 tools/mut_rs.py --test=log_vectors   # 只跑某个套件
   python3 tools/mut_rs.py --shard=3/8          # 分片（CI 并行：0/8 … 7/8）
   python3 tools/mut_rs.py --shard=3/8 --list   # 只打印本片标签（不跑 cargo）
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import signal
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(REPO, "tools", "fixtures", "mut_rs_spec.json")
RS = os.path.join(REPO, "rs")
BAK = ".mutbak"


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


# ⚠️ 单个变异最多等这么久（默认 120s）。以前是 1800s ⇒ 某条变异把测试拖成死循环时，
#    整个分片会挂到 30 分钟 job timeout 被 cancel，且日志不落盘 ⇒ 查不出是哪一条。
JUDGE_TIMEOUT = int(os.environ.get("POLYMAS_MUT_TIMEOUT", "120"))


def run_judge(test: str):
    try:
        proc = subprocess.run(
            ["cargo", "test", "--test", test],
            capture_output=True, cwd=RS, timeout=JUDGE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace")
        err = (e.stderr or b"").decode("utf-8", "replace")
        return -9, out, err + "\n[mut_rs] 测试超时（%ds）" % JUDGE_TIMEOUT
    out = (proc.stdout or b"").decode("utf-8", "replace")
    err = (proc.stderr or b"").decode("utf-8", "replace")
    return proc.returncode, out, err


def restore_stale(muts) -> int:
    """上一轮被强杀留下的 `.mutbak`：先无条件还原，别拿变异版当基线。"""
    n = 0
    for rel in sorted(set(m["file"] for m in muts)):
        path = os.path.join(REPO, rel)
        bak = path + BAK
        if not os.path.exists(bak):
            continue
        io.open(path, "w", encoding="utf-8").write(
            io.open(bak, encoding="utf-8").read()
        )
        os.remove(bak)
        print("↺ 还原上次中断留下的变异：%s" % rel)
        n += 1
    return n


def main(argv) -> int:
    # 让 SIGTERM / SIGINT 走 SystemExit ⇒ finally 与 `.mutbak` 都能生效
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, lambda s, f: (_ for _ in ()).throw(SystemExit(128 + s)))
        except (ValueError, OSError):
            pass

    spec = json.load(io.open(SPEC, encoding="utf-8"))
    muts = spec["mutations"]
    only = None
    want_test = None
    shard = None
    do_list = False
    for a in argv:
        if a.startswith("--only="):
            only = set(x for x in a[len("--only="):].split(",") if x)
        elif a.startswith("--test="):
            want_test = a[len("--test="):]
        elif a.startswith("--shard="):
            try:
                k_s, n_s = a[len("--shard="):].split("/")
                shard = (int(k_s), int(n_s))
            except Exception:
                print("✗ --shard 用法: --shard=K/N（如 --shard=3/8）")
                return 2
        elif a == "--list":
            do_list = True
    if only is not None:
        miss = sorted(only - set(m["label"] for m in muts))
        if miss:
            print("✗ --only 里的标签不存在: %s" % (miss,))
            return 2
        muts = [m for m in muts if m["label"] in only]
    if want_test is not None:
        muts = [m for m in muts if m["test"] == want_test]
    if shard is not None:
        k, n = shard
        if n <= 0 or not (0 <= k < n):
            print("✗ --shard 越界: %d/%d" % (k, n))
            return 2
        # 分片按**过滤后的顺序**取模 ⇒ 8 片并集 = 全集、两两不交
        muts = [m for i, m in enumerate(muts) if i % n == k]

    if do_list:
        for m in muts:
            print(m["label"])
        print("本片 %d 个" % len(muts), file=sys.stderr)
        return 0

    restore_stale(muts)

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
        bak = path + BAK
        io.open(bak, "w", encoding="utf-8").write(text)
        restored = False
        try:
            io.open(path, "w", encoding="utf-8").write(text.replace(old, new))
            rc, out, err = run_judge(test)
        finally:
            if os.path.exists(bak):
                io.open(bak, encoding="utf-8").read()  # 只为对称，内容就是 text
            io.open(path, "w", encoding="utf-8").write(text)
            restored = before == sha(path)
            if restored and os.path.exists(bak):
                os.remove(bak)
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
        elif rc == -9:
            crashed += 1
            verdict = "崩溃(测试超时 %ds) ✗" % JUDGE_TIMEOUT
            print("    ↳ 变异后测试没跑完（死循环？）⇒ 调 POLYMAS_MUT_TIMEOUT 或修测试")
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
