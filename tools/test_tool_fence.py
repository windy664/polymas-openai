#!/usr/bin/env python3
"""test_tool_fence.py —— 双轨协议（代码块围栏）的离线判据。

⭐ 为什么（2026-12-04）：上游拿不到原生 tool_calls ⇒ 只能靠提示词。
   JSON 协议是模型**没训练过**的形状 ⇒ 它在思考里反复自我辩论。
   ⇒ 试验：加一条它天然会写的围栏格式，网关两种都解析，用生产流量看它偏好哪种。

⚠️ **期望值全部硬编码**（判据纪律①）：不引用被测模块的任何常量当期望。

跑法：
    python3 tools/test_tool_fence.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, 'tools'))

import isolate_state  # noqa: F401,E402
import polymas_agent as A  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [
    {"type": "function", "function": {
        "name": "shell",
        "description": "跑命令",
        "parameters": {"type": "object",
                       "properties": {"command": {"type": "string"}},
                       "required": ["command"]}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读文件",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}},
                       "required": ["path"]}}},
]
ALLOWED = A.declared_tool_names(TOOLS)

ENVS = ("POLYMAS_TOOL_FENCE", "POLYMAS_TOOL_WORDING", "POLYMAS_TOOL_BLOCK_AT",
        "POLYMAS_TOOL_ORDER", "POLYMAS_AGENT_SOFT_PROTOCOL")

F3 = chr(96) * 3


def fence(name: str, body: str) -> str:
    return F3 + "tool:" + name + chr(10) + body + chr(10) + F3


def parse(text: str, **env: str):
    for k in ENVS:
        os.environ.pop(k, None)
    for k, v in env.items():
        os.environ[k] = v
    d: dict = {}
    return A.parse_agent_reply(text, ALLOWED, d), d


def hint(**env: str) -> str:
    for k in ENVS:
        os.environ.pop(k, None)
    for k, v in env.items():
        os.environ[k] = v
    return A.tool_instructions(TOOLS)


def main() -> int:
    print("=" * 64)
    print("双轨协议（代码块围栏）判据")
    print("=" * 64)

    T1 = fence("shell", '{"command": "ls"}')

    # ── ① 开关关（默认）⇒ 行为逐字不变 ────────────────────────────────
    print("\n[1] 开关关（默认）")
    r, d = parse(T1)
    check("围栏**不**被当成调用（默认行为不变）", r[0] == "text", f"kind={r[0]}")
    check("诊断里没有 fence 标记", "fence" not in d and "fence_rejected" not in d)
    h_off = hint()
    check("提示词里没有围栏说明", "tool:" not in h_off and "围栏" not in h_off)

    # ── ② 开关开 ⇒ 围栏被解析 ────────────────────────────────────────
    print("\n[2] POLYMAS_TOOL_FENCE=1")
    r, d = parse(T1, POLYMAS_TOOL_FENCE="1")
    check("解析成 calls", r[0] == "calls", f"kind={r[0]}")
    check("工具名正确", r[1] and r[1][0][0] == "shell", f"{r[1]}")
    check("参数 JSON 正确", r[1] and r[1][0][1] == '{"command": "ls"}', f"{r[1]}")
    check("诊断记了 fence", d.get("fence") is True and d.get("fence_count") == 1)
    h_on = hint(POLYMAS_TOOL_FENCE="1")
    check("提示词含围栏说明", "围栏" in h_on and "tool:" in h_on)
    check("提示词只增不减", len(h_on) > len(h_off), f"{len(h_off)} -> {len(h_on)}")
    check("示例工具名在清单里", "tool:shell" in h_on or "tool:read_file" in h_on)
    check("说明里点明普通 bash 块不算调用", "不算" in h_on and "bash" in h_on)

    # ── ③ 多个围栏 ──────────────────────────────────────────────────
    print("\n[3] 多个围栏")
    T2 = "先读再跑：" + chr(10) + fence("read_file", '{"path": "/a"}') + chr(10) + fence("shell", '{"command": "ls"}')
    r, d = parse(T2, POLYMAS_TOOL_FENCE="1")
    check("两个调用都拿到", r[0] == "calls" and len(r[1]) == 2, f"{r[1]}")
    check("顺序保持", [c[0] for c in r[1]] == ["read_file", "shell"])
    check("fence_count=2", d.get("fence_count") == 2)

    # ── ④ 负例 ──────────────────────────────────────────────────────
    print("\n[4] 负例（都不能派发）")
    bash_block = F3 + "bash" + chr(10) + "ls -la" + chr(10) + F3
    r, d = parse(bash_block, POLYMAS_TOOL_FENCE="1")
    check("普通 ```bash 块**不算**调用", r[0] == "text", f"kind={r[0]}")

    r, d = parse(fence("evil", "{}"), POLYMAS_TOOL_FENCE="1")
    check("白名单外的工具名不派发", r[0] == "text", f"kind={r[0]}")
    check("并记 fence_rejected", d.get("fence_rejected") is True)

    r, d = parse(fence("shell", "这不是 JSON"), POLYMAS_TOOL_FENCE="1")
    check("参数解不出 JSON ⇒ 不派发", r[0] == "text", f"kind={r[0]}")

    r, d = parse(fence("shell", "[1, 2]"), POLYMAS_TOOL_FENCE="1")
    check("参数是数组（不是对象）⇒ 不派发", r[0] == "text", f"kind={r[0]}")

    # ── ⑤ 边界 ──────────────────────────────────────────────────────
    print("\n[5] 边界与共存")
    r, d = parse(fence("shell", ""), POLYMAS_TOOL_FENCE="1")
    check("空参数体 ⇒ 空 dict 调用", r[0] == "calls" and r[1][0][1] == "{}", f"{r[1]}")

    old_json = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "ls"}}'
    r, d = parse(old_json, POLYMAS_TOOL_FENCE="1")
    check("老 JSON 协议仍能解析（双轨共存）", r[0] == "calls" and r[1][0][0] == "shell", f"{r[1]}")
    check("老协议不记 fence", "fence" not in d)

    r, d = parse("今天天气不错，我们聊聊。", POLYMAS_TOOL_FENCE="1")
    check("普通散文仍是 text", r[0] == "text")

    r, d = parse(T1, POLYMAS_TOOL_FENCE="0")
    check("显式 0 = 关", r[0] == "text")
    r, d = parse(T1, POLYMAS_TOOL_FENCE="zzz")
    check("乱值当关", r[0] == "text")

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
