#!/usr/bin/env python3
"""test_tokens.py —— **token 估算口径**的离线自检。

⭐⭐⭐ **口径必须和 opencode 一致**（实测自 v2.4.3 二进制：
   `var Nj=4,Ii=(e)=>Math.max(0,Math.round(e.length/Nj))`）
   ⇒ 网关回报的 usage 与客户端的估算**同尺度** ⇒ 上下文阈值才准。

⚠️ **这不是上游的真实 token 数**（上游不返回）⇒ 只是预算用的估算。
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_tokens as TOKENS  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    check_("空串 ⇒ 0 token", TOKENS.estimate_tokens("") == 0, "")
    check_("4 字符 ⇒ 1 token（opencode 口径）",
           TOKENS.estimate_tokens("abcd") == 1,
           str(TOKENS.estimate_tokens("abcd")))
    check_("7 字符 ⇒ 2 token（round(7/4)=2）",
           TOKENS.estimate_tokens("abcdefg") == 2,
           str(TOKENS.estimate_tokens("abcdefg")))
    check_("中文 100 字 ⇒ 25 token",
           TOKENS.estimate_tokens("中" * 100) == 25,
           str(TOKENS.estimate_tokens("中" * 100)))
    check_("逐字照抄 opencode 公式",
           all(TOKENS.estimate_tokens("x" * n) == round(n / 4)
               for n in range(0, 40)), "公式不一致")
    u = TOKENS.usage_for("a" * 40, "b" * 20)
    check_("usage: prompt=10", u["prompt_tokens"] == 10, str(u))
    check_("usage: completion=5", u["completion_tokens"] == 5, str(u))
    check_("usage: total = 两者之和",
           u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"],
           str(u))
    check_("多段求和",
           TOKENS.estimate_tokens_of(["abcd", "abcd"]) == 2, "")

    print(f"\n{len(FAILED)} 失败" if FAILED else "\n全部通过")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
