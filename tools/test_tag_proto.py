#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_tag_proto.py —— 协议 v2（<tool> 标签信封 + 自由文本参数）的离线判据。

⭐ 2026-12-06 换协议：JSON 协议（裸 JSON / ```tool_json / ```tool:<名字> / <function=…> /
   五级修复 / 候选竞争 / 截断补齐）整体退役，本判据取代 test_tool_proto_fence.py 与
   test_tool_example.py。
⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做过变异测试（纪律⑧）。

跑法：python3 tools/test_tag_proto.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_tag_proto_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_TAG = "<tool name="
WANT_SHELL = "shell"
WANT_WRITE = "write"
# ⭐ 期望打在**解码后的参数值**上（args 是 pyDumps 出来的 JSON 串，裸串比较会被转义骗过）
WANT_SINGLE_COMMAND = "date '+now'" + chr(10) + 'echo "hi"'
WANT_MULTI_PATH = "/tmp/a.txt"
WANT_MULTI_CONTENT = "第一行" + chr(10) + '含 "引号" 和 ' + chr(92) + " 反斜杠"
WANT_TYPED_LINES = ["x", "y"]
WANT_TYPED_N = 42
WANT_TYPED_OK = True
WANT_PROSE = "## 结论" + chr(10) + "已经弄好了。"
WANT_MENTION = "我打算用 <tool name=" + chr(34) + "shell" + chr(34) + "> 来说明这件事。"
WANT_NOTE_MARK = "这次的工具调用没有执行"
#: ⭐ 结束标签变体用例（2026-12-06 full 冒烟抓到：模型把 </arg> 写成 </argument>）
WANT_VARIANT_PATH = "/tmp/a.txt"
WANT_VARIANT_CONTENT = "第一行" + chr(10) + "第二行"
WANT_FORBIDDEN_OLD = ["tool_json", "action=tool_call", '"action"']

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:220])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, timeout=120)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
    sys.exit(3)
r = json.loads(p.stdout.decode("utf-8", "replace"))


def first_call(x):
    v = x.get("val")
    if x.get("kind") != "calls" or not v:
        return "", ""
    return v[0][0], v[0][1]


def args_of(s: str) -> dict:
    try:
        d = json.loads(s)
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


print("[1] 提示词只教 <tool> 标签协议")
check("1.1 提示词含 <tool name=", WANT_TAG in r["prompt"], repr(r["prompt"][:200]))
for bad in WANT_FORBIDDEN_OLD:
    check("1.2 提示词不含旧协议痕迹 %r" % bad, bad not in r["prompt"])
check("1.3 写明不调工具就直接写正文", "直接写回答正文" in r["prompt"])
check("1.4 写明参数值不用转义", "不用转义" in r["prompt"])

print("[2] 单参数工具：整个 body 就是参数值（零转义）")
n1, a1 = first_call(r["single"])
check("2.1 派发 shell", n1 == WANT_SHELL, repr(r["single"]))
d1 = args_of(a1)
check("2.2 command 逐字等于期望（单引号/双引号/换行都零转义）",
      d1.get("command") == WANT_SINGLE_COMMAND, repr(d1))

print("[3] 多参数：<arg name=…>")
n2, a2 = first_call(r["multi"])
check("3.1 派发 write", n2 == WANT_WRITE, repr(r["multi"]))
d2 = args_of(a2)
check("3.2 filePath 逐字等于期望", d2.get("filePath") == WANT_MULTI_PATH, repr(d2))
check("3.3 content 逐字等于期望（换行/引号/反斜杠都零转义）",
      d2.get("content") == WANT_MULTI_CONTENT, repr(d2))

print("[4] 按 schema 做类型转换")
n3, a3 = first_call(r["typed"])
check("4.1 派发 write", n3 == WANT_WRITE)
d3 = args_of(a3)
check("4.2 array 参数转成数组", d3.get("lines") == WANT_TYPED_LINES, repr(d3))
check("4.3 integer 参数转成数字", d3.get("n") == WANT_TYPED_N, repr(d3))
check("4.4 boolean 参数转成布尔", d3.get("ok") is WANT_TYPED_OK, repr(d3))

