#!/usr/bin/env python3
"""check_gateway_fresh.py —— **一条命令判定「网关跑的是不是最新代码」** + 空闲才自愈。

⭐⭐⭐ **为什么需要它**（2026-12-02 用户提问驱动）：
   「每次更新完后，网关是不是都是最新的？」—— 原来**靠人记得重启**。
   ⇒ 本工具把「是不是最新」变成**可查证的事实**。

⭐ 2026-12-06 重写：Python 网关（polymas_*.py）已删 ⇒ 不再 `import polymas_fresh`，
   改成**问网关自己的 `/health`**（TS 侧 `src/fresh.ts` 算好的
   `code_fresh` / `started_at` / `source_newest` / `stale_files`）。
   ⇒ 判据与生产跑的是**同一份实现**，不再有第二套「新鲜度」算法。

用法：
    python3 tools/check_gateway_fresh.py                  # 只报告
    python3 tools/check_gateway_fresh.py --json           # 机器可读
    python3 tools/check_gateway_fresh.py --restart        # stale 且空闲才重启
    python3 tools/check_gateway_fresh.py --restart --min-stale 300 --idle-seconds 45

退出码：**0 = FRESH** / 1 = STALE / 2 = 判定不了（服务没跑 / /health 不响应）

⚠️ **只对运行时模块生效**：`src/**/*.ts` 改了**必须**重启；`tools/` 下的脚本改了不用。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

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


def health(port: int) -> dict:
    """⇒ 网关 /health 的 JSON；拿不到 ⇒ {"__error__": ...}（**不许当绿**）。"""
    url = "http://127.0.0.1:%d/health" % port
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return {"__error__": "%s: %s" % (type(e).__name__, e)}


def parse_local(s) -> float:
    """⇒ /health 的 "%Y-%m-%d %H:%M:%S"（**本地时区**）⇒ epoch；解析不了 ⇒ 0。"""
    try:
        return time.mktime(time.strptime(str(s), "%Y-%m-%d %H:%M:%S"))
    except Exception:  # noqa: BLE001
        return 0.0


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
    ⇒ 改看**连接**：到上游的 ESTAB ⇒ 就是有请求在飞。
    ⚠️ 只算**非回环**对端：客户端（opencode）跟 8402 的保活连接不算忙。
    ⚠️ 读不到 ⇒ 返回 0（别因为探测失败就把「忙」判成「闲」）。
    """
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
        if ("pid=%d" % pid) not in line:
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


def restart() -> tuple:
    try:
        r = subprocess.run(["systemctl", "--user", "restart", UNIT],
                           capture_output=True, text=True, timeout=60)
        return r.returncode == 0, (r.stderr or r.stdout or "").strip()
    except Exception as e:  # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)


def build_info(port: int, pid: int) -> dict:
    h = health(port)
    if "__error__" in h:
        return {"pid": pid, "fresh": None, "error": "/health 拿不到：" + h["__error__"]}
    return {
        "pid": pid,
        "fresh": h.get("code_fresh"),
        "started_at_iso": h.get("started_at"),
        "source_newest_iso": h.get("source_newest"),
        "source_newest": parse_local(h.get("source_newest")),
        "stale_files": h.get("stale_files") or [],
    }


def report(info: dict) -> None:
    fresh = info.get("fresh")
    tag = "FRESH" if fresh else ("STALE" if fresh is False else "UNKNOWN")
    stale = info.get("stale_files") or []
    print("网关新鲜度：**%s**" % tag)
    print("  pid            %s" % info.get("pid"))
    print("  进程启动       %s" % info.get("started_at_iso"))
    print("  源码最新       %s" % info.get("source_newest_iso"))
    if stale:
        print("  跑的是旧代码？ 是 ⇒ %s" % ", ".join(str(x) for x in stale))
    else:
        print("  跑的是旧代码？ 否")


def main() -> int:
    ap = argparse.ArgumentParser(description="判定网关跑的是不是最新代码")
    ap.add_argument("--port", type=int, default=8402)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--restart", action="store_true", help="STALE 且空闲才重启")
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

    info = build_info(args.port, pid)
    if info.get("error"):
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        else:
            print("网关新鲜度：**UNKNOWN**（%s）" % info["error"])
        return 2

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
                info = build_info(args.port, new_pid)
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
