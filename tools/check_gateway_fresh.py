#!/usr/bin/env python3
"""check_gateway_fresh.py —— **一条命令判定「网关跑的是不是最新代码」**。

⭐⭐⭐ **为什么需要它**（2026-12-02 用户提问驱动）：

   「每次更新完后，网关是不是都是最新的？」—— 原来**靠人记得重启**。
   ⇒ 本工具把「是不是最新」变成**可查证的事实**：
     · 找出跑着的 pid（按端口 ss，或问 systemd 要 MainPID）；
     · 比对**进程启动时刻**与**运行时源码最新 mtime**；
     · 源码更新 ⇒ **STALE**（跑的是旧代码）。

用法：
    python3 tools/check_gateway_fresh.py                  # 只报告
    python3 tools/check_gateway_fresh.py --json           # 机器可读
    python3 tools/check_gateway_fresh.py --restart        # stale 就重启（并复检）
    python3 tools/check_gateway_fresh.py --restart --min-stale 300

退出码：**0 = FRESH** / 1 = STALE / 2 = 判定不了（服务没跑等）

⚠️ **只对运行时模块生效**：tools/ 下的脚本改了**不用**重启（不参与 import）；
   polymas_*.py 改了**必须**重启。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_fresh as FRESH  # noqa: E402

UNIT = "polymas-openai.service"


def pid_on_port(port: int) -> int:
    """⇒ 监听该端口的进程 pid（找不到 ⇒ 0）。"""
    try:
        out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True,
                             timeout=10).stdout
    except Exception:
        out = ""
    for line in out.splitlines():
        if (":%d " % port) not in line:
            continue
        for piece in line.split("pid="):
            digits = ""
            for ch in piece:
                if ch.isdigit():
                    digits += ch
                else:
                    break
            if digits:
                return int(digits)
    return 0


def unit_pid() -> int:
    try:
        out = subprocess.run(["systemctl", "--user", "show", "-p", "MainPID",
                              UNIT], capture_output=True, text=True,
                             timeout=10).stdout
    except Exception:
        return 0
    for line in out.splitlines():
        if line.startswith("MainPID="):
            try:
                return int(line.split("=", 1)[1].strip() or 0)
            except ValueError:
                return 0
    return 0


def last_request_age(log_path: str) -> float:
    """⇒ 最近一条请求**结束**于多少秒前（读不到 ⇒ 9999 ⇒ 视为不忙）。

    ⭐⭐⭐ **为什么要有它**（2026-12-02 夜，真实流量驱动）：
       自愈定时器原来只看「源码比进程新多久」⇒ **不看网关忙不忙**
       ⇒ 用户正在跑 19 万字的长请求时，它照样重启 ⇒ **打断真人**
       ⇒ 所以：**忙 ⇒ 不重启**（等下一个安静窗口再自愈）。
    """
    try:
        last = ""
        with open(log_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    last = line
        if not last:
            return 9999.0
        rec = json.loads(last)
        ts = float(rec.get("ts") or 0)
        if ts <= 0:
            return 9999.0
        return max(0.0, time.time() - ts)
    except Exception:
        return 9999.0


def upstream_inflight(port: int) -> int:
    """⇒ 网关当前**到上游的在飞连接数**（ESTAB 且对端不是回环）。

    ⭐⭐⭐ **为什么必须有这条**（2026-12-03 实测踩出来的）：
       日志只记**请求结束**，而用户跑 20 万字 agent 请求时一条要 4~6 分钟
       ⇒ 「最近一条结束于 N 秒前」看着像空闲，**其实请求正在飞**
       ⇒ 自愈定时器会在半路重启 ⇒ **打断真人**。
    ⇒ 改看**连接**：urllib 不复用连接 ⇒ 到上游的 ESTAB ⇒ 就是有请求在飞。
    ⚠️ 只算**非回环**对端：客户端（opencode）跟 8402 的保活连接不算忙。
    ⚠️ 读不到 ⇒ 返回 0（别因为探测失败就把「忙」判成「闲」）。
    """
    import re
    import subprocess

    pid = pid_on_port(port)
    if not pid:
        return 0
    try:
        out = subprocess.run(["ss", "-tnp", "state", "established"],
                             capture_output=True, text=True, timeout=10)
        lines = (out.stdout or "").splitlines()
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for line in lines:
        if f"pid={pid}" not in line:
            continue
        cols = line.split()
        if len(cols) < 4:
            continue
        peer = cols[3]
        host = peer.rsplit(":", 1)[0]
        if host in ("127.0.0.1", "::1", "[::1]", "0.0.0.0", "*"):
            continue          # ← 本机保活连接，不算在飞
        n += 1
    return n


def restart() -> tuple[bool, str]:
    try:
        r = subprocess.run(["systemctl", "--user", "restart", UNIT],
                           capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stderr or r.stdout or "").strip()
    except Exception as e:  # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)


def report(info: dict) -> None:
    fresh = info.get("fresh")
    tag = "FRESH" if fresh else ("STALE" if fresh is False else "UNKNOWN")
    stale = info.get("stale_files") or []
    newest_files = ", ".join(info.get("source_newest_files") or [])
    print("网关新鲜度：**%s**" % tag)
    print("  pid            %s" % info.get("pid"))
    print("  进程启动       %s" % info.get("started_at_iso"))
    print("  源码最新       %s  (%s)" % (info.get("source_newest_iso"),
                                          newest_files))
    if stale:
        print("  跑的是旧代码？ 是 ⇒ %s" % ", ".join(stale))
    else:
        print("  跑的是旧代码？ 否")


def main() -> int:
    ap = argparse.ArgumentParser(description="判定网关跑的是不是最新代码")
    ap.add_argument("--port", type=int, default=8402)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--restart", action="store_true", help="STALE 就重启")
    ap.add_argument("--min-stale", type=float, default=0.0,
                    help="源码至少比进程新这么多秒才动手（避免打断正在跑的请求）")
    ap.add_argument("--idle-seconds", type=float, default=45.0,
                    help="最近这么多秒内还有请求刚结束 ⇒ 判定为忙 ⇒ 不重启")
    args = ap.parse_args()

    pid = pid_on_port(args.port) or unit_pid()
    if not pid:
        info = {"pid": 0, "fresh": None, "error": "服务没在跑"}
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        else:
            print("网关新鲜度：**UNKNOWN**（服务没在跑）")
        return 2

    info = FRESH.freshness(pid)
    acted = ""
    if args.restart and info.get("fresh") is False:
        age = time.time() - float(info.get("source_newest") or 0)
        if age >= args.min_stale:
            # ⭐⭐⭐ **忙 ⇒ 不重启**（生产有人用时不能打断真人）
            log_path = (os.environ.get("POLYMAS_LOG_FILE")
                        or os.path.expanduser(
                            "~/.local/share/polymas-openai/requests.jsonl"))
            idle_age = last_request_age(log_path)
            inflight = upstream_inflight(args.port)
            if idle_age < args.idle_seconds:
                acted = ("最近 %.0fs 内还有请求刚结束 ⇒ **忙** ⇒ 先不重启"
                         "（等下一个安静窗口）" % idle_age)
            elif inflight:
                acted = ("检测到 %d 条到上游的**在飞连接** ⇒ **忙** ⇒ 先不重启"
                         "（日志只看得到已结束的请求 ⇒ 会误判）" % inflight)
            else:
                ok, msg = restart()
                acted = ("重启 %s%s" % ("成功" if ok else "失败",
                                         ("：" + msg) if msg else ""))
                time.sleep(1.5)
                new_pid = pid_on_port(args.port) or unit_pid()
                info = FRESH.freshness(new_pid)
                info["restarted"] = ok
        else:
            acted = ("源码才新 %.0fs < min-stale %.0fs ⇒ **先不重启**"
                     "（避免打断正在跑的请求）" % (age, args.min_stale))
    info["acted"] = acted
    if args.json:
        print(json.dumps(info, ensure_ascii=False))
    else:
        report(info)
        if acted:
            print("  动作           %s" % acted)
    if info.get("fresh") is False:
        return 1
    return 0 if info.get("fresh") else 2


if __name__ == "__main__":
    raise SystemExit(main())
