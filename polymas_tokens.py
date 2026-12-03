#!/usr/bin/env python3
"""polymas_tokens.py —— **token 估算**（上游不返回 token 数 ⇒ 只能估）。

⭐⭐⭐ **为什么口径必须和 opencode 一致**（2026-12-02 实测驱动）：

   opencode v2.4.3 的 token 估算是 **round(len(text) / 4)**
   （二进制里实测到：var Nj=4,Ii=(e)=>Math.max(0,Math.round(e.length/Nj))）
   ⇒ **中文会被低估 3~4 倍**（真 tokenizer 大约 1.5 字/token）
   ⇒ 客户端眼里的「上下文窗口」单位其实是 **字符 ÷ 4**
   ⇒ 网关回报的 usage 若用别的口径，就会出现
      「reported 实测 + estimated 估算」**两套单位混用** ⇒ 阈值算错。

   ⇒ 所以本模块**照抄 opencode 的口径**（字符 ÷ 4）：
     · 网关回报的 usage.prompt_tokens 与 opencode 自己的估算**同尺度**
     · 客户端（无论用 reported 还是 estimated）算出来的上下文占用**一致**

⚠️ **这不是上游的真实 token 数**（上游压根不返回）⇒ 只是给客户端做预算用的**估算**。
   好处：opencode 的 auto-compact 阈值从此**有依据**（以前 usage 全 0 ⇒ 阈值形同虚设）。
"""
from __future__ import annotations

#: opencode 的字符→token 换算（实测自 v2.4.3 二进制：var Nj=4）
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """⇒ 估算 token 数（口径 = opencode 的 len/4）。"""
    if not text:
        return 0
    return max(0, round(len(text) / CHARS_PER_TOKEN))


def estimate_tokens_of(parts: list[str]) -> int:
    """⇒ 多段文本的 token 估算之和。"""
    return sum(estimate_tokens(p) for p in parts)


def usage_for(prompt: str, completion: str) -> dict:
    """⇒ OpenAI 兼容的 usage 结构。"""
    p = estimate_tokens(prompt or "")
    c = estimate_tokens(completion or "")
    return {"prompt_tokens": p, "completion_tokens": c,
            "total_tokens": p + c}
