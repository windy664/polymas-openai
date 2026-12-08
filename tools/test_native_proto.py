#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_native_proto.py —— 各家**原生工具调用信封**的离线判据。

⭐⭐ 2026-12-07 用户纠正「怎么一直都是搞错的」：deepseek 的官方信封是
   deepseek-ai/DeepSeek-V4.1-Flash 的 dsml_token = "｜DSML｜"（**全角**，前导空格标签名）；
   以前这里用的是**双竖线**（我们自己教错的）⇒ 判据自己钉错了标准。
⭐ 覆盖 2026-12-07 上线的解析侧兜底：
   DeepSeek DSML / Kimi K3 XTML / GLM-5.x arg_key / Qwen3.8 function-parameter。
⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须能做变异测试（纪律⑧）。
⚠️ 每条形状的依据写在 tools/ts_native_proto_probe.mjs 头部（官方源 / 生产实测），
   不许凭印象改形状。

跑法：python3 tools/test_native_proto.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_native_proto_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_RUN_CODE = "run_code"
WANT_PROBE = "probe_tool"
WANT_COUNT = "count_tool"
WANT_SHELL = "shell"
WANT_DSML_CODE = "const r = 1;" + chr(10) + "return r;"
WANT_DSML_DESC = "读取"
#: XTML <|open|>json 块用例里的 code（与 DSML 用例**不是**同一个值，别复用）
WANT_XTML_JSON_CODE = "const r = 1;"
WANT_XTML_MSG = "hello"
WANT_XTML_N = 42
WANT_GLM_MSG = "hello"
WANT_QWEN_MSG = "hello"
WANT_DRIFT_COMMAND = "date" + chr(10) + "set -u"
WANT_DRIFT_TIMEOUT = 600000
# ⭐ 官方文法正向样本（[13]~[16]）的硬编码期望
WANT_OFFICIAL_STR = 'hello <world> & "quoted"'
WANT_OFFICIAL_N = 42
WANT_OFFICIAL_B = True
WANT_OFFICIAL_NIL = None
WANT_OFFICIAL_OBJ = {"a": 1}
WANT_OFFICIAL_ARR = [1, 2]
WANT_ESCAPE_TOOL = "a&b"
WANT_ESCAPE_KEY = 'k&1"x'
WANT_MULTI_FIRST = "first"
#: 双竖线夹具（DOUBLE_DSML）里的 code 值是 "x"；双竖线另一组（DSML_DOUBLE_FULL）用官方那套 code
WANT_DOUBLE_CODE = "x"
WANT_MULTI_N = 7
WANT_PROSE = "你可以写 <" + "tool_call> 这个标签，或者直接写 <" + "tool_call>run_code 也行。这里只是说明格式。"
#: ⭐ 缺必填参数不再判协议坏 ⇒ 留痕的字符串（硬编码：shell 的必填是 command）
WANT_NOARGS_TRACE = "shell:command"
#: ⭐ 无名闭合标签用例（2026-12-07 opencode 报 read:path Missing key 的原文形态）
WANT_ABBREV_CMD = "date"
WANT_ABBREV_TIMEOUT = 600000
WANT_ABBREV_TRACE = ["2"]
#: ⭐ 无 invoke 行（工具名丢失）用例：命令逐字、timeout 是整数、留痕写的是反推出的工具名
WANT_NOINV_CMD = "git status --porcelain" + chr(10) + "echo ---" + chr(10) + "git rev-parse HEAD"
WANT_NOINV_TIMEOUT = 60
WANT_NOINV_TRACE = ["implicit:shell"]
WANT_NOINV_WORKDIR = "/home/user/Projects/polymas-openai"
WANT_XTML_PLAIN = "<|open|>message role=" + chr(34) + "assistant" + chr(34) + "<|sep|><|open|>response<|sep|>你好<|close|>response<|sep|><|end_of_msg|>"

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
    if not isinstance(s, str):
        return {}
    try:
        d = json.loads(s)
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


