#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_kimi_native_hist.py —— 「kimi 时把历史转成原生 XTML」的离线判据（2026-12-07）。

⭐ 依据：moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py（官方渲染规则，逐条核过）。
⭐ 本轮范围（用户问卷 Q1）：**只转历史** —— 工具清单与 <tool> 输出格式保持现状。
⭐ 期望值全部**硬编码**在本文件（纪律①：期望值不许引用被测对象的常量表）。
⭐ 判据打在**用户可见结果**上（纪律⑥）：渲染出来的历史块逐字对官方文法，
   并且我们自己的解析器要能**读回来**（round-trip），否则模型写不出、我们也认不出。

跑法：python3 tools/test_kimi_native_hist.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_kimi_hist_probe.mjs")

EOM = "<|end_of_msg|>"

# ── 硬编码期望（纪律①）──────────────────────────────────────────────────

#: [1] 最基础的一条：user → assistant(正文 + tool_calls) → tool
BASIC_B0 = '<|open|>message role="user"<|sep|>第一句<|close|>message<|sep|><|end_of_msg|>'
BASIC_B1 = (
    '<|open|>message role="assistant"<|sep|>'
    '<|open|>think<|sep|><|close|>think<|sep|>'
    '<|open|>response<|sep|>好的<|close|>response<|sep|>'
    '<|open|>tools<|sep|>'
    '<|open|>call tool="shell" index="1"<|sep|>'
    '<|open|>argument key="command" type="string"<|sep|>ls -l<|close|>argument<|sep|>'
    '<|open|>argument key="timeout" type="number"<|sep|>30<|close|>argument<|sep|>'
    '<|close|>call<|sep|>'
    '<|close|>tools<|sep|>'
    '<|close|>message<|sep|><|end_of_msg|>'
)
BASIC_B2 = '<|open|>message role="tool" tool="shell" index="1"<|sep|>total 0<|close|>message<|sep|><|end_of_msg|>'

#: [2] 六种参数类型；非字符串值必须保留**原始 JSON 字面量**（1e2 / {"a":1} / [1,2]）
ARG_FRAGS = [
    '<|open|>argument key="s" type="string"<|sep|>hi<|close|>argument<|sep|>',
    '<|open|>argument key="n" type="number"<|sep|>1e2<|close|>argument<|sep|>',
    '<|open|>argument key="b" type="boolean"<|sep|>true<|close|>argument<|sep|>',
    '<|open|>argument key="z" type="null"<|sep|>null<|close|>argument<|sep|>',
    '<|open|>argument key="o" type="object"<|sep|>{"a":1}<|close|>argument<|sep|>',
    '<|open|>argument key="arr" type="array"<|sep|>[1,2]<|close|>argument<|sep|>',
]

#: [16] 开关关掉时，legacy 提示词的**开头**必须逐字不变（现状不许被动到）
LEGACY_PREFIX = (
    "<对话记录>\n"
    "[用户] 第一句\n"
    "[助手] 好的\n"
    '[助手] 调用工具 shell，参数 {"command":"ls -l","timeout":30}\n'
    "[工具结果] total 0\n"
    "</对话记录>\n"
    "当前任务：继续\n"
)

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:300])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-1200:])
    sys.exit(3)
try:
    R = json.loads(p.stdout.decode("utf-8", "replace"))
except Exception as e:  # noqa: BLE001
    print("探针输出不是 JSON：", e)
    sys.exit(3)

C = R["cases"]
B = R["builds"]


def blocks(name):
    return C[name]["blocks"]


def diag(name):
    return C[name]["diag"]


def joined(name):
    return C[name]["joined"]


# ── [1] 基础形状逐字等于官方文法 ────────────────────────────────────────
b = blocks("basic")
check("[1] basic 三块逐字等于官方文法", b == [BASIC_B0, BASIC_B1, BASIC_B2],
      json.dumps(b, ensure_ascii=False)[:300])
check("[1b] basic diag：1 块调用 / 3 个消息块 / 工具名被对齐 1 次",
      diag("basic").get("kimi_hist_calls") == 1
      and diag("basic").get("kimi_hist_blocks") == 3
      and diag("basic").get("kimi_hist_aligned") == 1,
      json.dumps(diag("basic"), ensure_ascii=False))

