#!/usr/bin/env python3
'''test_trunc_final.py —— 截断 final 修复 + 解析前剥平台装饰 的离线自检（不触网）。

⭐ 为什么要有这条判据（2026-12-04 生产实测）：
   22:29:55 那轮上游给的是**完整的 879 字答复**，只是 JSON 结尾少了一个引号和一个括号
   ⇒ 网关把整段正文当成协议残片剥掉 ⇒ 用户只看到一句「工具调用未派发」。
   根因：_repair_truncated_calls 只认 tool_call ⇒ final 完全没有修复路径。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块的常量取期望）。
   · 判据打在**用户可见的结果**上（客户端到底收到了什么文本）。
   · 截断的 tool_call **必须仍然拦截**（半截命令不能派发）——这条不许被修复削弱。
   · 每条判据都做过变异测试（改坏被测对象 ⇒ 必须红）。

跑法：python3 tools/test_trunc_final.py
'''
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_agent as AGENT  # noqa: E402

ALLOWED = ["edit", "glob", "grep", "question", "read", "shell", "skill",
           "subagent", "todowrite", "webfetch", "websearch", "write", "execute"]

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAILED.append(name)


# ── 硬编码的样本与期望（不从被测模块取）────────────────────────────────
DQ = chr(34)
BODY = "## 结论：已经弄好了"
DECOR = "<br/><span style=" + DQ + "color: #C9CDD4;" + DQ + ">（AI生成）</span>"

TRUNC_FINAL = "{" + DQ + "action" + DQ + ": " + DQ + "final" + DQ + ", " + DQ + "content" + DQ + ": " + DQ + BODY
FULL_FINAL = TRUNC_FINAL + DQ + "}"
TRUNC_CALL = ("{" + DQ + "action" + DQ + ": " + DQ + "tool_call" + DQ + ", " + DQ + "tool" + DQ + ": "
              + DQ + "shell" + DQ + ", " + DQ + "args" + DQ + ": {" + DQ + "command" + DQ + ": " + DQ + "echo hi")
FULL_CALL = TRUNC_CALL + DQ + "}}"
BAD_NAME = ("{" + DQ + "action" + DQ + ": " + DQ + "tool_call" + DQ + ", " + DQ + "tool" + DQ + ": "
            + DQ + "rm_rf" + DQ + ", " + DQ + "args" + DQ + ": {" + DQ + "command" + DQ + ": " + DQ + "x" + DQ + "}}")
EMPTY_CONTENT = "{" + DQ + "action" + DQ + ": " + DQ + "final" + DQ + ", " + DQ + "content" + DQ + ": " + DQ
NUM_CONTENT = "{" + DQ + "action" + DQ + ": " + DQ + "final" + DQ + ", " + DQ + "content" + DQ + ": 123"
PROSE = "这是一段正常的散文答复。"
BS = chr(92)
# C11：救回的正文里本身带协议 JSON 片段（内容里是转义引号）⇒ 不许被兜底再剥一次
BODY11_RAW = "协议形如 {" + BS + DQ + "action" + BS + DQ + ": " + BS + DQ + "final" + BS + DQ + "} 这样"
BODY11_EXPECT = "协议形如 {" + DQ + "action" + DQ + ": " + DQ + "final" + DQ + "} 这样"
C11_TRUNC_FINAL = ("{" + DQ + "action" + DQ + ": " + DQ + "final" + DQ + ", "
                   + DQ + "content" + DQ + ": " + DQ + BODY11_RAW)
# C12：截断的 tool_call 里带 content 字段 ⇒ action 守卫必须拦住，不许救成 final
C12_TRUNC_CALL = TRUNC_CALL + DQ + "}, " + DQ + "content" + DQ + ": " + DQ + "顺便说一句"
# 站点2 形态：正文里先有个假候选 [3] ⇒ extract_json 返回的不是 None ⇒ 走第二个修复站点
FAKE_THEN_TRUNC = "见下表：[3]" + chr(10) + TRUNC_FINAL

# 硬编码的期望片段（说明文案不许从被测常量取）
NOTE_TRUNC_CALL = "拆成几次较短的调用"
NOTE_NOT_DISPATCHED = "未派发"


def parse(t: str):
    d: dict = {}
    k, v = AGENT.parse_agent_reply_safe(t, ALLOWED, d)
    return k, v, d


print("[1] 截断的 final（缺结尾引号 + 括号）⇒ 必须救回正文")
k, v, d = parse(TRUNC_FINAL)
check("C1 kind=text", k == "text", k)
check("C1 正文逐字等于硬编码期望", v == BODY, repr(v)[:80])
check("C1 recovered_final=True", d.get("recovered_final") is True, str(d))
check("C1 truncated=True", d.get("truncated") is True)
check("C1 proto_broken=True", d.get("proto_broken") is True)
check("C1 正文里没有 JSON 残片", ("{" not in v) and ("action" not in v), repr(v)[:80])
check("C1 没被兜底剥掉", d.get("stripped") is not True)

