#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⇒ 判据：方向 A（软化协议措辞 + 宽松 JSON 兜底）。

⚠️ 这个判据要钉死两件事（防「悄悄改了生产行为」）：
  ① 软化开关 **POLYMAS_AGENT_SOFT_PROTOCOL 默认关**
     ⇒ 生产提示词必须与改动前**逐字一致**（含「⛔ 什么时候必须调工具」）。
  ② 宽松兜底 **只在严格路径全败时才跑**
     ⇒ 严格成功时不得走宽松（否则「尾逗号版」可能抢走真调用）。

⭐ 全离线：不触网、不打上游、不碰生产文件。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import polymas_agent as A
from fixtures.tool_manifests import opencode_tools

TOOLS = opencode_tools()
ALLOWED = ["shell", "read", "write", "grep", "glob", "edit"]
FENCE = chr(96) * 3

FAILS = []
COUNT = [0]


def check(name, ok, extra=""):
    COUNT[0] += 1
    print(("PASS  " if ok else "FAIL  ") + name
          + (("  | " + str(extra)[:160]) if (extra and not ok) else ""))
    if not ok:
        FAILS.append(name)


def main():
    # ── ① 软化开关：默认关 ⇒ 生产提示词含旧禁止句 ──
    os.environ.pop("POLYMAS_AGENT_SOFT_PROTOCOL", None)
    ins_off = A.tool_instructions(TOOLS)
    check("① 默认关：含「什么时候必须调工具」", "什么时候必须调工具" in ins_off)
    check("① 默认关：含「不许直接输出 action=final」",
          "不许**直接输出 action=final" in ins_off
          or "不许直接输出 action=final" in ins_off)
    check("① 默认关：含「也不要因为…放弃」", "也不要因为" in ins_off)
    check("① 默认关：不含软化版标记", "按需选一个" not in ins_off)

    # ── ② 开关开 ⇒ 软化版 ──
    os.environ["POLYMAS_AGENT_SOFT_PROTOCOL"] = "1"
    try:
        ins_on = A.tool_instructions(TOOLS)
    finally:
        os.environ.pop("POLYMAS_AGENT_SOFT_PROTOCOL", None)
    check("② 开关开：含软化版标记", "按需选一个" in ins_on)
    check("② 开关开：不含旧禁止句",
          "不许**直接输出 action=final" not in ins_on
          and "不许直接输出 action=final" not in ins_on)
    check("② 开关开：不含『也不要因为』", "也不要因为" not in ins_on)
    # ⭐ 软化**不能**把触发条件删掉（否则 2026-12-01 那个缺口就回来了）
    check("② 软化版仍保留触发条件（路径/文件名）",
          "路径" in ins_on and "文件名" in ins_on)
    check("② 软化版仍写明两种都合法",
          "两种都合法" in ins_on and "直接给答案" in ins_on)
    check("② 软化版仍写明工具由调用方执行", "调用方" in ins_on)
    check("② 软化版不比严格版长太多",
          len(ins_on) < len(ins_off) + 200,
          "off=%d on=%d" % (len(ins_off), len(ins_on)))

    # ── ③ 宽松兜底 ──
    #   expect_loose=True ⇒ **只有宽松**才救得回 ⇒ 必须是 loose=True
    #   expect_loose=False ⇒ 严格路径本来就能救回（围栏/散文）⇒ 不该标 loose
    good = ('{"action": "tool_call", "tool": "shell", '
            '"arguments": {"command": "ls -la /home/user"}}')
    cases = [
        ("尾逗号", good.replace('"ls -la /home/user"}}', '"ls -la /home/user",}}'), True),
        ("单引号", good.replace('"', "'"), True),
        ("弯引号", good.replace('"', "\u201c"), True),
        ("全角冒号", good.replace('": ', '"' + "\uff1a "), True),
        ("围栏包裹", FENCE + "json\n" + good + "\n" + FENCE, False),
        ("散文+围栏", "好的，我这就执行。\n" + FENCE + "json\n"
                      + good + "\n" + FENCE + "\n请稍等。", False),
    ]
    for name, txt, expect_loose in cases:
        info = {}
        v = A.extract_json(txt, info)
        calls = A._extract_calls(v, ALLOWED, 0) if v is not None else []
        check("③ 救回：%s" % name,
              bool(calls) and calls[0][0] == "shell", repr(txt[:60]))
        if expect_loose:
            check("③ %s 必须走宽松路径" % name,
                  info.get("loose") is True, repr(info))
        else:
            check("③ %s 由严格路径救回（不该标 loose）" % name,
                  info.get("loose") is not True, repr(info))

    # ── ④ 严格成功时**不得**走宽松（行为逐字不变）──
    strict_samples = [
        good,
        '{"action": "final", "content": "好了"}',
        '{"tool_calls": [{"function": {"name": "read", "arguments": "{}"}}]}',
        '[{"action":"tool_call","tool":"grep","arguments":{}}]',
    ]
    all_strict = True
    detail = ""
    for s in strict_samples:
        info = {}
        v = A.extract_json(s, info)
        if v is None or info.get("loose"):
            all_strict = False
            detail = repr((s[:40], info))
    check("④ 严格样本都不走宽松路径", all_strict, detail)

    # ── ⑤ 负向测试：判据不能是摆设 ──
    info = {}
    v = A.extract_json("这不是 JSON，只是一段散文。", info)
    check("⑤ 负向：纯散文解不出 JSON", v is None, repr(v))
    info = {}
    v = A.extract_json('{"action": "tool_call", "tool": ', info)
    check("⑤ 负向：截断 JSON 不被宽松兜底糊出来", v is None, repr(v))
    info = {}
    v = A.extract_json("{'a': 'b', 'c': ", info)
    check("⑤ 负向：残缺单引号 JSON 解不出", v is None, repr(v))

    # ── ⑥ 端到端：parse_agent_reply 派发出工具调用 + 记下 loose_json ──
    diag = {}
    kind, val = A.parse_agent_reply(
        "当然。\n" + good.replace('"ls -la /home/user"}}',
                                  '"ls -la /home/user",}}'),
        ALLOWED, diag)
    check("⑥ 端到端派发 tool_calls", kind == "calls"
          and isinstance(val, list) and val and val[0][0] == "shell",
          repr((kind, val))[:120])
    check("⑥ diag 记下 loose_json", diag.get("loose_json") is True, repr(diag))

    # ── ⑦ 既有判据不回归（协议/截断/描述压缩）──
    print("")
    print("—— %d 项检查，失败 %d 项 ——" % (COUNT[0], len(FAILS)))
    if FAILS:
        print("失败项: " + ", ".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