print("[1] DeepSeek DSML（⭐ 官方 V4.1 字节：单竖线 + 前导空格）")
n, a = first_call(r["dsml"])
d = args_of(a)
check("1.1 派发 run_code", n == WANT_RUN_CODE, repr(r["dsml"]))
check("1.2 code 逐字等于期望（换行零转义）", d.get("code") == WANT_DSML_CODE, repr(d))
check("1.3 description 逐字等于期望", d.get("description") == WANT_DSML_DESC, repr(d))
check("1.4 记 native_family=dsml", r["dsml"]["diag"].get("native_family") == ["dsml"],
      repr(r["dsml"]["diag"]))

#: ⭐⭐ 官方分隔符 dsml_token = "｜DSML｜"（全角，deepseek-ai/DeepSeek-V4.1-Flash 的
#:   chat_template.jinja + encoding/encoding.py）⇒ **教学**侧照此教。
#: ⚠️⚠️ 2026-12-07 生产实证（trace 原文 16:46:55 / 16:49:25）：上游 deepseek **自己**
#:   就会吐 <｜｜DSML｜｜ …>（双全角）与 <｜｜DSML｜| …>（混合）⇒
#:   解析侧只认官方单竖线 ⇒ 这些调用被**静默丢弃**（tool_calls=0 而 proto_broken=0
#:   ⇒ 用户看不到任何报错，只看到「模型说一半停住了」）。
#:   ⇒ 判据必须把「上游真吐的每种形状」都钉成**必须派发**；
#:   ⛔ 不许再拿「我们教错的形状」当拒收理由（**生产流量优先于教学口径**）。

def dsml_case(key):
    c = r.get(key) or {}
    return c, args_of(c.get("args"))

#: ① 官方全角字节 ⇒ 必须派发（这是修复后的正例）
off, offd = dsml_case("dsml_official")
check("1.5 ✅ 官方全角 ｜DSML｜ 能派发 run_code",
      (off.get("n_calls") or 0) == 1 and off.get("name") == WANT_RUN_CODE,
      repr(off))
check("1.6 ✅ 官方字节的 code 参数逐字等于期望（换行零转义）",
      offd.get("code") == WANT_DSML_CODE, repr(offd))
check("1.7 ✅ 官方字节的 description 参数逐字等于期望",
      offd.get("description") == WANT_DSML_DESC, repr(offd))
check("1.8 ✅ 官方字节记 native_family=dsml",
      (off.get("diag") or {}).get("native_family") == ["dsml"], repr(off))
check("1.9 ✅ 官方字节不许被判 proto_broken", not off.get("proto_broken"), repr(off))

#: ② 半角 |DSML| ⇒ 必须派发（上游偶尔写半角）
half, halfd = dsml_case("dsml_half")
check("1.10 ✅ 半角 |DSML| 能派发 run_code",
      (half.get("n_calls") or 0) == 1 and half.get("name") == WANT_RUN_CODE,
      repr(half))
check("1.11 ✅ 半角字节的 code 参数逐字等于期望",
      halfd.get("code") == WANT_DSML_CODE, repr(halfd))

#: ③ 上游**自己**吐的双全角 ｜｜DSML｜｜（16:46:55 trace 原文）⇒ **必须派发**
dbl, dbld = dsml_case("dsml_double")
check("1.12 ✅ 上游实吐的双全角 ｜｜DSML｜｜ 必须派发 run_code",
      (dbl.get("n_calls") or 0) == 1 and dbl.get("name") == WANT_RUN_CODE,
      repr(dbl))
check("1.13 ✅ 双全角的 code 参数逐字等于期望",
      dbld.get("code") == WANT_DOUBLE_CODE, repr(dbld))
check("1.14 ✅ 双全角不许被判 proto_broken（不许静默丢）", not dbl.get("proto_broken"), repr(dbl))
dbl2, dbl2d = dsml_case("dsml_double_full")
check("1.15 ✅ 双全角（另一组形状）同样必须派发",
      (dbl2.get("n_calls") or 0) == 1 and dbl2d.get("code") == WANT_DSML_CODE
      and dbl2d.get("description") == WANT_DSML_DESC,
      repr(dbl2))

