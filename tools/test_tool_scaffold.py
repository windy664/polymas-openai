#!/usr/bin/env python3
"""test_tool_scaffold.py —— POLYMAS_TOOL_SCAFFOLD（工具脚手架开关）离线自检（不触网）。

⭐ 为什么要有这条判据（2026-12-05 用户拍板）：
   opencode 的 system 已整段转发（42581 字）+ 13 个工具定义一起发 ⇒ 上游自己就知道
   工具怎么用；我们再写「你没有工具 / 不要自己去执行 / 要不要调工具」就是跟 system
   打架（实测 45.1% 思考字符是自我回溯）。
   ⇒ 关（=0）时这些纠正句**一句都不许出现**，但**翻译层必须留着**
     （上游无原生 tool calling ⇒ 没有 JSON 形状约定，工具调用就派发不出去）。

⭐ 判据设计：期望全部硬编码在本文件（纪律①）；两臂对照（缺省=现状 vs 关）⇒ 判据能红（纪律⑧）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_agent as A  # noqa: E402

FIX = os.path.join(REPO, "tools", "fixtures", "opencode_tools_20261204.json")

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAILED.append(name)


def setenv(**kw) -> None:
    for k in list(os.environ):
        if k.startswith("POLYMAS_"):
            os.environ.pop(k)
    for k, v in kw.items():
        os.environ[k] = v


TOOLS = json.load(open(FIX, encoding="utf-8"))
ALLOWED = [t["function"]["name"] for t in TOOLS]

Q = chr(34)
SCAFFOLD_OFF = "0"
BANNED = ["你没有", "不要自己去执行", "不要自己执行", "调用方",
          "要不要调工具", "什么时候必须调工具", "不要因为", "工具没有返回"]
#: 翻译层（**不能删**）：两臂的骨架不同 ⇒ 期望分别硬编码
MUST_PLAIN_ARM = ["要调工具 ⇒ 只输出这一条 JSON",
                  "{" + Q + "action" + Q + ": " + Q + "tool_call" + Q,
                  "可用工具：", "- shell:",
                  "不调工具 ⇒ **直接写回答正文**。"]
MUST_OLD_ARM = ["{" + Q + "action" + Q + ": " + Q + "tool_call" + Q,
                "可用工具：", "- shell:",
                "{" + Q + "action" + Q + ": " + Q + "final" + Q]
ON_MARK = "调用方"
CALL = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", " + Q + "tool" + Q
        + ": " + Q + "shell" + Q + ", " + Q + "arguments" + Q + ": {" + Q + "command" + Q
        + ": " + Q + "date" + Q + "}}")
PROSE = "## 结论" + chr(10) + "已经弄好了。"
LEGACY = ("{" + Q + "action" + Q + ": " + Q + "final" + Q + ", " + Q + "content" + Q
          + ": " + Q + "搞定" + Q + "}")
MSGS = [{"role": "user", "content": "看看 /home/user 下有什么"},
        {"role": "assistant", "content": "好"},
        {"role": "tool", "content": "a.txt"}]


def ins(**kw):
    setenv(**kw)
    return A.tool_instructions(TOOLS)


print("[1] 缺省（不设 env）⇒ 现状逐字不变")
d_default = ins()
d_on = ins(POLYMAS_TOOL_SCAFFOLD="1")
check("1.1 缺省与显式开逐字相同", d_default == d_on,
      "%d vs %d" % (len(d_default), len(d_on)))
check("1.2 缺省仍含纠正句（证明判据能区分两臂）", ON_MARK in d_default)

print("[2] 关（=0）⇒ 纠正句一句都不许出现；翻译层必须留着")
ARMS = [("2.1 纯关", {}, MUST_OLD_ARM),
        ("2.2 关+PLAIN_FINAL（生产组合）", {"POLYMAS_PLAIN_FINAL": "1"}, MUST_PLAIN_ARM),
        ("2.3 关+软化", {"POLYMAS_AGENT_SOFT_PROTOCOL": "1"}, MUST_OLD_ARM),
        ("2.4 关+PLAIN+软化",
         {"POLYMAS_PLAIN_FINAL": "1", "POLYMAS_AGENT_SOFT_PROTOCOL": "1"}, MUST_PLAIN_ARM)]
for label, kw, must in ARMS:
    t = ins(POLYMAS_TOOL_SCAFFOLD=SCAFFOLD_OFF, **kw)
    bad = [b for b in BANNED if b in t]
    miss = [m for m in must if m not in t]
    check(label + "：BANNED 全不在", not bad, repr(bad))
    check(label + "：翻译层 MUST 全在", not miss, repr(miss))

print("[3] 关 ⇒ 整条提问里也没有纠正句")
setenv(POLYMAS_TOOL_SCAFFOLD=SCAFFOLD_OFF, POLYMAS_PLAIN_FINAL="1")
q = A.build_agent_question(MSGS, TOOLS, "继续", forward_system=False)
bad = [b for b in BANNED if b in q]
check("3.1 整条 question 里 BANNED 全不在", not bad, repr(bad))
check("3.2 整条 question 里翻译层还在", "要调工具 ⇒ 只输出这一条 JSON" in q)

print("[4] 关 ⇒ 解析行为一字不变（开关只改提示词）")


def parse(text, **kw):
    setenv(**kw)
    d: dict = {}
    return A.parse_agent_reply_safe(text, ALLOWED, d)


for label, sample, want_kind, want_val in (
        ("4.1 工具调用", CALL, "calls", None),
        ("4.2 散文", PROSE, "text", PROSE),
        ("4.3 老式 final 外壳", LEGACY, "text", "搞定")):
    k0, v0 = parse(sample, POLYMAS_PLAIN_FINAL="1")
    k1, v1 = parse(sample, POLYMAS_PLAIN_FINAL="1", POLYMAS_TOOL_SCAFFOLD=SCAFFOLD_OFF)
    ok = (k0 == want_kind == k1)
    if want_val is not None:
        ok = ok and (v0 == want_val) and (v1 == want_val)
    check(label + "：开/关一致且符合硬编码期望", ok,
          "%r/%r vs %r/%r" % (k0, v0, k1, v1))

print("[5] 默认值防「悄悄改回关」")
_env = {k: v for k, v in os.environ.items() if k != "POLYMAS_TOOL_SCAFFOLD"}
_r = subprocess.run([sys.executable, "-c",
                     "import polymas_agent as A; print(A._tool_scaffold_on())"],
                    cwd=REPO, env=_env, capture_output=True, text=True, timeout=60)
check("5.1 缺省 = True（现状）", (_r.stdout or "").strip() == "True",
      repr((_r.stdout or "")[-30:] + (_r.stderr or "")[-80:]))

print("")
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
