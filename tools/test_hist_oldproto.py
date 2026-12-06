#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_hist_oldproto.py —— 入站清洗「旧协议外壳」的离线判据（不打上游、不碰 8402）。

⭐ 2026-12-06 用户要求：下游 opencode 传给网关的**旧协议**东西，直接吞掉；
   但**不要误伤普通 JSON**。

⭐ 规则（与 src/prompt/oldproto.ts 一一对应；期望值全部硬编码在本文件 —— 纪律①）：
   吞：① ```tool_json 围栏（body 是协议形状：dict 含 action / tool；解不出则须含 "action"）
       ② ```tool:<名字> 围栏（body 解出 dict 或为空）
       ③ <function=名字>…</function> 标签式（顺带清掉空壳 <tool_call>）
       ④ 未闭合的 ```tool_json（后面没有合法闭合围栏且 body 含 "action"）
   不吞：裸 JSON、```json 围栏、其它围栏、纯文本提到 tool_json、
        body 里含任何围栏行（否则会把后面的普通 JSON 围栏一起吃掉）

⚠️ 判据必须做过变异测试（纪律⑧）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_oldproto_probe.mjs")

NL = chr(10)
CR = chr(13)
TICK3 = chr(96) * 3

# ── 硬编码输入与期望（纪律①：不引用被测对象的任何常量）──
OLD_BODY = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}}'
OLD_BODY2 = '{"action": "tool_call", "tool": "grep", "arguments": {"pattern": "x"}}'
FENCE = TICK3 + "tool_json" + NL + OLD_BODY + NL + TICK3
FENCE2 = TICK3 + "tool_json" + NL + OLD_BODY2 + NL + TICK3
PLAIN_JSON_FENCE = TICK3 + "json" + NL + OLD_BODY + NL + TICK3
ORDINARY_JSON = '{"status": "ok", "action": "created", "data": [1, 2, 3]}'
CALL_ARGS = json.dumps({"path": "/a.txt", "content": "A" * 50}, separators=(",", ":"))
IMAGE_URL = "http://x/y.png"

CASES = []


def case(name, text, exp_out, exp_n, contains=(), absent=()):
    CASES.append({
        "name": name, "text": text, "exp_out": exp_out, "exp_n": exp_n,
        "contains": list(contains), "absent": list(absent),
    })


# ── 该吞的 ──
case("old_fence",
     "前言" + NL + FENCE + NL + "后记",
     "前言" + NL + NL + "后记", 1,
     contains=["前言", "后记"], absent=["tool_json", "action"])

case("two_old_fences",
     "A" + NL + FENCE + NL + "B" + NL + FENCE2 + NL + "C",
     "A" + NL + NL + "B" + NL + NL + "C", 2,
     contains=["A", "B", "C"], absent=["tool_json"])

case("tool_name_fence",
     "X" + NL + TICK3 + "tool:shell" + NL + '{"command": "ls"}' + NL + TICK3 + NL + "Y",
     "X" + NL + NL + "Y", 1,
     contains=["X", "Y"], absent=["tool:shell"])

case("xml_function",
     "P" + NL + "<tool_call>" + NL + "<function=read>" + NL +
     "<parameter=path>a.txt</parameter>" + NL + "</function>" + NL + "</tool_call>" + NL + "Q",
     None, 1,
     contains=["P", "Q"], absent=["<function=", "tool_call", "parameter"])

case("unclosed_old",
     "前言" + NL + TICK3 + "tool_json" + NL + '{"action": "tool_call", "tool": "shell", "argum',
     "前言" + NL, 1,
     contains=["前言"], absent=["tool_json"])

case("upper_tool_json",
     "头" + NL + TICK3 + "TOOL_JSON" + NL + OLD_BODY + NL + TICK3 + NL + "尾",
     "头" + NL + NL + "尾", 1,
     contains=["头", "尾"], absent=["TOOL_JSON"])

case("crlf_fence",
     "头" + CR + NL + TICK3 + "tool_json" + CR + NL + OLD_BODY + CR + NL + TICK3 + CR + NL + "尾",
     "头" + CR + NL + NL + "尾", 1,
     contains=["头", "尾"], absent=["tool_json"])