#: ③' 上游实吐的混合分隔符 ｜｜DSML｜|（左双全角、右全+半，16:49:25 trace 原文）⇒ **必须派发**
mbar, mbard = dsml_case("dsml_mixed_bars")
check("1.16 ✅ 混合分隔符 ｜｜DSML｜| 必须派发 run_code",
      (mbar.get("n_calls") or 0) == 1 and mbar.get("name") == WANT_RUN_CODE,
      repr(mbar))
check("1.17 ✅ 混合分隔符的 code 参数逐字等于期望",
      mbard.get("code") == WANT_DSML_CODE, repr(mbard))
check("1.18 ✅ 混合分隔符不许被判 proto_broken（不许静默丢）", not mbar.get("proto_broken"), repr(mbar))

#: ④ ⭐⭐ 生产混合体（<tool name=…> + DSML 参数标签）⇒ 必须能派发（2026-12-07 16:02 实证）
mix, mixd = dsml_case("dsml_mixed")
check("1.19 ✅ 混合体（<tool> + DSML parameter）能派发 run_code",
      (mix.get("n_calls") or 0) == 1 and mix.get("name") == WANT_RUN_CODE,
      repr(mix))
check("1.20 ✅ 混合体的 code 参数逐字等于期望", mixd.get("code") == WANT_DSML_CODE, repr(mixd))
check("1.21 ✅ 混合体的 description 参数逐字等于期望", mixd.get("description") == WANT_DSML_DESC, repr(mixd))

print("[2] Kimi K3 XTML（官方 encoding_k3.py）")
n, a = first_call(r["xtml_str"])
check("2.1 字符串参数：派发 probe_tool", n == WANT_PROBE and args_of(a).get("message") == WANT_XTML_MSG,
      repr(r["xtml_str"]))
n, a = first_call(r["xtml_num"])
check("2.2 type=number 的参数按 JSON 字面量解成数字", n == WANT_COUNT and args_of(a).get("n") == WANT_XTML_N,
      repr(r["xtml_num"]))
n, a = first_call(r["xtml_json"])
d = args_of(a)
check("2.3 <|open|>json 块当参数表", n == WANT_RUN_CODE and d.get("code") == WANT_XTML_JSON_CODE
      and d.get("description") == WANT_DSML_DESC, repr(r["xtml_json"]))
check("2.4 记 native_family=kimi", r["xtml_str"]["diag"].get("native_family") == ["kimi"],
      repr(r["xtml_str"]["diag"]))

print("[3] GLM-5.x（官方 chat_template.jinja）")
n, a = first_call(r["glm"])
check("3.1 arg_key/arg_value 派发 probe_tool", n == WANT_PROBE and args_of(a).get("message") == WANT_GLM_MSG,
      repr(r["glm"]))
check("3.2 记 native_family=glm", r["glm"]["diag"].get("native_family") == ["glm"], repr(r["glm"]["diag"]))

print("[4] Qwen3.8（官方 chat_template.jinja）")
n, a = first_call(r["qwen"])
check("4.1 <function=…>/<parameter=…> 派发 probe_tool",
      n == WANT_PROBE and args_of(a).get("message") == WANT_QWEN_MSG, repr(r["qwen"]))
check("4.2 记 native_family=qwen", r["qwen"]["diag"].get("native_family") == ["qwen"], repr(r["qwen"]["diag"]))

print("[5] 认出来却派发不了 ⇒ 不许静默当正文")
for key, label in (("dsml_trunc", "DSML 截断"), ("xtml_trunc", "XTML 截断"),
                   ("glm_trunc", "GLM 截断"), ("qwen_trunc", "Qwen 截断")):
    x = r[key]
    check("5.1 %s ⇒ proto_broken" % label, x["diag"].get("proto_broken") is True, repr(x["diag"]))
    check("5.2 %s ⇒ proto_shape=native_truncated" % label,
          x["diag"].get("proto_shape") == "native_truncated", repr(x["diag"]))
    check("5.3 %s ⇒ 残片被剥掉、正文为空" % label, (x.get("val") or "").strip() == "", repr(x.get("val")))
