#!/usr/bin/env python3
"""tools/live_guard.py —— **真打上游/生产前的闸门**。

⭐⭐⭐ **为什么要有这个**（2026-12-02 用户明确要求）：

   「不要做真实任务啊！我们生产在跑，生产就是真实人物。」

   ⇒ 每一个打上游的请求都会在**课代表账号里留下一条会话**，
     而**课代表侧没有可达的删除 API**（实测 `delHistory` 回「操作成功」但条数不变）
     ⇒ 这些是**永久的**。2026-12-02 晚一轮验证就多留了 **67 条**。

⭐ **规矩**：
   · **日常自检一律离线/打桩**（自检套件本身已经全是离线的 ✓）；
   · **要真打上游 ⇒ 必须显式 `POLYMAS_LIVE=1`**（且**先问用户**）；
   · 生产网关（8402）正在被真人用 ⇒ 别拿它当试验台。

用法（在被闸的工具里）：
    from live_guard import require_live
    require_live(args.url, "上游上下文承压压测")

⚠️ 放行方式：
    POLYMAS_LIVE=1 python3 tools/xxx.py ...
"""
from __future__ import annotations

import os
import sys

#: 放行开关（默认**不放行**）
ENV = "POLYMAS_LIVE"


def live_allowed() -> bool:
    return (os.environ.get(ENV) or "").strip() not in ("", "0")


def require_live(url: str = "", note: str = "") -> None:
    """⇒ 要真打上游/生产 ⇒ 必须显式放行；否则**直接退出**（不执行）。

    ⭐ **退出码 3**（与「失败」区分开）：一看就知道是「被人拦下来了」，
    而不是「跑挂了」。
    """
    if live_allowed():
        return
    sys.stderr.write(
        "🚫 **这一步会真打上游平台上游**（每个请求都会在账号里留一条**删不掉**的会话）\n"
        "   %s%s\n"
        "   ⇒ 生产网关(8402)正在被真人用，**别拿它当试验台**。\n"
        "   ⇒ 确认要跑，就显式放行：\n"
        "       %s=1 %s\n"
        "   ⇒ 或者改用**离线/打桩**的判据（自检套件已经是离线的）。\n"
        % (("目标：%s" % url) if url else "",
           ("（%s）" % note) if note else "",
           ENV, sys.argv[0]))
    raise SystemExit(3)