# ── ⛔ 不许误伤（用户硬要求）──
case("plain_json_fence", PLAIN_JSON_FENCE, PLAIN_JSON_FENCE, 0,
     contains=[OLD_BODY], absent=[])

case("bare_json", OLD_BODY, OLD_BODY, 0, contains=[OLD_BODY], absent=[])

case("ordinary_tool_output_json", ORDINARY_JSON, ORDINARY_JSON, 0,
     contains=[ORDINARY_JSON], absent=[])

case("tool_json_fence_plain_body",
     TICK3 + "tool_json" + NL + '{"foo": 1}' + NL + TICK3,
     TICK3 + "tool_json" + NL + '{"foo": 1}' + NL + TICK3, 0,
     contains=['{"foo": 1}'], absent=[])

case("tool_json_fence_array_body",
     TICK3 + "tool_json" + NL + "[1, 2, 3]" + NL + TICK3,
     TICK3 + "tool_json" + NL + "[1, 2, 3]" + NL + TICK3, 0,
     contains=["[1, 2, 3]"], absent=[])

case("mention_only",
     "我们以前用 tool_json 这个围栏，现在不用了",
     "我们以前用 tool_json 这个围栏，现在不用了", 0,
     contains=["tool_json"], absent=[])

case("unclosed_no_action",
     "前言" + NL + TICK3 + "tool_json" + NL + '{"foo": 1',
     "前言" + NL + TICK3 + "tool_json" + NL + '{"foo": 1', 0,
     contains=["tool_json"], absent=[])

case("tool_name_fence_non_json",
     TICK3 + "tool:shell" + NL + "这不是 JSON" + NL + TICK3,
     TICK3 + "tool:shell" + NL + "这不是 JSON" + NL + TICK3, 0,
     contains=["这不是 JSON"], absent=[])

case("mixed_keep_json_fence",
     "头" + NL + FENCE + NL + "中" + NL + TICK3 + "json" + NL + '{"action": 1}' + NL + TICK3 + NL + "尾",
     "头" + NL + NL + "中" + NL + TICK3 + "json" + NL + '{"action": 1}' + NL + TICK3 + NL + "尾", 1,
     contains=['{"action": 1}', "中", "尾"], absent=["tool_json"])

# ⭐ 2026-12-06 写判据时抓到的真漏洞：非贪婪匹配会把后面的 ```json 围栏一起吃掉
case("fence_then_json_fence",
     TICK3 + "tool_json" + NL + OLD_BODY + NL + TICK3 + "json" + NL + '{"a": 1}' + NL + TICK3,
     TICK3 + "tool_json" + NL + OLD_BODY + NL + TICK3 + "json" + NL + '{"a": 1}' + NL + TICK3, 0,
     contains=['{"a": 1}'], absent=[])

case("empty", "", "", 0, contains=[], absent=[])

# ── 消息级（判据打在产物上）──
MSGS = [
    {"role": "user", "content": "Q1"},
    {"role": "assistant", "content": "旧块在这里" + NL + FENCE},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "read", "arguments": CALL_ARGS}}]},
    {"role": "tool", "tool_call_id": "c1", "content": ORDINARY_JSON},
    {"role": "user", "content": [
        {"type": "text", "text": "多模态" + NL + FENCE2},
        {"type": "image_url", "image_url": {"url": IMAGE_URL}}]},
    {"role": "user", "content": "当前任务"},
]
QUEST = "当前任务"

FAILED = []


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:200])
    if not cond:
        FAILED.append(name)


