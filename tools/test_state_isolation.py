#!/usr/bin/env python3
"""tools/test_state_isolation.py —— **装置不许污染生产状态**的守卫。

⭐⭐⭐ **为什么要有这个**（2026-12-02 实测踩到）：

   自检里的**桩网关**（打桩上游、不触网）走的是**和 production 同一个 Handler**
   ⇒ 它把「**假延迟**（1~3ms）+ **故意的错误用例**」也记进了**生产的 speed.json**
   ⇒ 最快的 deepseek-v4.1-flash 成功率被算成 **48%** ⇒ 被成功率门槛降级
   ⇒ `auto` 一直挑**最慢的 glm-5.3**（实测 EMA **234 秒**！）
   ⇒ 用户体验就是「等好久才出结果」，而且**根因完全不可见**。

   ⇒ 修法：装置用独立的统计/日志文件（`tools/isolate_state.py`）。

⭐ **本守卫是端到端的**：**真跑一遍桩测试**，然后检查**生产的两个文件**
   （speed.json / requests.jsonl）**一个字节都没变**。
   ⇒ 没有隔离 ⇒ 立刻红（**负向对照自带**：改回去就会抓到）。
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROD_SPEED = os.path.expanduser("~/.local/share/polymas-openai/speed.json")
PROD_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


def digest(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return "(不存在)"


def main() -> int:
    print("=" * 66)
    print("polymas-openai 状态隔离 守卫（装置不许污染生产统计/日志）")
    print("=" * 66)
    print("\n[1] 跑一遍桩测试（test_agent_http.py）")
    before_speed = digest(PROD_SPEED)
    before_log = digest(PROD_LOG)
    try:
        r = subprocess.run([sys.executable, os.path.join("tools", "test_agent_http.py")],
                           cwd=REPO, capture_output=True, text=True, timeout=300)
        print(f"   桩测试退出码 {r.returncode}")
        if r.returncode != 0:
            print("   （桩测试自己没过，先看它的输出）")
            print("\n".join(r.stdout.splitlines()[-12:]))
    except Exception as e:  # noqa: BLE001
        print(f"   桩测试跑不起来：{type(e).__name__}: {e}")
    after_speed = digest(PROD_SPEED)
    after_log = digest(PROD_LOG)

    print("\n[2] 生产文件必须**一个字节都没变**")
    check(after_speed == before_speed,
          "生产的 speed.json 没被桩测试改写",
          f"{before_speed} → {after_speed}")
    check(after_log == before_log,
          "生产的 requests.jsonl 没被桩测试改写",
          f"{before_log} → {after_log}")

    print("\n[3] 装置自己必须用**独立路径**")
    import isolate_state  # noqa: F401,E402  （必须先于 polymas_openai）
    sp = os.environ.get("POLYMAS_SPEED_FILE", "")
    lg = os.environ.get("POLYMAS_LOG_FILE", "")
    check(sp != PROD_SPEED and sp.startswith("/tmp"),
          "装置的速度文件在临时目录", sp)
    check(lg != PROD_LOG and lg.startswith("/tmp"),
          "装置的日志文件在临时目录", lg)

    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