for key, label in (("dsml_rejected", "DSML"), ("xtml_rejected", "XTML")):
    x = r[key]
    check("5.4 %s 白名单外 ⇒ name_rejected" % label,
          x["diag"].get("proto_shape") == "name_rejected" and x.get("kind") == "text", repr(x))

print("[6] 不许误伤正文")
check("6.1 正文里提到 <" + "tool_call> ⇒ 原样返回",
      r["prose_toolcall"].get("kind") == "text" and r["prose_toolcall"].get("val") == WANT_PROSE,
      repr(r["prose_toolcall"]))
check("6.2 没有 call 的 XTML（普通回答结构）⇒ 原样返回",
      r["xtml_plain"].get("kind") == "text" and r["xtml_plain"].get("val") == WANT_XTML_PLAIN,
      repr(r["xtml_plain"]))
check("6.3 上面两条都不许记 proto_broken",
      not r["prose_toolcall"]["diag"].get("proto_broken")
      and not r["xtml_plain"]["diag"].get("proto_broken"),
      repr([r["prose_toolcall"]["diag"], r["xtml_plain"]["diag"]]))

print("[7] <tool> 主路径零变化（回归）")
n, a = first_call(r["tool_normal"])
check("7.1 <tool name=…> 照旧派发", n == WANT_PROBE and args_of(a).get("message") == WANT_XTML_MSG,
      repr(r["tool_normal"]))
check("7.2 <tool> 路径不许记 native_family",
      "native_family" not in (r["tool_normal"]["diag"] or {}), repr(r["tool_normal"]["diag"]))

print("[8] 参数标签漂移（kimi-k3.1-pro 生产实证：<argument key=…>）")
n, a = first_call(r["arg_drift"])
d = args_of(a)
check("8.1 派发 shell", n == WANT_SHELL, repr(r["arg_drift"]))
check("8.2 command 逐字等于期望", d.get("command") == WANT_DRIFT_COMMAND, repr(d))
check("8.3 timeout 按 schema 转成整数", d.get("timeout") == WANT_DRIFT_TIMEOUT, repr(d))

print("[10] 上游把分隔符写坏（kimi-k3.1-pro 2026-12-07 00:48:28 实证）")
x = r["xtml_badsep"]
v = x.get("val") or []
check("10.1 坏分隔符 |sep|> / ||sep|> 照样解出 2 个调用",
      x.get("kind") == "calls" and len(v) == 2, repr(x))
if x.get("kind") == "calls" and len(v) == 2:
    check("10.2 第 1 个 probe_tool 的 message 逐字等于期望",
          v[0][0] == WANT_PROBE and args_of(v[0][1]).get("message") == WANT_XTML_MSG, repr(v[0]))
    check("10.3 第 2 个 count_tool 的 n == 42（type=number 仍按 JSON 字面量解）",
          v[1][0] == WANT_COUNT and args_of(v[1][1]).get("n") == WANT_XTML_N, repr(v[1]))
check("10.4 解出来了就不许记 proto_broken", not x["diag"].get("proto_broken"), repr(x["diag"]))

print("[12] 属性值收尾引号被吞（kimi 2026-12-07 00:49:53 / 00:52:22 实证）")
n, a = first_call(r["xtml_badquote"])
check("12.1 照样派发 probe_tool", n == WANT_PROBE, repr(r["xtml_badquote"]))
check("12.2 message 逐字等于期望", args_of(a).get("message") == WANT_XTML_MSG, repr(a))
check("12.3 不许记 proto_broken", not r["xtml_badquote"]["diag"].get("proto_broken"),
      repr(r["xtml_badquote"]["diag"]))
n2, a2 = first_call(r["xtml_badboth"])
check("12.4 引号被吞 + ||sep|> 同时出现 ⇒ 照样解出 n == 42",
      n2 == WANT_COUNT and args_of(a2).get("n") == WANT_XTML_N, repr(r["xtml_badboth"]))