# ── [2] 参数类型 + 原始字面量 ───────────────────────────────────────────
j = joined("arg_types")
pos = [j.find(f) for f in ARG_FRAGS]
check("[2] 六种参数类型齐全且按原顺序", all(x >= 0 for x in pos) and pos == sorted(pos),
      json.dumps(pos))
check("[2b] 非字符串值保留原始 JSON 字面量（1e2 / {\"a\":1} / [1,2]）",
      '<|sep|>1e2<|close|>' in j and '<|sep|>{"a":1}<|close|>' in j and "<|sep|>[1,2]<|close|>" in j)
check("[2c] 字符串值用解码后的文本（不是带引号的字面量）",
      '<|sep|>hi<|close|>argument<|sep|>' in j and '<|sep|>"hi"<|close|>' not in j)
check("[2d] call 标签带 tool 与 index",
      '<|open|>call tool="anytool" index="1"<|sep|>' in j)

# ── [3] 参数不是合法 JSON 对象 ⇒ 整块 <json type="object"> ───────────────
j = joined("json_block")
check("[3] 非法参数 ⇒ 整块 json type=object 原文",
      '<|open|>json type="object"<|sep|>不是 JSON<|close|>json<|sep|>' in j
      and "argument key=" not in j, j[:200])
check("[3b] round-trip：解析器必须拒派（native_bad_args），不许派发空参数",
      [x["reason"] for x in C["json_block"]["roundtrip"]["blocked"]] == ["native_bad_args"],
      json.dumps(C["json_block"]["roundtrip"], ensure_ascii=False))

# ── [4] 空参数 / 缺参数 ────────────────────────────────────────────────
j = joined("empty_args")
check("[4] 空参数与缺参数 ⇒ 没有 argument 也没有 json 子块",
      '<|open|>call tool="shell" index="1"<|sep|><|close|>call<|sep|>' in j
      and '<|open|>call tool="probe_tool" index="2"<|sep|><|close|>call<|sep|>' in j
      and "argument key=" not in j and "<|open|>json" not in j, j[:220])
#: ⭐⭐ 2026-12-07 生产事故 50113 后语义变更：调用块**形状完整**、只缺必填参数 ⇒ **照派**，
#:   不再判协议坏（旧行为直接 502「truncated; not executed」，用户整条对话不可用）。
#:   「派出的调用缺必填」由 usable.ts::unusableCalls + retry.ts 收口（原样重发一次）。
#:   ⛔ 真截断 / 参数没收尾 / 非法参数 仍必须拒派（见 [3b]）。
check("[4b] round-trip：必填缺失照派（形状完整不许判坏），拒派列表必须为空",
      C["empty_args"]["roundtrip"]["blocked"] == []
      and [c[0] for c in C["empty_args"]["roundtrip"]["calls"]] == ["shell", "probe_tool"],
      json.dumps(C["empty_args"]["roundtrip"], ensure_ascii=False))

# ── [5] 工具结果乱序 ⇒ 按 tool_call_id 匹配位置重排 + 名字对齐 ───────────
b = blocks("reorder")
check("[5] 乱序工具结果被重排成调用顺序（shell=1 → write=2）",
      len(b) == 3
      and b[1] == '<|open|>message role="tool" tool="shell" index="1"<|sep|>跑完了<|close|>message<|sep|><|end_of_msg|>'
      and b[2] == '<|open|>message role="tool" tool="write" index="2"<|sep|>写好了<|close|>message<|sep|><|end_of_msg|>',
      json.dumps(b[1:], ensure_ascii=False))
check("[5b] 名字对齐计数 = 2", diag("reorder").get("kimi_hist_aligned") == 2,
      json.dumps(diag("reorder"), ensure_ascii=False))
# 工具结果自带**过期**的 name ⇒ 匹配到的调用是权威（官方：不能与重排后的位置不一致）
b = blocks("stale_name_aligned")
check("[5c] 过期工具名被对齐成匹配到的函数名（shell=1 → write=2）",
      len(b) == 3
      and b[1] == '<|open|>message role="tool" tool="shell" index="1"<|sep|>跑完了<|close|>message<|sep|><|end_of_msg|>'
      and b[2] == '<|open|>message role="tool" tool="write" index="2"<|sep|>写好了<|close|>message<|sep|><|end_of_msg|>'
      and diag("stale_name_aligned").get("kimi_hist_aligned") == 2,
      json.dumps(b[1:], ensure_ascii=False))

