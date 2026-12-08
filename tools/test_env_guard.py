#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_env_guard.py —— 启动期 env 校验（2026-12-08 生产事故回归）。

⭐ 事故：env 文件里写了行内注释 `POLYMAS_MAX_DESC_CHARS=100000 # 说明`，
   systemd 的 EnvironmentFile **不支持行内注释** ⇒ 值变成整串 ⇒ 请求期 int() 抛错
   ⇒ **每次请求 500（50113）**。

本判据钉住两件事：
   A. 坏值 ⇒ **启动就失败**（不许拖到第一个请求）
   B. 好值 ⇒ 校验器不误杀（否则正常启动不了）

跑法：python3 tools/test_env_guard.py
"""
from __future__ import annotations

import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRY = os.path.join(REPO, "src", "main.ts")

#: 启动中止时必须出现的字样（硬编码）
WANT_BAD = "env 配置非法"
#: 校验器自己坏了才会出现的字样（不许是它导致失败）
WANT_SELF_BUG = "校验器自身异常"

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail and not cond:
        print("         " + detail[:300])
    if not cond:
        FAILED.append(name)


def run_with(extra: dict, timeout: int = 25):
    env = dict(os.environ)
    env.update({"POLYMAS_ADDR": "127.0.0.1:0", "POLYMAS_ALLOW_PROD_PORT": "0"})
    env.update(extra)
    try:
        p = subprocess.run(["node", ENTRY], cwd=REPO, env=env, capture_output=True, timeout=timeout)
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace"), (p.stderr or b"").decode("utf-8", "replace")
    except subprocess.TimeoutExpired as e:
        out = (e.stdout or b"").decode("utf-8", "replace") if e.stdout else ""
        err = (e.stderr or b"").decode("utf-8", "replace") if e.stderr else ""
        return "timeout", out, err


print("[A] 坏值 ⇒ 启动即失败")
rc, out, err = run_with({"POLYMAS_MAX_DESC_CHARS": "100000 # 不截断"})
combined = out + err
check("A.1 进程没有正常启动（退出码非 0 / 不是 timeout）", rc not in (0, "timeout"), "rc=%r" % (rc,))
check("A.2 报错含 %r" % WANT_BAD, WANT_BAD in combined, combined[-300:])
check("A.3 指出是行内注释问题", "#" in combined and "EnvironmentFile" in combined, combined[-300:])
check("A.4 不是校验器自己崩了", WANT_SELF_BUG not in combined, combined[-300:])

print("[B] 好值 ⇒ 不误杀（校验器放行）")
# ⚠️ 别让它真起服务（会等到超时，25s）：给一个**校验之后**才失败的 env
#    —— 生产端口 8402 且不设 ALLOW_PROD_PORT ⇒ 立刻抛端口错误。
#    只要报的不是「env 配置非法」，就证明校验器放行了。
rc2, out2, err2 = run_with({"POLYMAS_MAX_DESC_CHARS": "100000",
                            "POLYMAS_ADDR": "127.0.0.1:8402",
                            "POLYMAS_ALLOW_PROD_PORT": ""}, timeout=20)
c2 = out2 + err2
check("B.1 不再报 env 配置非法", WANT_BAD not in c2, c2[-300:])
check("B.2 仍然走完了后续校验（撞到生产端口保护）", "8402" in c2, c2[-300:])

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
