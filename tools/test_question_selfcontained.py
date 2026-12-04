#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⇒ 判据：**并发串台的防线** = 网关发给上游的 question 必须「自包含」。

为什么要有（2026-12-04 用户担心「别的项目进来问会不会串台」）：
    上游 chatim 会话按 (账号,课程) 共享 ⇒ 两个不同任务并发进来时，
    上游那份会话记忆里可能混着别人的内容。
    ⇒ **唯一的防线**：我们发给上游的 question 自包含（对话记录 + 当前任务 + 工具声明），
      上游**必须**依赖它才能回答 ⇒ 上游会话记忆里有没有别人的东西【不影响】它答对不对。

⭐ 本判据打在**拼装函数的真实输出**上（不是「参数传对了」）。
⭐ 全离线：不触网、不打上游、不碰生产文件。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import polymas_agent as A  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print("  " + ("✅" if cond else "❌") + " " + name + ("  " + detail if detail else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [{"type": "function", "function": {
    "name": "shell", "description": "跑命令",
    "parameters": {"type": "object",
                  "properties": {"command": {"type": "string"},
                                "workdir": {"type": "string"}}}}}]


def main() -> int:
    print("=" * 68)
    print("并发串台防线：question 自包含性自检 —— 全离线")
    print("=" * 68)

    msgs = [
        {"role": "system", "content": "SYSTEM_ONLY_FOR_CLIENT"},
        {"role": "user", "content": "第一个任务：查目录"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"function": {"name": "shell",
                                 "arguments": {"command": "ls"}}}]},
        {"role": "tool", "content": "TOOLOUT_MARKER"},
        {"role": "user", "content": "本轮任务：把包上传"},
    ]
    q = A.build_agent_question(msgs, TOOLS, "本轮任务：把包上传")

    check("① 含 <对话记录> 段（历史在 body 里）",
          "<对话记录>" in q and "</对话记录>" in q, "")
    check("② 含本轮任务原文", "当前任务：本轮任务：把包上传" in q, "")
    check("③ 含工具声明（上游要靠它选工具）",
          "可用工具" in q and "shell" in q and "参数=" in q, "")
    check("④ 含上一步工具结果（agent 循环要靠它接续）",
          "TOOLOUT_MARKER" in q, "")
    check("⑤ 含助手的工具调用摘要", "shell" in q and ("ls" in q), "")
    check("⑥ 不透传 system（避免点燃课程 persona）",
          "SYSTEM_ONLY_FOR_CLIENT" not in q, "")
    check("⑦ 本轮任务不重复进对话记录",
          q.count("当前任务：本轮任务：把包上传") == 1, "")

    # ⭐ 核心断言：换掉「历史」后，question 仍必须带任务与工具声明
    #    ⇒ 证明它不依赖上游会话记忆 ⇒ 并发串台无从发生
    msgs2 = [{"role": "user", "content": "本轮任务：把包上传"}]
    q2 = A.build_agent_question(msgs2, TOOLS, "本轮任务：把包上传")
    check("⑧ 无历史时仍带任务与工具声明（自包含）",
          "当前任务：本轮任务：把包上传" in q2 and "可用工具" in q2, "")
    check("⑧ 无历史时无对话记录段（不依赖上游记忆）",
          "<对话记录>" not in q2, "")
    # ⭐ 本会话的更早 user 消息【本来就该】进对话记录（那是本会话历史，不是别人的）
    msgs3 = [
        {"role": "user", "content": "本会话早先的提问"},
        {"role": "user", "content": "本轮任务：把包上传"},
    ]
    q3 = A.build_agent_question(msgs3, TOOLS, "本轮任务：把包上传")
    check("⑨ 本会话历史进对话记录（该留的留住了）",
          "本会话早先的提问" in q3 and "<对话记录>" in q3, "")
    check("⑨ 本轮任务不进对话记录（不重复）",
          q3.count("本轮任务：把包上传") == 1, "")

    # ⑪ 无工具时不应凭空造工具声明
    q4 = A.build_agent_question([{"role": "user", "content": "只问答"}], [], "只问答")
    check("⑪ 无工具时不造工具声明", "参数=" not in q4, "")

    print("—— %s ——" % ("全绿" if not FAILED else
                        "%d 项失败: %s" % (len(FAILED), ", ".join(FAILED))))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