# ── [6] 一段匹配不全 ⇒ 整段原样不动 ────────────────────────────────────
b = blocks("unresolved_run")
check("[6] 匹配不全的整段保持原顺序与自带名字（write=1 → shell=2）",
      len(b) == 3
      and b[1] == '<|open|>message role="tool" tool="write" index="1"<|sep|>A<|close|>message<|sep|><|end_of_msg|>'
      and b[2] == '<|open|>message role="tool" tool="shell" index="2"<|sep|>B<|close|>message<|sep|><|end_of_msg|>',
      json.dumps(b[1:], ensure_ascii=False))
check("[6b] 匹配不全 ⇒ 不做任何名字对齐（aligned=0）",
      diag("unresolved_run").get("kimi_hist_aligned") == 0)

# ── [7] 工具名解析不出来 ⇒ 官方抛 ⇒ 退回 legacy（不许静默）──────────────
check("[7] 工具名解析不出来 ⇒ blocks=None 且 diag 留痕",
      blocks("tool_name_unresolvable") is None
      and diag("tool_name_unresolvable").get("kimi_hist_fallback") == "tool_name_unresolvable",
      json.dumps(diag("tool_name_unresolvable"), ensure_ascii=False))

# ── [8] 属性值转义只有 & 与 " ──────────────────────────────────────────
b = blocks("attr_escape")
check("[8] 属性值转义：& → &amp;，\" → &quot;",
      len(b) == 2
      and 'name="a&amp;b&quot;c"' in b[0]
      and 'tool="we&amp;ird&quot;tool"' in b[1],
      json.dumps(b, ensure_ascii=False)[:260])

# ── [9] think 通道 ─────────────────────────────────────────────────────
b = blocks("think")
check("[9] reasoning_content 填进 think 通道",
      len(b) == 2 and "<|open|>think<|sep|>想一下<|close|>think<|sep|>" in b[0], b[0][:160] if b else "")
check("[9b] 空 reasoning ⇒ think 标签仍在、内容为空（官方：通道是结构性的）",
      len(b) == 2 and "<|open|>think<|sep|><|close|>think<|sep|>" in b[1], b[1][:160] if len(b) > 1 else "")

# ── [10] 未知 role ─────────────────────────────────────────────────────
check("[10] 未知 role（developer）且要转发 ⇒ 官方抛 ⇒ 退回 legacy + 留痕",
      blocks("unknown_role_forward") is None
      and diag("unknown_role_forward").get("kimi_hist_fallback") == "unknown_role:developer",
      json.dumps(diag("unknown_role_forward"), ensure_ascii=False))
check("[10b] 不转发 system/developer 时直接跳过（与 legacy 一致）",
      blocks("unknown_role_skipped") == [], json.dumps(blocks("unknown_role_skipped"), ensure_ascii=False))

# ── [11] 图片内容 ⇒ 退回 legacy ────────────────────────────────────────
check("[11] 图片内容 ⇒ 退回 legacy + 留痕",
      blocks("image_content") is None
      and diag("image_content").get("kimi_hist_fallback") == "image_content",
      json.dumps(diag("image_content"), ensure_ascii=False))

# ── [12] 多段纯文本 content ⇒ 官方是直接拼接 ───────────────────────────
check("[12] 多段 text content 直接拼接（无换行）",
      blocks("text_parts") == ['<|open|>message role="user"<|sep|>甲乙<|close|>message<|sep|><|end_of_msg|>'],
      json.dumps(blocks("text_parts"), ensure_ascii=False))

# ── [13] 历史正文里的 <tool> 块 ⇒ 转成原生调用块 ────────────────────────
b = blocks("content_convert")
check("[13] 正文里的 <tool> 块被转成原生调用块",
      len(b) == 1
      and "<|open|>response<|sep|>我先看看<|close|>response<|sep|>" in b[0]
      and '<|open|>call tool="shell" index="1"<|sep|>'
          '<|open|>argument key="command" type="string"<|sep|>ls<|close|>argument<|sep|>'
          "<|close|>call<|sep|>" in b[0],
      b[0][:300] if b else "")
check("[13b] 转换后正文里不许再留 <tool 标签", len(b) == 1 and "<tool" not in b[0])
check("[13c] 转换计数留痕 converted=1 / broken=0",
      diag("content_convert").get("kimi_hist_converted") == 1
      and diag("content_convert").get("kimi_hist_broken") == 0,
      json.dumps(diag("content_convert"), ensure_ascii=False))