print("[11] 参数取不到 / 必填缺失 ⇒ 拒绝派发（不许把空参数丢给客户端）")
x = r["xtml_arglost"]
check("11.1 声明了 argument 却一个都没解析出来 ⇒ 不派发", x.get("kind") != "calls", repr(x))
check("11.2 记 proto_broken + proto_shape=native_bad_args",
      x["diag"].get("proto_broken") is True
      and x["diag"].get("proto_shape") == "native_bad_args", repr(x["diag"]))
x = r["xtml_noargs"]
#: ⭐⭐ 2026-12-07 生产事故 50113：调用块**形状完整**、只缺必填参数，旧逻辑判协议坏
#:   ⇒ stream.ts 映射成 502「truncated; not executed」，整条对话不可用。
#:   ⇒ 现在：照派 + 留痕；「派出的调用缺必填」由 usable.ts::unusableCalls + retry.ts 收口。
check("11.3 必填参数整个缺失 ⇒ 照派（形状完整，不许判协议坏）",
      x.get("kind") == "calls" and x.get("n_calls") == 1, repr(x))
check("11.4 不记 proto_broken，改为留痕 native_missing_required == [%r]" % WANT_NOARGS_TRACE,
      not x["diag"].get("proto_broken")
      and (x["diag"].get("native_missing_required") or []) == [WANT_NOARGS_TRACE],
      repr(x["diag"]))

print("[13] 官方文法正向生成：六种 type（依据 encoding_k3.py 的 _xtml_type / _xtml_value）")
x = r["official_types"]
v = x.get("val") or []
check("13.1 派发 types_tool（1 个调用）", x.get("kind") == "calls" and len(v) == 1, repr(x))
if x.get("kind") == "calls" and len(v) == 1:
    d = args_of(v[0][1])
    check("13.2 string 值原样（官方不转义，含 < 与引号）", d.get("s") == WANT_OFFICIAL_STR, repr(d.get("s")))
    check("13.3 number → 整数 42", d.get("n") == WANT_OFFICIAL_N and isinstance(d.get("n"), int),
          repr(d.get("n")))
    check("13.4 boolean → True", d.get("b") is WANT_OFFICIAL_B, repr(d.get("b")))
    check("13.5 null → None", d.get("nil") is WANT_OFFICIAL_NIL, repr(d.get("nil")))
    check("13.6 object → dict", d.get("o") == WANT_OFFICIAL_OBJ, repr(d.get("o")))
    check("13.7 array → list", d.get("arr") == WANT_OFFICIAL_ARR, repr(d.get("arr")))
check("13.8 不许记 proto_broken", not x["diag"].get("proto_broken"), repr(x["diag"]))

print("[14] 属性值转义（& → &amp;，\" → &quot;）必须还原")
x = r["official_escape"]
v = x.get("val") or []
check("14.1 工具名里的 & 还原", x.get("kind") == "calls" and len(v) == 1 and v[0][0] == WANT_ESCAPE_TOOL,
      repr(x))
if x.get("kind") == "calls" and len(v) == 1:
    d = args_of(v[0][1])
    check("14.2 参数名里的 & 与 \" 还原", list(d.keys()) == [WANT_ESCAPE_KEY], repr(d))
# ⭐ 独立用例：工具名正常 ⇒ 只验参数名的转义还原（不被 14.1 的拒派遮住）
xk = r["official_escape_key"]
vk = xk.get("val") or []
check("14.3 工具名正常时，参数名里的 & 与 \" 照样还原",
      xk.get("kind") == "calls" and len(vk) == 1 and vk[0][0] == "types_tool"
      and list(args_of(vk[0][1]).keys()) == [WANT_ESCAPE_KEY], repr(xk))

print("[15] 整块 <json type=\"object\"> 当参数表（官方：参数不是合法 JSON 对象时走 raw 块）")
n, a = first_call(r["official_json"])
d = args_of(a)
check("15.1 派发 run_code 且 code/description 逐字等于期望",
      n == WANT_RUN_CODE and d.get("code") == WANT_XTML_JSON_CODE
      and d.get("description") == WANT_DSML_DESC, repr(r["official_json"]))

