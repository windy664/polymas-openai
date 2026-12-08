#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_family_prompt.py —— 协议「看模型下菜」的离线判据。

⭐ 覆盖 2026-12-07 上线的家族映射 + 按家族教原生信封：
   · 家族映射**只认有官方依据的型号**（qwen3.7 / Doubao / glm-4.5 / kimi-k2 必须落回 <tool>）；
   · 每个家族教的骨架必须是**它自己的原生信封**，且不许混进 <tool name=…>；
   · 没依据的家族必须逐字退回 <tool> 骨架。
⭐ 2026-12-07 用户拍板回滚：**kimi 不再教 XTML**（见 [5]）—— 教学侧退回 <tool>；
   映射 familyOf 仍是 "kimi"（解析侧四家全认，不受影响）。
⚠️ 期望值全部硬编码在本文件（纪律①）；形状依据写在 src/prompt/family.ts 头部。

⭐⭐ 2026-12-07 用户纠正「怎么一直都是搞错的」：deepseek 的形状**以前只查了 "DSML" 子串**
   ⇒ 双竖线 ‖ 的错法也能过这条判据 ⇒ 判据自己漏了错。
   现在 [6] 用**官方字节**钉死（deepseek-ai/DeepSeek-V4.1-Flash 的 chat_template.jinja
   + encoding/encoding.py：dsml_token="｜DSML｜"、标签名带前导空格 " calls"/" invoke"/" parameter"）。
   ⇒ 双竖线写法现在**必红**。

跑法：python3 tools/test_family_prompt.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_family_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_MAPPING = {
    "deepseek-v4.1-flash": "deepseek",
    "kimi-k3.1-pro": "kimi",
    "kimi-k2-0905": "",          # ⛔ K2 那套 special token 在 k3 上不存在 ⇒ 不许教
    "glm-5.3": "glm",
    "glm-5.2": "glm",
    "glm-5.3-flash": "glm",
    "glm-4.5": "",               # ⛔ 生产没有 GLM-4.5；依据只覆盖 GLM-5.x
    "qwen3.8-max": "qwen",
    "qwen3.8-flash": "qwen",
    "qwen3.7-max": "",           # ⛔ 没有官方开源仓库 ⇒ 不许教
    "qwen3.7-flash": "",
    "Doubao-Seed-2.1-pro": "",   # ⛔ 没有开源权重 ⇒ 不许教
    "doubao-seed-evolving": "",
    "": "",
}
#: 每个家族骨架里**必须**出现的标记（kimi 已回滚教学 ⇒ 不在这里，见 [5]）
WANT_MARK = {
    "deepseek": ["｜DSML｜ calls>", "｜DSML｜ invoke name=", "｜DSML｜ parameter name=", 'string="true"'],
    #: ⚠️ 加示例级组合：说明行里也有 <arg_key>，只查孤立标记会逃逸（同上）
    "glm": ["<" + "tool_call>", "<arg_key>", "<arg_value>", "</" + "tool_call>",
            "<arg_key>number</arg_key><arg_value>5</arg_value>"],
    "qwen": ["<" + "tool_call>", "<function=", "<parameter=", "</function>"],
}
#: [4] 公共约束要覆盖的全部家族（含已回滚的 kimi 与默认）
ALL_FAMS = list(WANT_MARK) + ["kimi", ""]
WANT_TOOL_TAG = '<tool name='
WANT_COMMON = ["不用转义", "直接写回答正文"]
#: 缺省(off)时 kimi 提示词里**绝不许**出现的原生标记
KIMI_FORBIDDEN = ["<|open|>", "<|sep|>", "<|close|>"]
#: 开关 on 时骨架/提示词里**必须**出现的官方 XTML 标记（encoding_k3.py 的文法）
#: ⚠️ 用示例行的**组合**做断言：说明行里也出现 type="string"，
#:   只查孤立标记的话「把示例的类型改坏」会逃逸（2026-12-07 变异测试抓到）。
KIMI_ON_MARKS = ["<|open|>tools<|sep|>", '<|open|>call tool="probe_tool" index="1"',
                 '<|open|>argument key="number" type="string"<|sep|>5',
                 "<|close|>call<|sep|>", "<|close|>tools<|sep|>"]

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

print("[1] 家族映射：只认有官方依据的型号")
got = r["mapping"]
for model, want in WANT_MAPPING.items():
    check("1.1 %r → %r" % (model, want), got.get(model) == want,
          "实际 %r" % (got.get(model),))
check("1.2 映射表没有多余/缺失的键", set(got) == set(WANT_MAPPING),
      "实际 %r" % (sorted(got),))

print("[2] 各家族教的是它自己的原生信封")
for fam, marks in WANT_MARK.items():
    sk = r["skeletons"].get(fam) or ""
    for mk in marks:
        check("2.1 %s 骨架含 %r" % (fam, mk), mk in sk, repr(sk[:160]))
    check("2.2 %s 骨架里不许混进 <tool name=…>" % fam, WANT_TOOL_TAG not in sk,
          repr(sk[:160]))

print("[6] ⭐ deepseek 骨架必须是官方 V4.1 字节（钉死单竖线 + 前导空格）")
#: 依据：deepseek-ai/DeepSeek-V4.1-Flash/chat_template.jinja + encoding/encoding.py
#:   dsml_token = "｜DSML｜"        ← 单竖线
#:   tool_calls_block_name = " calls"  / " invoke" / " parameter"  ← 带前导空格
#:   参数模板：'<｜DSML｜ parameter name="{key}" string="{is_str}">{value}</｜DSML｜ parameter>'
DSML_TOKEN = "｜DSML｜"
ds_sk = r["skeletons"].get("deepseek") or ""
check("6.1 骨架含官方块首 <｜DSML｜ calls>", ("<" + DSML_TOKEN + " calls>") in ds_sk,
      repr(ds_sk[:200]))