# ── [14] 坏块原样保留（用户要求：不吞并）──────────────────────────────
b = blocks("content_broken_kept")
check("[14] 认不出的坏块原样保留在 response 里（不吞并）",
      len(b) == 1 and '<tool name="shell">' in b[0] and "<|open|>tools<|sep|>" not in b[0],
      b[0][:260] if b else "")
check("[14b] 坏块计数留痕 broken=1 / converted=0",
      diag("content_broken_kept").get("kimi_hist_broken") == 1
      and diag("content_broken_kept").get("kimi_hist_converted") == 0,
      json.dumps(diag("content_broken_kept"), ensure_ascii=False))

# ── [15] round-trip：解析器必须能读回来 ────────────────────────────────
check("[15] round-trip basic：读回 shell + 完整参数",
      C["basic"]["roundtrip"]["calls"] == [["shell", '{"command": "ls -l", "timeout": 30}']]
      and C["basic"]["roundtrip"]["blocked"] == []
      and C["basic"]["roundtrip"]["families"] == ["kimi"],
      json.dumps(C["basic"]["roundtrip"], ensure_ascii=False))
check("[15b] round-trip arg_types：六种类型都读得回来",
      C["arg_types"]["roundtrip"]["calls"] == [
          ["anytool", '{"s": "hi", "n": 100.0, "b": true, "z": null, "o": {"a": 1}, "arr": [1, 2]}']
      ],
      json.dumps(C["arg_types"]["roundtrip"], ensure_ascii=False))
check("[15c] round-trip reorder：两个调用按顺序读回",
      C["reorder"]["roundtrip"]["calls"] == [
          ["shell", '{"command": "a"}'],
          ["write", '{"path": "p", "content": "c"}'],
      ],
      json.dumps(C["reorder"]["roundtrip"], ensure_ascii=False))
check("[15d] round-trip content_convert：正文块转出来的调用读得回来",
      C["content_convert"]["roundtrip"]["calls"] == [["shell", '{"command": "ls"}']],
      json.dumps(C["content_convert"]["roundtrip"], ensure_ascii=False))

# ── [16] build 集成：开关关 = 逐字不变；开 = 原生历史 ───────────────────
leg = B["legacy_off"]
check("[16] 开关关（缺省）⇒ legacy 提示词开头逐字不变",
      leg.startswith(LEGACY_PREFIX), repr(leg[:200]))
check("[16b] 开关关 ⇒ 提示词里不许出现任何 XTML 标记",
      "<|open|>" not in leg and "<|sep|>" not in leg and "<|close|>" not in leg)
nat = B["native_on"]
check("[16c] 开关开 + kimi ⇒ 历史是原生块，且不再有 <对话记录>",
      (BASIC_B0 + BASIC_B1 + BASIC_B2) in nat and "<对话记录>" not in nat,
      repr(nat[:160]))
check("[16d] 原生模式下当前任务与工具清单/输出格式保持现状",
      "当前任务：继续" in nat and "可用工具：" in nat and '<tool name="shell">' in nat)
wf = B["native_wrong_family"]
check("[16e] 非 kimi 家族 ⇒ 即使开关开也退回 legacy",
      "<对话记录>" in wf and "<|open|>" not in wf, repr(wf[:160]))

# ── [17] 末条是 tool：原生模式不重复渲染工具返回 ───────────────────────
tn = B["tooltail_native"]
check("[17] 原生模式：工具返回以 role=tool 消息块出现，且不再重复「上一步的工具返回」正文",
      BASIC_B2 in tn and "上一步的工具返回" not in tn and "判断这个结果够不够完成任务" in tn,
      repr(tn[:200]))
check("[17b] legacy 模式仍带「上一步的工具返回：」正文（现状不变）",
      "上一步的工具返回：\ntotal 0" in B["tooltail_legacy"])

# ── [18] 裁剪：消息边界原子 + 省略提示用 system 消息块 ─────────────────
cn = B["clip_native"]
check("[18] 裁剪保留头块与尾块",
      '<|open|>message role="user"<|sep|>头' in cn and '<|open|>message role="user"<|sep|>尾' in cn,
      repr(cn[:120]))