print("[16] 多个调用：index 从 1 枚举，顺序保持")
x = r["official_multi"]
v = x.get("val") or []
check("16.1 两个调用按顺序派发",
      x.get("kind") == "calls" and len(v) == 2
      and v[0][0] == WANT_PROBE and v[1][0] == WANT_COUNT, repr(x))
if len(v) == 2:
    check("16.2 各自参数正确",
          args_of(v[0][1]).get("message") == WANT_MULTI_FIRST
          and args_of(v[1][1]).get("n") == WANT_MULTI_N, repr(v))

print("[17] 属性引号写成**弯引号**（2026-12-07 协议转换冒烟 · 真上游 deepseek-v4.1-flash）")
#: ⭐ 冒烟原文：上游吐的是 name=“message” string=“true”（弯引号 U+201C/U+201D）。
#:   旧解析把 “message” 整串当参数名 ⇒ 派出的调用参数键带引号 ⇒ 不合 schema
#:   （冒烟实测 args='{"“message”": "hello"}'）。⇒ 解析侧必须剥掉首尾弯引号。
x = r["dsml_curly"]
n, a = first_call(x)
check("17.1 弯引号属性照样派发 probe_tool", n == WANT_PROBE, repr(x))
check("17.2 参数表逐字等于 {'message': 'hello'}（键名不许带弯引号）",
      args_of(a) == {"message": "hello"}, repr(a))
check("17.3 不许记 proto_broken", not x["diag"].get("proto_broken"), repr(x["diag"]))

print("[18] 参数结束标记**省掉标签名**（`</｜DSML｜>`；2026-12-07 opencode 报 read:path Missing key 的原文形态）")
#: ⭐ trace 原文（20:40:55 / 20:53:59）：上游吐
#:   `<｜DSML｜ parameter name="path" string="true">/…</｜DSML｜>` 紧跟 `</｜DSML｜ invoke>`
#:   ⇒ 无名结束标记被旧正则整条忽略 ⇒ 参数丢失、块却判完整 ⇒ 网关派 arguments:{}
#:   ⇒ 客户端校验失败（read: path Missing key）。期望值硬编码，见上方 WANT_ABBREV_*。
x = r["dsml_abbrev"]
n, a = first_call(x)
d = args_of(a)
check("18.1 无名闭合标签照样派发 shell", n == WANT_SHELL, repr(x))
check("18.2 第一个参数（command）逐字等于期望", d.get("command") == WANT_ABBREV_CMD, repr(d))
check("18.3 第二个参数（timeout）按整数解，不是字符串", d.get("timeout") == WANT_ABBREV_TIMEOUT, repr(d))
check("18.4 参数表不许是空对象（这就是 opencode 报 Missing key 的直接原因）", d != {}, repr(a))
check("18.5 不许被判 proto_broken", not x["diag"].get("proto_broken"), repr(x["diag"]))
check("18.6 容忍残缺要留痕 native_abbrev_close", x["diag"].get("native_abbrev_close") == WANT_ABBREV_TRACE, repr(x["diag"]))

print("[19] 上游把 invoke 整行丢掉（参数裸挂在 calls 下；trace 20:49:58 原文形态）")
#: ⭐ 原文里没有 `<｜DSML｜ invoke name="shell">` ⇒ 工具名彻底缺失。
#:   期望：按 schema 唯一匹配反推（command/workdir/timeout 恰好只有 shell 全接受），
#:   且必须留痕；匹配不唯一或不命中时**不许猜**。
x = r["dsml_noinv"]
n, a = first_call(x)
d = args_of(a)
check("19.1 唯一匹配 ⇒ 反推出 shell 并派发", n == WANT_SHELL, repr(x))
check("19.2 command 逐字等于期望（换行零转义）", d.get("command") == WANT_NOINV_CMD, repr(d))
check("19.3 workdir 逐字等于期望", d.get("workdir") == WANT_NOINV_WORKDIR, repr(d))
check("19.4 timeout 按整数解，不是字符串", d.get("timeout") == WANT_NOINV_TIMEOUT, repr(d))
check("19.5 必须留痕 native_name_inferred", x["diag"].get("native_name_inferred") == WANT_NOINV_TRACE, repr(x["diag"]))
y = r["dsml_noinv_bad"]
check("19.6 键名不属任何工具 ⇒ 不猜、不派调用", y.get("kind") == "text" and y["n_calls"] == 0, repr(y))
check("19.7 不猜也要留痕 native_name_ambiguous", bool(y["diag"].get("native_name_ambiguous")), repr(y["diag"]))