check("6.2 骨架含官方调用 <｜DSML｜ invoke name=", ("<" + DSML_TOKEN + " invoke name=") in ds_sk,
      repr(ds_sk[:200]))
check("6.3 骨架含官方参数 <｜DSML｜ parameter name=", ("<" + DSML_TOKEN + " parameter name=") in ds_sk,
      repr(ds_sk[:200]))
check("6.4 骨架含官方收尾 </｜DSML｜ invoke>", ("</" + DSML_TOKEN + " invoke>") in ds_sk,
      repr(ds_sk[:200]))
#: ⛔ 双竖线是我们**教错过**的写法（生产反推 ≠ 官方）⇒ 现在必须判它不在
DOUBLE_PIPE = "｜｜DSML｜｜"
check("6.5 骨架里不许有双竖线写法 ‖DSML‖（教错过的）", DOUBLE_PIPE not in ds_sk,
      repr(ds_sk[:200]))
#: ⛔ 也钉住官方标签名的前导空格（V4.1 相对 V4 的关键差别）
check("6.6 官方标签名带前导空格（V4.1 的 calls/invoke/parameter）",
      ("<" + DSML_TOKEN + " calls>") in ds_sk and ("<" + DSML_TOKEN + " invoke ") in ds_sk
      and ("<" + DSML_TOKEN + " parameter ") in ds_sk,
      repr(ds_sk[:200]))

print("[3] 没依据的家族逐字退回 <tool> 骨架")
check("3.1 familySkeleton(\"\") 返回 null", r["skeletons"].get("") is None,
      repr(r["skeletons"].get("")))
check("3.2 默认提示词含 <tool name=", WANT_TOOL_TAG in (r["instructions"].get("") or ""),
      repr((r["instructions"].get("") or "")[:160]))
for fam in WANT_MARK:
    ins = r["instructions"].get(fam) or ""
    check("3.3 %s 的完整提示词里没有 <tool name=…" % fam, WANT_TOOL_TAG not in ins,
          repr(ins[:160]))

print("[4] 公共约束不许丢")
for fam in ALL_FAMS:
    ins = r["instructions"].get(fam) or ""
    for common in WANT_COMMON:
        check("4.1 %s 提示词含 %r" % (fam or "(默认)", common), common in ins,
              repr(ins[:160]))

print("[5] kimi 输出教学由开关 POLYMAS_KIMI_XTML_TEACH 控制（缺省 off）")
#: ⭐ 2026-12-07 用户纠正「教原生、收的时候归一」：解析端已容忍三种写残
#:   （< 可省 / 竖线 1~2 根 / 属性收尾引号可缺），写残不等于丢调用
#:   ⇒ 教学不再永久回滚，改成开关；缺省必须逐字不变。
check("5.1 缺省 ⇒ familySkeleton(\"kimi\") 返回 null", r["skeletons"].get("kimi") is None,
      repr(r["skeletons"].get("kimi")))
kimi_ins = r["instructions"].get("kimi") or ""
check("5.2 缺省 ⇒ kimi 提示词含 <tool name=", WANT_TOOL_TAG in kimi_ins,
      repr(kimi_ins[:200]))
for bad in KIMI_FORBIDDEN:
    check("5.3 缺省 ⇒ kimi 提示词里没有 %r" % bad, bad not in kimi_ins,
          repr(kimi_ins[:200]))
sk_on = (r.get("skeletons_on") or {}).get("kimi")
check("5.4 开关 on ⇒ 骨架是官方 XTML（tools/call/argument 全在）",
      sk_on is not None and all(m in sk_on for m in KIMI_ON_MARKS), repr(sk_on)[:300])
ins_on = (r.get("instructions_on") or {}).get("kimi") or ""
check("5.5 开关 on ⇒ 提示词含官方 XTML，且不再教 <tool name=",
      all(m in ins_on for m in KIMI_ON_MARKS) and WANT_TOOL_TAG not in ins_on,
      repr(ins_on[:300]))

print("[6] 工具描述/参数 schema 压缩开关（2026-12-08 用户要求不压缩）")
#: ⭐ 压缩臂：compressAll 会丢 description 里的列表体（filter list_body），
#:   compactParams 只留「类型|描述」⇒ enum / 属性级 description 全丢。
#:   不压缩臂：原始 description 与 JSON Schema 逐字进 prompt。
rc = r.get("raw_compressed") or ""
rf = r.get("raw_full") or ""
# ⚠️ 2026-12-08 CI 抓到：预算 2000 够大时 compressAll 不会**丢**列表项，
#   而是把列表**压平**成句号分隔（"步骤一甲. 步骤二乙."）。判据要打在结构上。
check("6.1 压缩臂：列表结构被压平（不再有换行 + 短横线前缀）", chr(10) + "- 步骤八辛" not in rc, repr(rc[-160:]))
check("6.2 不压缩臂：列表体逐字保留", "- 步骤八辛" in rf, repr(rf[-200:]))
check("6.3 不压缩臂：属性级 description 完整（含尾部标记）",
      "PARAM_DESC_" in rf and "_TAIL" in rf, repr(rf[:0]) + str(len(rf)))
check("6.4 不压缩臂：enum 进 prompt（原始 schema 不是「类型|描述」）", '"enum"' in rf, repr(rf[:200]))
check("6.5 压缩臂：enum 不在（证明两臂真的有差别）", '"enum"' not in rc, repr(rc[:200]))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