print("[5] 多个标签块 ⇒ 多个调用（顺序保持）")
check("5.1 两个调用", r["two"].get("kind") == "calls" and len(r["two"]["val"]) == 2,
      repr(r["two"]))

print("[6] 派发不了的**不许伪装成功**，也不许往正文写网关说明（会污染 agent 上下文）")
u = r["unclosed"]
check("6.1 未闭合 ⇒ 文本", u.get("kind") == "text", repr(u))
check("6.2 记 truncated", u["diag"].get("truncated") is True, repr(u["diag"]))
check("6.3 proto_shape=truncated_tag", u["diag"].get("proto_shape") == "truncated_tag", repr(u["diag"]))
check("6.4 残片被剥掉", "rm -rf" not in (u.get("val") or ""), repr(u.get("val")))
check("6.5 ⛔ 正文里不许有网关说明（2026-12-06 用户要求：会污染 agent 上下文）",
      WANT_NOTE_MARK not in (u.get("val") or "") and "[网关]" not in (u.get("val") or ""),
      repr(u.get("val")))
check("6.6 剥掉残片后正文为空（一个字节都不许编）",
      (u.get("val") or "").strip() == "", repr(u.get("val")))
rj = r["rejected"]
check("6.7 白名单外不派发", rj.get("kind") == "text" and
      rj["diag"].get("proto_shape") == "name_rejected", repr(rj))
am = r["ambiguous"]
check("6.8 多参数工具没写 <arg> ⇒ 不猜", am.get("kind") == "text" and
      am["diag"].get("proto_shape") == "arg_ambiguous", repr(am))

print("[7] 没有标签 ⇒ 整段就是正文（不许吃掉回答）")
check("7.1 纯散文逐字返回", r["prose"].get("kind") == "text" and r["prose"].get("val") == WANT_PROSE,
      repr(r["prose"]))
check("7.2 正文里**提到**标签 ⇒ 原样返回（行首规则）",
      r["prose_mention"].get("kind") == "text" and r["prose_mention"].get("val") == WANT_MENTION,
      repr(r["prose_mention"]))

print("[8] 参数兜底顺序（2026-12-06 真上游冒烟 A4 抓到后补）")
n8, a8 = first_call(r["attrs"])
d8 = args_of(a8)
check("8.1 标签属性当参数", n8 == "read" and d8.get("path") == "/a.txt", repr(r["attrs"]))
n9, a9 = first_call(r["json_body"])
d9 = args_of(a9)
check("8.2 body 是 JSON 对象 ⇒ 当参数表",
      n9 == "write" and d9.get("filePath") == "/a" and d9.get("content") == "c", repr(r["json_body"]))
n10, a10 = first_call(r["single_req"])
d10 = args_of(a10)
check("8.3 多参数但只有一个必填 ⇒ body 给那个必填参数",
      n10 == "read" and d10.get("path") == "/a.txt", repr(r["single_req"]))
uk = r["unknown_keys"]
check("8.4 JSON 里有 schema 外的键 ⇒ 不派发、明说",
      uk.get("kind") == "text" and uk["diag"].get("proto_shape") == "arg_unknown_keys", repr(uk))
check("8.5 多必填 + 没写 <arg> ⇒ 仍然不猜",
      r["ambiguous"]["diag"].get("proto_shape") == "arg_ambiguous", repr(r["ambiguous"]))

print("[9] 结束标签变体（2026-12-06 full 冒烟 run 47653172287 抓到：模型写成 </argument>）")
n11, a11 = first_call(r["arg_variant"])
d11 = args_of(a11)
check("9.1 派发 write（不许整次调用被丢）", n11 == WANT_WRITE, repr(r["arg_variant"]))
check("9.2 filePath 逐字等于期望", d11.get("filePath") == WANT_VARIANT_PATH, repr(d11))
check("9.3 content 逐字等于期望（换行保留）",
      d11.get("content") == WANT_VARIANT_CONTENT, repr(d11))
check("9.4 诊断里没有 arg_unclosed",
      "arg_unclosed" not in json.dumps(r["arg_variant"].get("diag") or {}, ensure_ascii=False),
      repr(r["arg_variant"].get("diag")))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")