def run_probe():
    spec = {
        "texts": [{"name": c["name"], "text": c["text"]} for c in CASES],
        "messages": MSGS,
        "tools": [],
        "quest": QUEST,
    }
    fd, path = tempfile.mkstemp(prefix="oldproto_spec_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(spec, f, ensure_ascii=False)
    try:
        p = subprocess.run(["node", PROBE, path], capture_output=True, cwd=REPO, timeout=120)
    finally:
        os.unlink(path)
    if p.returncode != 0:
        print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
        sys.exit(3)
    return json.loads(p.stdout.decode("utf-8", "replace"))


res = run_probe()
got = {r["name"]: r for r in res["texts"]}

print("[1] 该吞的旧协议外壳")
for c in CASES:
    if c["exp_n"] <= 0:
        continue
    r = got.get(c["name"])
    if r is None:
        check("1.%s 有结果" % c["name"], False, "探针没回这条")
        continue
    check("1.%s 吞掉块数 = %d" % (c["name"], c["exp_n"]), r["n"] == c["exp_n"],
          "实得 n=%s" % r["n"])
    if c["exp_out"] is not None:
        check("1.%s 输出逐字等于期望" % c["name"], r["out"] == c["exp_out"],
              "实得=%r" % r["out"][:120])
    for s in c["contains"]:
        check("1.%s 保留 %r" % (c["name"], s[:20]), s in r["out"])
    for s in c["absent"]:
        check("1.%s 不含 %r" % (c["name"], s[:20]), s not in r["out"],
              "实得=%r" % r["out"][:120])

print("[2] ⛔ 不许误伤普通 JSON / 其它内容")
for c in CASES:
    if c["exp_n"] != 0:
        continue
    r = got.get(c["name"])
    if r is None:
        check("2.%s 有结果" % c["name"], False, "探针没回这条")
        continue
    check("2.%s 一块都没吞（n=0）" % c["name"], r["n"] == 0, "实得 n=%s" % r["n"])
    check("2.%s 逐字原样" % c["name"], r["out"] == c["text"],
          "实得=%r" % r["out"][:120])

print("[3] 消息级：不原地改 + 只换 content + 计数留痕")
m = res["msgs"]
# ⚠️ 探针回吐的是 pyDumps 的 JSON 文本（引号被转义、紧凑参数会被重新格式化）
#    ⇒ 必须先 json.loads 再按字段比，不能拿原文子串去比（第一版就是这么写错的）
before_msgs = json.loads(m["before"])
after_msgs = json.loads(m["after"])
cleaned_msgs = json.loads(m["cleaned"])
check("3.1 吞掉 2 块（assistant 正文 + 多模态 text 段）", m["n"] == 2, "实得 n=%s" % m["n"])
check("3.2 原始消息**没被原地改**（入站留证仍能看原文）", m["before"] == m["after"])
check("3.3 原始消息里旧外壳还在",
      "tool_json" in json.dumps(before_msgs, ensure_ascii=False))
check("3.4 清洗后没有旧外壳",
      "tool_json" not in json.dumps(cleaned_msgs, ensure_ascii=False))
check("3.5 普通 JSON 工具结果逐字保留", cleaned_msgs[3]["content"] == ORDINARY_JSON,
      repr(cleaned_msgs[3]["content"])[:120])
check("3.6 opencode 原生 tool_calls 参数逐字保留",
      cleaned_msgs[2]["tool_calls"][0]["function"]["arguments"] == CALL_ARGS,
      repr(cleaned_msgs[2]["tool_calls"][0]["function"]["arguments"])[:120])
check("3.7 多模态非 text 段保留",
      cleaned_msgs[4]["content"][1]["image_url"]["url"] == IMAGE_URL)
check("3.8 最后一条 user（当前任务）保留", cleaned_msgs[5]["content"] == QUEST)
check("3.9 有改动 ⇒ 返回新数组（不是同一个）", m["sameArray"] is False)
check("3.10 清洗后消息条数不变", len(cleaned_msgs) == len(MSGS))

print("[4] ⭐ 判据打在产物上：清洗后的 agent 提问")
agent = res["agent"] or ""
check("4.1 提问里没有旧外壳", "tool_json" not in agent, agent[:160])
check("4.2 提问里普通 JSON 工具结果还在", ORDINARY_JSON in agent)
check("4.3 提问里原生 tool_calls 参数还在", CALL_ARGS in agent)
check("4.4 提问里有当前任务", QUEST in agent)

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
