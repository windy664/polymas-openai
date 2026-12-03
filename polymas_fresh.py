#!/usr/bin/env python3
"""polymas_fresh.py —— **「跑着的实例是不是最新代码」**的可查证判据。

⭐⭐⭐ **为什么要有这个**（2026-12-02 用户提问驱动）：

   「你每次更新完后，网关是不是都是最新的？」——
   原来**没有机制保证**：改了文件**不会**自动重启
   （systemd 的 `Restart=always` 只在进程挂了才拉起）
   ⇒ 「是不是最新」取决于**有没有人记得 restart**。

   ⇒ 本模块把这件事变成**可查证的事实**（不靠「我记得吗」）：
     · 进程知道自己的**启动时刻**（/proc/<pid>/stat 第 22 字段 + /proc/uptime）；
     · 也知道运行时源码里**最新的 mtime**；
     · ⇒ 「**源码比进程新**」= **跑的是旧代码**（stale）。

⚠️ **判据只对「运行时模块」生效**：`tools/` 下的脚本改了不用重启（不参与 import）；
   `polymas_*.py` 改了**必须**重启（会被 import）。
"""
from __future__ import annotations

import os
import time

#: 运行时会被 import 的模块（改了这些**必须**重启网关）
RUNTIME_MODULES = (
    "polymas_openai.py",
    "polymas_agent.py",
    "polymas_catalog.py",
    "polymas_crypto.py",
    "polymas_desc.py",
    "polymas_env.py",
    "polymas_fresh.py",
    "polymas_speed.py",
    "polymas_tokens.py",
)

#: 文件系统时间戳粒度容忍（秒）—— 防止「同一秒内写文件」被判成 stale
TOLERANCE = 1.0


def repo_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def source_files() -> list[str]:
    """⇒ 运行时源码文件（不存在的跳过）。"""
    out = []
    for m in RUNTIME_MODULES:
        p = os.path.join(repo_dir(), m)
        if os.path.exists(p):
            out.append(p)
    return out


def process_start_time(pid: int | None = None) -> float:
    """⇒ 进程启动的墙上时间（epoch 秒）；拿不到 ⇒ 0.0。

    做法：/proc/<pid>/stat 第 22 字段 = 启动后的时钟滴答数，
    换算成墙上时间 = now − uptime + 滴答/Hz。
    """
    pid = os.getpid() if pid is None else int(pid)
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            data = f.read()
    except OSError:
        return 0.0
    try:
        tail = data[data.rindex(")") + 1:].split()
        starttime = float(tail[19])      # 第 22 字段（1-based）；comm 之后从第 3 字段起
    except (ValueError, IndexError):
        return 0.0
    try:
        with open("/proc/uptime", encoding="utf-8") as f:
            uptime = float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0
    hz = os.sysconf("SC_CLK_TCK") or 100
    return time.time() - uptime + starttime / hz


def source_times() -> list[tuple[float, str]]:
    """⇒ [(mtime, 文件名)]，按时间倒序。"""
    rows = []
    for p in source_files():
        try:
            rows.append((os.path.getmtime(p), os.path.basename(p)))
        except OSError:
            continue
    rows.sort(reverse=True)
    return rows


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""


def freshness(pid: int | None = None) -> dict:
    """⇒ 新鲜度报告（可直接塞进 /health）。

    `fresh` = True/False；**拿不到启动时刻**时为 None（= 不知道，不是「新鲜」）。
    """
    started = process_start_time(pid)
    rows = source_times()
    newest = rows[0][0] if rows else 0.0
    stale = [name for mt, name in rows
             if started and mt > started + TOLERANCE]
    return {
        "pid": os.getpid() if pid is None else int(pid),
        "started_at": started,
        "started_at_iso": _iso(started),
        "source_newest": newest,
        "source_newest_iso": _iso(newest),
        "source_newest_files": [n for mt, n in rows
                                 if mt >= newest - TOLERANCE],
        "stale_files": stale,
        "fresh": (not stale) if started else None,
    }