# ⭐ 2026-12-07：工具声明块恒在最前且**不参与裁剪**（它是官方 system 段的 render_tools，
#   裁掉模型就不知道有哪些工具）。同一裁剪用例里必须还在。
check("[18a] 裁剪后工具声明块仍在（不参与裁剪）",
      'type="tool-declare"' in cn and '# Tools' in cn,
      repr(cn[:160]))
check("[18b] 中间块被省略，且省略提示是官方形状的 system 消息块",
      "<|sep|>中" not in cn
      and re.search(r'<\|open\|>message role="system"<\|sep\|>\[…中间省略 \d+ 字…\]'
                    r'<\|close\|>message<\|sep\|><\|end_of_msg\|>', cn) is not None,
      repr(cn[:400]))

# ── [19] 开关语义 ──────────────────────────────────────────────────────
check("[19] 缺省 / 未知值 ⇒ off；on/1/ON ⇒ on；ab ⇒ 逐请求 a,b,a,b",
      R["arms"]["off"] == ["off", "off", "off"]
      and R["arms"]["on"] == ["on", "on", "on"]
      and R["arms"]["ON"] == ["on", "on"]
      and R["arms"]["junk"] == ["off", "off"]
      and R["arms"]["ab"] == ["a", "b", "a", "b"],
      json.dumps(R["arms"], ensure_ascii=False))
check("[19b] 模式解析：空=off / on / 1=on / ab=ab / junk=off",
      R["modes"] == {"empty": "off", "on": "on", "one": "on", "ab": "ab", "junk": "off"},
      json.dumps(R["modes"], ensure_ascii=False))

# ── [20] 结构闸门：每块必须以 <|end_of_msg|> 收尾，且不许混入 legacy 外壳 ──
bad = []
for name, v in C.items():
    bl = v["blocks"]
    if bl is None:
        continue
    for i, one in enumerate(bl):
        if not one.endswith(EOM):
            bad.append(name + "#" + str(i) + ": 没有以 <|end_of_msg|> 收尾")
        if "<对话记录>" in one:
            bad.append(name + "#" + str(i) + ": 混进了 legacy 外壳")
check("[20] 所有消息块都以 <|end_of_msg|> 收尾且不混 legacy 外壳", not bad, "; ".join(bad)[:300])

# ── [21] 官方 tool-declare 块（encoding_k3.py 的 _render_tool_declare）──────
# ⭐ 官方源码：tools 先 deep_sort_dict（递归按键排序），再
#    _open_tag("message", [("role","system"),("type","tool-declare")]) + body
#    + _close_tag("message") + _end_of_msg()，且**在所有消息之前**输出。
#    body = "# Tools\nHere are the available tools, described in JSONSchema.\n\n"
#           + "```json\n" + _json_compact(tools) + "\n```"
# ⚠️ 期望值硬编码（纪律①）：紧凑 JSON 的键序 = deep_sort 后（function < type；
#    description < name < parameters；properties < required < type）。
NL = chr(10)
DECL_JSON = ('{"function":{"description":"跑命令","name":"shell","parameters":'
             '{"properties":{"command":{"type":"string"}},"required":["command"],"type":"object"}},"type":"function"}')
DECL_BLOCK = ('<|open|>message role="system" type="tool-declare"<|sep|>'
              '# Tools' + NL +
              'Here are the available tools, described in JSONSchema.' + NL + NL +
              '```json' + NL + '[' + DECL_JSON + ']' + NL + '```' +
              '<|close|>message<|sep|><|end_of_msg|>')
_d = R.get("declare") or {}
_bl = _d.get("blocks") or []
check("[21.1] tools 非空 ⇒ 第一条就是官方 tool-declare 块（在历史之前）",
      bool(_bl) and _bl[0] == DECL_BLOCK, repr(_bl[0] if _bl else None)[:400])
check("[21.2] 记 kimi_tool_declare=1",
      (_d.get("diag") or {}).get("kimi_tool_declare") == 1, repr(_d.get("diag")))
check("[21.3] kimi_hist_blocks 只数消息块（不含声明块）",
      (_d.get("diag") or {}).get("kimi_hist_blocks") == 1,
      repr((_d.get("diag") or {}).get("kimi_hist_blocks")))
_d2 = R.get("declare_only") or {}
check("[21.4] 没有历史也照样给声明块（官方在渲染消息前输出）",
      (_d2.get("blocks") or []) == [DECL_BLOCK], repr(_d2.get("blocks"))[:300])

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
