#!/usr/bin/env python3
"""test_tool_block_placement.py —— 工具块位置与「你没有工具」措辞的离线判据。

⭐ 为什么单独测（2026-12-04）：
   实测：协议段只有 ~500 字，却埋在 20 万字提问的**最末尾**；
   且「你没有任何工具」与清单里 13 个工具**自相矛盾** ⇒ 模型在思考里反复自我辩论。
   ⇒ 两个新开关：`POLYMAS_TOOL_BLOCK_AT=head` / `POLYMAS_TOOL_WORDING=plain`。

⚠️ **期望值全部硬编码**（判据纪律①）：不引用被测模块的任何常量当期望。

⚠️ **两个位置概念必须分清**（2026-12-04 写判据时踩到）：
   · `POLYMAS_TOOL_ORDER` = **块内**协议与清单的相对顺序 ⇒ 决定方向词（「上面的/下面的」）
   · `POLYMAS_TOOL_BLOCK_AT` = **整块**在提问里的位置 ⇒ **不**改变块内方向词

跑法：
    python3 tools/test_tool_block_placement.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, 'tools'))

import isolate_state  # noqa: F401,E402  —— 必须排在网关模块前面
import polymas_agent as A  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读文件内容",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}},
                       "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "shell",
        "description": "跑命令",
        "parameters": {"type": "object",
                       "properties": {"cmd": {"type": "string"}},
                       "required": ["cmd"]}}},
]

MSGS = [
    {"role": "user", "content": "第一轮问题"},
    {"role": "assistant", "content": "第一轮回答"},
    {"role": "user", "content": "本轮任务：读 /a"},
]
QUEST = "本轮任务：读 /a"

ENVS = ("POLYMAS_TOOL_BLOCK_AT", "POLYMAS_TOOL_WORDING",
        "POLYMAS_TOOL_ORDER", "POLYMAS_AGENT_SOFT_PROTOCOL")


def q(**env: str) -> str:
    """按给定 env 拼一次提问（未给的键一律清掉）。"""
    for k in ENVS:
        os.environ.pop(k, None)
    for k, v in env.items():
        os.environ[k] = v
    return A.build_agent_question(MSGS, TOOLS, QUEST)


def main() -> int:
    print("=" * 64)
    print("工具块位置 / 「你没有工具」措辞 判据")
    print("=" * 64)

    # ── ① 默认行为（未设任何开关）＝ 现状 ────────────────────────────
    print("\n[1] 默认（块在末尾 + strict 措辞）")
    d = q()
    check("工具块在 <对话记录> 之后（末尾）",
          d.find("可用工具：") > d.find("</对话记录>"),
          f"清单@{d.find('可用工具：')} 记录结束@{d.find('</对话记录>')}")
    check("默认仍含矛盾断言「你**没有**任何工具」", "你**没有**任何工具" in d)
    check("默认块内顺序＝清单在前（TOOL_ORDER 默认 tail）",
          d.find("可用工具：") < d.find("## 输出格式"))

    # ── ② 整块前置 ──────────────────────────────────────────────────
    print("\n[2] POLYMAS_TOOL_BLOCK_AT=head")
    h = q(POLYMAS_TOOL_BLOCK_AT="head")
    check("工具块在 <对话记录> 之前（开头）",
          h.find("可用工具：") < h.find("<对话记录>"),
          f"清单@{h.find('可用工具：')} 记录开始@{h.find('<对话记录>')}")
    check("提问以工具块开头（清单或协议二者之一）",
          h.startswith("可用工具：") or h.startswith("## 输出格式"))
    check("只挪位置、不增不减（长度与默认完全一致）", len(h) == len(d),
          f"head={len(h)} tail={len(d)}")
    check("历史没丢（第一轮问答仍在）", "第一轮问题" in h and "第一轮回答" in h)
    check("当前任务仍在（且只有一份）", h.count("本轮任务：读 /a") == 1)

    # ── ③ 措辞 plain ────────────────────────────────────────────────
    print("\n[3] POLYMAS_TOOL_WORDING=plain")
    p = q(POLYMAS_TOOL_WORDING="plain")
    check("不含矛盾断言「你**没有**任何工具」", "你**没有**任何工具" not in p)
    check("含「由**调用方**执行」", "由**调用方**执行" in p)
    check("压制语义保留：「不要自己去执行它们」", "不要自己去执行它们" in p)
    check("plain 只换措辞、不改位置（工具块仍在末尾）",
          p.find("可用工具：") > p.find("</对话记录>"))

    # ── ④ 方向词：只跟块内顺序（TOOL_ORDER）走 ──────────────────────
    print("\n[4] 方向词（跟块内顺序走，不跟整块位置走）")
    in_head = q(POLYMAS_TOOL_ORDER="head", POLYMAS_TOOL_WORDING="plain")
    in_tail = q(POLYMAS_TOOL_WORDING="plain")
    check("块内 head：说「下面清单里的工具」", "下面清单里的工具" in in_head)
    check("块内 head：说「上面格式的 JSON」", "上面格式的 JSON" in in_head)
    check("块内 tail：说「上面的工具」", "上面的工具" in in_tail)
    check("块内 tail：说「下面格式的 JSON」", "下面格式的 JSON" in in_tail)
    check("块内 head 不误用 tail 方向词", "上面的工具由" not in in_head)
    check("块内 tail 不误用 head 方向词", "下面清单里的工具" not in in_tail)
    blk_head = q(POLYMAS_TOOL_BLOCK_AT="head", POLYMAS_TOOL_WORDING="plain")
    check("整块前置**不**改变方向词（块内仍是 tail）",
          "上面的工具" in blk_head and "下面格式的 JSON" in blk_head)

    # ── ⑤ 组合与负例 ────────────────────────────────────────────────
    print("\n[5] 组合与负例")
    hs = q(POLYMAS_TOOL_BLOCK_AT="head", POLYMAS_AGENT_SOFT_PROTOCOL="1")
    check("整块前置 + soft 不崩且工具块在开头",
          hs.find("可用工具：") < hs.find("<对话记录>") and len(hs) > 0)
    hp = q(POLYMAS_TOOL_BLOCK_AT="head", POLYMAS_TOOL_WORDING="plain",
           POLYMAS_AGENT_SOFT_PROTOCOL="1")
    check("plain 优先于 soft（仍无矛盾断言）", "你**没有**任何工具" not in hp)
    check("空工具清单 ⇒ 空串", A.tool_instructions([]) == "")
    nq = A.build_agent_question(MSGS, [], QUEST)
    check("空工具 ⇒ 提问里没有工具块", "可用工具：" not in nq)
    check("取值大小写不敏感（HEAD 生效）",
          q(POLYMAS_TOOL_BLOCK_AT="HEAD").find("可用工具：")
          < q(POLYMAS_TOOL_BLOCK_AT="HEAD").find("<对话记录>"))
    check("乱值不生效（zzz 仍是末尾）",
          q(POLYMAS_TOOL_BLOCK_AT="zzz").find("可用工具：")
          > q(POLYMAS_TOOL_BLOCK_AT="zzz").find("</对话记录>"))
    check("措辞乱值不生效（zzz 仍含矛盾断言）",
          "你**没有**任何工具" in q(POLYMAS_TOOL_WORDING="zzz"))

    print()
    print("=" * 64)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：")
        for n in FAILED:
            print("   -", n)
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
