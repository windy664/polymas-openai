#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_plan_ask_hint.py —— POLYMAS_PLAN_ASK_HINT + 参数上限 400 的离线判据（不触网）。

⭐ 为什么（2026-12-05 用户实测反馈「没规划性、不发问卷」）：
   · 生产 trace 85 条答复 / 68 次工具调用：shell 59、todowrite 7、read 2、**question 0**；
   · opencode 的 system 42581 字里 todo 出现 **0 次**；
   · 而网关自己的协议里写着「不要反问」⇒ 与 question 工具直接矛盾；
   · 参数 schema 上限 200 把 question/edit/subagent 的 required 切在半路。
   ⇒ 开关开：去掉「不要反问」+ 加两条触发条件（3 步以上先 todowrite；该问就 question）；
     参数上限 200 → 400（整块只多 92 字）。

⚠️ 期望值全部硬编码（纪律①）；基线文件是**补丁前**模块的输出（冻结常量）。
跑法：python3 tools/test_plan_ask_hint.py
"""
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②

import polymas_agent as A  # noqa: E402
from fixtures.tool_manifests import opencode_tools  # noqa: E402

FAILED: list[str] = []
ENVS = ("POLYMAS_PLAN_ASK_HINT", "POLYMAS_PLAIN_FINAL", "POLYMAS_TOOL_WORDING",
        "POLYMAS_TOOL_ORDER", "POLYMAS_AGENT_SOFT_PROTOCOL", "POLYMAS_TOOL_FENCE",
        "POLYMAS_TOOL_BLOCK_AT", "POLYMAS_AGENT_TOOL_HINT", "POLYMAS_DESC_COMPRESS",
        "POLYMAS_BRACKET_COMPLETE", "POLYMAS_QUEST_REAL_USER",
        "POLYMAS_AGENT_EXTRA_PROMPT", "POLYMAS_MAX_PARAMS_CHARS")
DEFAULT_LIMIT = 400
OLD_LIMIT = 200
Q = chr(34)


def setenv(**kw):
    for k in ENVS:
        os.environ.pop(k, None)
    for k, v in kw.items():
        os.environ[k] = v
    A.MAX_PARAMS_CHARS = DEFAULT_LIMIT


def limit(n):
    os.environ["POLYMAS_MAX_PARAMS_CHARS"] = str(n)
    A.MAX_PARAMS_CHARS = n


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail and not cond:
        print("         " + str(detail)[:220]);
    if not cond:
        FAILED.append(name)


def _tool(name, desc, params):
    return {"type": "function", "function": {"name": name, "description": desc,
                                            "parameters": params}}


SHELL = _tool("shell", "跑命令", {"type": "object",
              "properties": {"command": {"type": "string"}}, "required": ["command"]})
READ = _tool("read", "读文件", {"type": "object",
             "properties": {"path": {"type": "string"}}, "required": ["path"]})
TODO = _tool("todowrite", "Create and update a todo list for the current session.",
             {"type": "object", "properties": {"todos": {"type": "array",
                                                  "items": {"type": "object"}}},
              "required": ["todos"]})
QUESTION = _tool("question", "Use this tool when you need to ask the user questions.",
                 {"type": "object", "properties": {"questions": {"type": "array",
                                                      "items": {"type": "object"}}},
                  "required": ["questions"]})
QUESTION_RICH = _tool("question", "问用户", {
    "type": "object",
    "properties": {
        "questions": {"type": "array",
                      "description": "Questions to ask the user, one entry per question " + "with its own options and header text",
                      "items": {"type": "object", "properties": {
                          "question": {"type": "string",
                                       "description": "The question text shown to the user"},
                          "header": {"type": "string",
                                     "description": "Short plain-text section label"},
                          "options": {"type": "array",
                                      "description": "Choices the user can pick from",
                                      "items": {"type": "object"}},
                          "multiple": {"type": "boolean",
                                       "description": "Whether more than one may be selected"}}}},
        "timeout": {"type": "number",
                     "description": "How long to wait for the answer before giving up"}},
    "required": ["questions"]})

TOOLS_FULL = [SHELL, READ, TODO, QUESTION]
TOOLS_ASK = [SHELL, READ, QUESTION]
TOOLS_TODO = [SHELL, READ, TODO]
TOOLS_MIN = [SHELL, READ]
#: ⭐ 参数上限这一节用**真实抓的 opencode 工具清单**（question 参数正好 206 字 ⇒ 200 会切）
TOOLS_RICH = opencode_tools()
ALLOWED = ["shell", "read", "todowrite", "question"]

# ── 硬编码期望（纪律①）───────────────────────────────────────────────
NO_ASK = "不要反问"
BLOCK_HEAD = "先规划、该问就问"
TODO_LINE = "先用 todowrite 把计划列出来"
ASK_LINE = "用 question 工具发问卷"
SKIP_LINE = "单步小事"
TRIGGER_PATH = "路径"
TRIGGER_FILE = "文件名"
TOOL_LINE = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
             + Q + "tool" + Q + ": " + Q + "shell" + Q + ", "
             + Q + "arguments" + Q + ": {...}}")
REQUIRED = "required"

BASE_PATH = os.path.join(REPO, "tools", "fixtures", "plan_ask_baseline.json")
BASE = json.load(open(BASE_PATH, encoding="utf-8"))


def ins(tools, lim=DEFAULT_LIMIT, **kw):
    setenv(**kw)
    limit(lim)
    return A.tool_instructions(tools)


def params_of(text, name):
    for line in text.splitlines():
        if line.startswith("- " + name + ":"):
            return line.split("参数=", 1)[-1]
    return ""


print("[1] 缺省关 ⇒ 生产逐字不变（与补丁前基线对账）")
check("1.1 缺省：含「不要反问」", NO_ASK in ins(TOOLS_FULL, lim=OLD_LIMIT))
check("1.2 缺省：不含规划块", BLOCK_HEAD not in ins(TOOLS_FULL, lim=OLD_LIMIT))
t = ins(TOOLS_FULL, lim=OLD_LIMIT)
check("1.3 缺省：整块逐字等于补丁前基线", t == BASE["off_default"],
      "len=%d base=%d" % (len(t), len(BASE["off_default"])));
t = ins(TOOLS_FULL, lim=OLD_LIMIT, POLYMAS_PLAIN_FINAL="1")
check("1.4 缺省+PLAIN：整块逐字等于补丁前基线", t == BASE["off_plain"],
      "len=%d base=%d" % (len(t), len(BASE["off_plain"])));
check("1.5 缺省+PLAIN：仍含「不要反问」", NO_ASK in t);
t = ins(TOOLS_FULL, lim=OLD_LIMIT, POLYMAS_AGENT_SOFT_PROTOCOL="1")
check("1.6 缺省+软化：整块逐字等于补丁前基线", t == BASE["off_soft"],
      "len=%d base=%d" % (len(t), len(BASE["off_soft"])));

print("[2] 开关开 ⇒ 去掉「不要反问」+ 两条触发条件")
t = ins(TOOLS_FULL, POLYMAS_PLAN_ASK_HINT="1")
check("2.1 开：不含「不要反问」", NO_ASK not in t, repr(t[-200:]));
check("2.2 开：出现规划块标题", BLOCK_HEAD in t);
check("2.3 开：写明 3 步以上先用 todowrite", TODO_LINE in t);
check("2.4 开：写明该问就用 question", ASK_LINE in t);
check("2.5 开：写明单步小事不用", SKIP_LINE in t);
check("2.6 开：原触发条件仍在（路径/文件名）",
      TRIGGER_PATH in t and TRIGGER_FILE in t);
check("2.7 开：tool_call 样例仍在", TOOL_LINE in t);
t2 = ins(TOOLS_FULL, POLYMAS_PLAN_ASK_HINT="1", POLYMAS_PLAIN_FINAL="1")
check("2.8 开+PLAIN：同样不含「不要反问」", NO_ASK not in t2);
check("2.9 开+PLAIN：规划块也在", BLOCK_HEAD in t2);
t3 = ins(TOOLS_FULL, POLYMAS_PLAN_ASK_HINT="1", POLYMAS_AGENT_SOFT_PROTOCOL="1")
check("2.10 开+软化：规划块也在", BLOCK_HEAD in t3 and TODO_LINE in t3);

print("[3] 清单里没有那个工具 ⇒ 不许提它")
t = ins(TOOLS_ASK, POLYMAS_PLAN_ASK_HINT="1")
check("3.1 只有 question：提 question 不提 todowrite",
      ASK_LINE in t and TODO_LINE not in t);
t = ins(TOOLS_TODO, POLYMAS_PLAN_ASK_HINT="1")
check("3.2 只有 todowrite：提 todowrite 不提 question",
      TODO_LINE in t and ASK_LINE not in t);
t = ins(TOOLS_MIN, POLYMAS_PLAN_ASK_HINT="1")
check("3.3 两个都没有：整段不出现", BLOCK_HEAD not in t, repr(t[-200:]));

print("[4] C：参数 schema 上限 200 → 400")
t = ins(TOOLS_RICH, lim=DEFAULT_LIMIT, POLYMAS_DESC_COMPRESS="1")
tail = params_of(t, "question")
check("4.1 400：question 参数完整（以 } 结尾）", tail.endswith("}"), repr(tail[-60:]));
check("4.2 400：含 required", REQUIRED in tail, repr(tail[-60:]));
t = ins(TOOLS_RICH, lim=OLD_LIMIT, POLYMAS_DESC_COMPRESS="1")
tail_old = params_of(t, "question")
check("4.3 200（旧值）：确实被截断（不以 } 结尾）", not tail_old.endswith("}"),
      repr(tail_old[-60:]));
check("4.4 400 比 200 长", len(tail) > len(tail_old),
      "%d vs %d" % (len(tail), len(tail_old)));
limit(DEFAULT_LIMIT)

print("[5] 解析行为不受影响（开关只改提示词）")
CALL = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
        + Q + "tool" + Q + ": " + Q + "shell" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "command" + Q + ": " + Q + "date" + Q + "}}")
PROSE = "## 结论" + chr(10) + "已经弄好了。"
LEGACY = ("{" + Q + "action" + Q + ": " + Q + "final" + Q + ", "
          + Q + "content" + Q + ": " + Q + "搞定" + Q + "}")


def parse(text, on):
    setenv(POLYMAS_PLAN_ASK_HINT=("1" if on else "0"))
    d = {}
    k, v = A.parse_agent_reply_safe(text, ALLOWED, d)
    return k, v


for label, sample, want_kind, want_val in (
        ("5.1 工具调用", CALL, "calls", None),
        ("5.2 散文", PROSE, "text", PROSE),
        ("5.3 老式 final 外壳", LEGACY, "text", "搞定")):
    k0, v0 = parse(sample, False)
    k1, v1 = parse(sample, True)
    ok = (k0 == want_kind == k1)
    if want_val is not None:
        ok = ok and (v0 == want_val) and (v1 == want_val)
    check(label + "：开关开/关结果一致且符合硬编码期望", ok,
          "%r/%r vs %r/%r" % (k0, v0, k1, v1));

print("[6] 上限默认值与 env 覆盖（防「悄悄改回 200」）");
import subprocess  # noqa: E402
_env_def = {k: v for k, v in os.environ.items() if k != "POLYMAS_MAX_PARAMS_CHARS"}
_r = subprocess.run([sys.executable, "-c",
                     "import polymas_agent as A; print(A.MAX_PARAMS_CHARS)"],
                    cwd=REPO, env=_env_def, capture_output=True, text=True, timeout=60);
check("6.1 默认上限 = 400", (_r.stdout or "").strip() == "400",
      repr((_r.stdout or "")[-30:] + (_r.stderr or "")[-80:]));
_env_ovr = dict(os.environ);
_env_ovr["POLYMAS_MAX_PARAMS_CHARS"] = "200";
_r2 = subprocess.run([sys.executable, "-c",
                      "import polymas_agent as A; print(A.MAX_PARAMS_CHARS)"],
                     cwd=REPO, env=_env_ovr, capture_output=True, text=True, timeout=60);
check("6.2 env 覆盖生效（=200）", (_r2.stdout or "").strip() == "200",
      repr((_r2.stdout or "")[-30:] + (_r2.stderr or "")[-80:]));

print("");
if FAILED:
    print("FAILED %d:" % len(FAILED));
    for f in FAILED:
        print("  - " + f);
    sys.exit(1);
print("ALL OK");