print("[2] 同样的截断 final + 平台装饰 ⇒ 装饰里的未转义双引号不许破坏修复")
k, v, d = parse(TRUNC_FINAL + DECOR)
check("C2 正文逐字等于硬编码期望", v == BODY, repr(v)[:80])
check("C2 装饰被剥掉", ("<span" not in v) and ("AI生成" not in v), repr(v)[:80])
check("C2 recovered_final=True", d.get("recovered_final") is True)

print("[3] 完整的 final ⇒ 行为不变")
k, v, d = parse(FULL_FINAL)
check("C3 正文逐字等于硬编码期望", v == BODY, repr(v)[:80])
check("C3 不算 recovered_final", d.get("recovered_final") is not True)
check("C3 不算 proto_broken", d.get("proto_broken") is not True)

print("[4] 截断的 tool_call ⇒ 必须仍然拦截（半截命令绝不能派发）")
k, v, d = parse(TRUNC_CALL)
check("C4 kind=text（没派发）", k == "text", k)
check("C4 提示里含硬编码片段", NOTE_TRUNC_CALL in v, repr(v)[:80])
check("C4 半截命令没外泄", "echo hi" not in v, repr(v)[:80])
check("C4 不算 recovered_final", d.get("recovered_final") is not True)
check("C4 truncated=True", d.get("truncated") is True)

print("[5] 正常的 tool_call ⇒ 行为不变")
k, v, d = parse(FULL_CALL)
check("C5 kind=calls", k == "calls", k)
check("C5 工具名=shell", isinstance(v, list) and len(v) == 1 and v[0][0] == "shell", str(v)[:80])
check("C5 参数解析正确", isinstance(v, list) and json.loads(v[0][1]).get("command") == "echo hi")

print("[6] 散文 ⇒ 原样")
k, v, d = parse(PROSE)
check("C6 原样返回", k == "text" and v == PROSE, repr(v)[:60])
check("C6 不算 proto_broken", d.get("proto_broken") is not True)

print("[7] 工具名不在白名单 ⇒ 仍然剥掉 + 明说未派发（兜底不许被削弱）")
k, v, d = parse(BAD_NAME)
check("C7 含硬编码片段「未派发」", NOTE_NOT_DISPATCHED in v, repr(v)[:80])
check("C7 stripped=True", d.get("stripped") is True)
check("C7 不算 recovered_final", d.get("recovered_final") is not True)

print("[8] content 为空 / 非字符串 ⇒ 不许救（不能把空串当答复）")
for label, t in (("C8", EMPTY_CONTENT), ("C9", NUM_CONTENT)):
    k, v, d = parse(t)
    check(label + " 不算 recovered_final", d.get("recovered_final") is not True, str(d))
    check(label + " 含硬编码片段「未派发」", NOTE_NOT_DISPATCHED in v, repr(v)[:80])

print("[9] 站点2：正文里有假候选时也要救回")
k, v, d = parse(FAKE_THEN_TRUNC)
check("C10 正文逐字等于硬编码期望", v == BODY, repr(v)[:80])
check("C10 recovered_final=True", d.get("recovered_final") is True, str(d))

print("[11] 救回的正文里本身带协议 JSON 片段 ⇒ 不许被兜底再剥一次（补丁 C）")
k, v, d = parse(C11_TRUNC_FINAL)
check("C11 正文逐字等于硬编码期望", v == BODY11_EXPECT, repr(v)[:100])
check("C11 没有被塞进「未派发」提示", NOTE_NOT_DISPATCHED not in v, repr(v)[:100])
check("C11 recovered_final=True", d.get("recovered_final") is True, str(d))
check("C11 没被剥", d.get("stripped") is not True)

print("[12] 截断的 tool_call 带 content 字段 ⇒ 不许救成 final")
k, v, d = parse(C12_TRUNC_CALL)
check("C12 kind=text（没派发）", k == "text", k)
check("C12 提示里含硬编码片段", NOTE_TRUNC_CALL in v, repr(v)[:80])
check("C12 不算 recovered_final", d.get("recovered_final") is not True, str(d))
check("C12 content 没有泄漏成答复", "顺便说一句" not in v, repr(v)[:80])

print("[10] 一致性交叉检查（不作为期望来源）")
check("X1 strip_provider_decoration(DECOR) 为空", AGENT.strip_provider_decoration(DECOR) == "")

print("")
if FAILED:
    print("FAILED: " + ", ".join(FAILED))
    sys.exit(1)
print("ALL OK")