print("[9] 入站历史清洗（只吞 assistant 残片，正文不动）")
check("9.1 XTML 残片被吞掉", r["strip_xtml"]["n"] >= 1 and r["strip_xtml"]["out"].strip() == "",
      repr(r["strip_xtml"]))
check("9.2 普通 XTML 回答原样", r["strip_plain"]["n"] == 0 and r["strip_plain"]["same"] is True,
      repr(r["strip_plain"]))
check("9.3 正文提到标签原样", r["strip_prose"]["n"] == 0 and r["strip_prose"]["same"] is True,
      repr(r["strip_prose"]))

print("[22] 丢掉 ｜DSML｜ 前缀的裸标签 + 与 <tool> 混用（2026-12-08 trace 08:58:12）")
#: ⭐ 原文：<tool name="shell"><parameter …></tool> 紧跟 <invoke name="websearch"><parameter …></invoke>
#:   旧逻辑只认前缀形态 ⇒ 第二个 invoke **静默丢弃**，残片漏进正文。
#:   期望：两个调用都要派出，且正文不许残留闭合标签。
WANT_BARE_NAMES = ["shell", "probe_tool"]
WANT_BARE_CMD = "date"
WANT_BARE_WORKDIR = "/tmp"
WANT_BARE_MSG = "hello"
x = r["dsml_bare"]
v = x.get("val") or []
names = [c[0] for c in v] if isinstance(v, list) else []
check("[22.1] 两个调用都派出（裸 invoke 不许静默丢）", names == WANT_BARE_NAMES, repr(names))
_a0 = args_of(v[0][1]) if len(v) > 0 else {}
_a1 = args_of(v[1][1]) if len(v) > 1 else {}
check("[22.2] 第一个（shell）参数逐字正确",
      _a0.get("command") == WANT_BARE_CMD and _a0.get("workdir") == WANT_BARE_WORKDIR, repr(_a0))
check("[22.3] 第二个（probe_tool）参数逐字正确", _a1.get("message") == WANT_BARE_MSG, repr(_a1))
check("[22.4] 不许判 proto_broken", not x["diag"].get("proto_broken"), repr(x["diag"].get("proto_broken")))
_txt = x["diag"].get("answer_text") or ""
check("[22.5] 正文里不许残留 </parameter> / </invoke>（用户可见结果）",
      "</parameter>" not in _txt and "</invoke>" not in _txt, repr(_txt[:200]))

print("[23] traceTagOf：病态输出（通篇没有 >）也必须认得出调用意图")
#: 2026-12-08 生产实证：属性重复几百次、通篇没有 > 的输出，
#:   旧实现要求 > 才认 => 有意图却完全静默（当正文回给用户）。
WANT_TRACE_NO_GT = "argument"
WANT_TRACE_CLOSED = "arg"
WANT_TRACE_PROSE = ""
_t = r.get("trace") or {}
check("[23.1] 病态无 > 样本 => 认出调用意图", _t.get("no_gt") == WANT_TRACE_NO_GT, repr(_t.get("no_gt")))
check("[23.2] 即使末尾有水印 <br/> 也一致", _t.get("no_gt_with_watermark") == WANT_TRACE_NO_GT,
      repr(_t.get("no_gt_with_watermark")))
check("[23.3] 正常闭合样本 => 认出", _t.get("closed_normal") == WANT_TRACE_CLOSED, repr(_t.get("closed_normal")))
check("[23.4] 正文里只是提到 => 不误判", _t.get("plain_prose") == WANT_TRACE_PROSE,
      repr(_t.get("plain_prose")))
print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
