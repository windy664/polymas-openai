#!/usr/bin/env python3
"""tools/gen_chat_cases.py —— 生成 tools/fixtures/chat_cases.json（阶段 4b-3 非流式正文）。

⭐ 每个用例把**网关桩**的全部返回值写死（split_model / is_auto / resolve_auto /
   resolve / ask / …）⇒ Python 侧与 TS 侧拿到**同一份**输入，
   逐字节对拍：响应 status/headers/body + 每一条 LOG.request 字段（含顺序）
   + LOG.incoming + SPEED.record + gw._trace + 桩的调用入参。

⚠️ 全部 stream=false / 缺省（4b-4 才搬流式）。
⚠️ 时钟用**精确二进制分数**（.5 / .25 / .75）⇒ 浮点减法两边逐位相同。
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "chat_cases.json")
DQ = chr(34)
EMOJI = chr(0x1F600)
DECOR = "（AI生成）"

cases = []


def add(cid, covers, body, gw, **kw):
    c = {"id": cid, "covers": covers, "body": body, "gw": gw}
    c.update(kw)
    cases.append(c)


def J(o):
    return json.dumps(o, ensure_ascii=False)


TOOLS = [
    {"type": "function",
     "function": {"name": "read",
                   "description": "读文件",
                   "parameters": {"type": "object",
                                   "properties": {"path": {"type": "string"}},
                                   "required": ["path"]}}},
    {"type": "function",
     "function": {"name": "write",
                   "description": "写文件",
                   "parameters": {"type": "object",
                                   "properties": {"path": {"type": "string"},
                                                   "text": {"type": "string"}}}}},
]

#: 网关桩的**默认**返回值（每个用例只覆盖自己关心的那几项）
BASE_GW = {
    "split_model": ["", "" ],
    "is_auto": False,
    "course_model_codes": [],
    "resolve_auto_lane": ["", "" ],
    "resolve_auto": ["", "" ],
    "split_course_only": "",
    "courses": [],
    "resolve": "ok",
    "ask": ["上游答复", ""],
    "set_clean_time": "ok",
}


def gw(**kw):
    d = dict(BASE_GW)
    d.update(kw)
    return d


def msgs(*items):
    return list(items)


def m(role, content, **kw):
    d = {"role": role, "content": content}
    d.update(kw)
    return d


COMPACT = ("Update the existing checkpoint in the conversation above "
           "into one consolidated summary")

# ── ① 普通问答（非 agent）──────────────────────────────────────────────
add("plain_basic", ["plain", "question_join", "log_fields", "usage"],
    J({"model": "polymas", "messages": [m("user", "你好")]}),
    gw(ask=["你好呀", ""]))

add("plain_multi_user", ["plain", "question_join"],
    J({"model": "polymas",
       "messages": [m("system", "你是助教"), m("user", "第一问"),
                     m("assistant", "第一答"), m("user", "第二问")]}),
    gw(ask=["第二答", ""]))

add("plain_empty_user_skipped", ["plain", "question_join", "empty_text"],
    J({"model": "polymas",
       "messages": [m("user", ""), m("user", "   "), m("user", "真问题")]}),
    gw(ask=["答", ""]))

add("plain_no_user", ["plain", "no_user"],
    J({"model": "polymas", "messages": [m("assistant", "只有助手")]}),
    gw(ask=["答", ""]))

add("plain_no_messages", ["plain", "no_messages"],
    J({"model": "polymas"}),
    gw(ask=["答", ""]))

add("plain_multimodal", ["plain", "multimodal"],
    J({"model": "polymas",
       "messages": [m("user", [{"type": "text", "text": "看图"},
                                  {"type": "image_url", "image_url": {"url": "x"}}])]}),
    gw(ask=["答", ""]))

add("plain_reasoning", ["plain", "reasoning", "trace_reasoning"],
    J({"model": "polymas", "messages": [m("user", "想一下")]}),
    gw(ask=["最终答复", "我先想想……"]))

add("plain_decor", ["plain", "decor"], 
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["正文" + DECOR, "思考" + DECOR]))

add("plain_empty_answer", ["plain", "empty_answer", "speed_ok_false"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["", ""]))

add("plain_blank_answer", ["plain", "empty_answer", "speed_ok_false"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["   \n  ", ""]))

add("plain_astral", ["plain", "astral", "usage"],
    J({"model": "polymas", "messages": [m("user", EMOJI + "问题" + EMOJI)]}),
    gw(ask=[EMOJI + "答复" + EMOJI, EMOJI + "思考" + EMOJI]))

add("plain_stream_false", ["plain", "stream_false"],
    J({"model": "polymas", "stream": False, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

# ── ② model 字段 ──────────────────────────────────────────────────────
add("model_absent", ["model", "model_absent"],
    J({"messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("model_null", ["model", "model_null"],
    J({"model": None, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("model_num", ["model", "model_num"],
    J({"model": 7, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("model_bool", ["model", "model_bool"],
    J({"model": True, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("model_course", ["model", "model_course"],
    J({"model": "polymas/国家安全教育/glm-5.3", "messages": [m("user", "q")]}),
    gw(split_model=["国家安全教育", "glm-5.3"], ask=["答", ""]))

add("model_empty_course_env", ["model", "course_env"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(split_model=["", ""], ask=["答", ""]),
    env={"POLYMAS_COURSE": "默认课程"})

add("model_empty_course_noenv", ["model", "course_empty"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(split_model=["", ""], ask=["答", ""]))

# ── ③ agent 协议模式 ──────────────────────────────────────────────────
add("agent_text", ["agent", "proto", "parse_text"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读一下 a.txt")]}),
    gw(ask=["我先看看", ""]))

add("agent_call", ["agent", "proto", "parse_calls", "tool_calls", "finish"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读一下 a.txt")]}),
    gw(ask=[J({"action": "tool_call", "tool": "read",
              "arguments": {"path": "a.txt"}}), ""]))

add("agent_call_two", ["agent", "proto", "parse_calls", "tool_calls"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读写")]}),
    gw(ask=[J({"tool_calls": [
        {"tool": "read", "arguments": {"path": "a.txt"}},
        {"tool": "write", "arguments": {"path": "b.txt", "text": EMOJI}}]}), ""]))

add("agent_call_wrapped", ["agent", "proto", "parse_calls", "unwrap"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=[J({"action": "final",
              "content": J({"action": "tool_call", "tool": "read",
                             "arguments": {"path": "z"}})}), ""]))

add("agent_call_unknown_tool", ["agent", "proto", "diag_tool_names"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=[J({"action": "tool_call", "tool": "nope",
              "arguments": {"x": 1}}), ""]))

_BROKEN = J({"action": "tool_call", "tool": "read", "arguments": {"path": "a"}})
add("agent_broken_json", ["agent", "proto", "diag_proto_broken", "diag_stripped"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=["前言 " + _BROKEN[:-3], ""]))

add("agent_truncated", ["agent", "proto", "diag_truncated"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=[J({"action": "tool_call", "tool": "read",
              "arguments": {"path": "a.txt"}})[:-1], ""]))

add("agent_loose_json", ["agent", "proto", "diag_loose"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=["好的：" + J({"action": "tool_call", "tool": "read",
                          "arguments": {"path": "a"}}) + " 完毕", ""]))

add("agent_reasoning_draft", ["agent", "proto", "reasoning", "sanitize"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=["答", "思考里复述一遍 " + J({"action": "tool_call",
                                          "tool": "read",
                                          "arguments": {"path": "a"}}) + " 结束"]))

add("agent_reasoning_long", ["agent", "proto", "reasoning", "cap"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读")]}),
    gw(ask=["答", "字" * 300]))

add("agent_empty_answer", ["agent", "proto", "empty_answer", "speed_ok_false"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["", ""]))

add("agent_blank_answer", ["agent", "proto", "empty_answer", "speed_ok_false"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["   \n ", ""]))

add("agent_decor_only", ["agent", "proto", "empty_answer", "decor"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=[DECOR, ""]))

add("agent_tools_empty", ["agent", "tools_empty"],
    J({"model": "polymas", "tools": [], "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("agent_tool_history", ["agent", "tool_history"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "读"),
                     m("assistant", None, tool_calls=[
                         {"id": "call_0", "type": "function",
                          "function": {"name": "read", "arguments": "{}"}}]),
                     m("tool", "文件内容", tool_call_id="call_0"),
                     m("user", "继续")]}),
    gw(ask=["答", ""]))

add("agent_tool_calls_empty_list", ["agent", "tool_history", "truthy"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("assistant", "x", tool_calls=[]), m("user", "q")]}),
    gw(ask=["答", ""]))

# ── ④ 压缩轻量路径 ────────────────────────────────────────────────────
add("compact_on", ["compact", "compact_on", "kind_summary"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "历史"), m("user", COMPACT)]}),
    gw(ask=["摘要", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("compact_on_lead_ws", ["compact", "text_of_strip"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "  \n\t" + COMPACT)]}),
    gw(ask=["摘要", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("compact_on_py_ws", ["compact", "text_of_strip", "py_ws"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", chr(0x1c) + chr(0x85) + COMPACT)]}),
    gw(ask=["摘要", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("compact_on_not_compaction", ["compact", "compact_off_path"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", "普通问题")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("compact_off", ["compact", "compact_off"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", COMPACT)]}),
    gw(ask=["答", ""]))

add("compact_on_no_agent", ["compact", "compact_needs_agent"],
    J({"model": "polymas", "messages": [m("user", COMPACT)]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("compact_bad_env", ["compact", "env_int"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", COMPACT)]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_COMPACT_LITE": "abc"})

add("compact_last_user_empty", ["compact", "skip_empty_user"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("user", COMPACT), m("user", ""), m("assistant", "x")]}),
    gw(ask=["摘要", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

# ── ⑤ cleanTime ───────────────────────────────────────────────────────
add("ct_off", ["clean_time", "ct_off"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "off"})

add("ct_agent_on", ["clean_time", "ct_agent"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "agent"})

add("ct_agent_plain", ["clean_time", "ct_agent", "ct_not_agent"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "agent"})

add("ct_always_plain", ["clean_time", "ct_always"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "always"})

add("ct_bogus", ["clean_time", "ct_bogus"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "bogus"})

add("ct_upper", ["clean_time", "ct_case"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "ALWAYS"})

add("ct_set_throws", ["clean_time", "ct_set_throws"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(set_clean_time={"raise": "set boom"}, ask=["答", ""]),
    env={"POLYMAS_CLEAN_TIME": "always"})

# ── ⑥ auto 选路 ───────────────────────────────────────────────────────
add("auto_ok", ["auto", "auto_ok"],
    J({"model": "polymas-auto", "messages": [m("user", "q")]}),
    gw(is_auto=True, resolve_auto=["自动课", "qwen3.7-max"], ask=["答", ""]))

add("auto_throw", ["auto", "auto_throw", "err_502"],
    J({"model": "polymas-auto", "messages": [m("user", "q")]}),
    gw(is_auto=True, resolve_auto={"raise": "选路炸了"}))

add("auto_throw_long", ["auto", "auto_throw", "err_trunc"],
    J({"model": "polymas-auto", "messages": [m("user", "q")]}),
    gw(is_auto=True, resolve_auto={"raise": "长" * 400}))

add("auto_isauto_throws", ["auto", "is_auto_throws"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(is_auto={"raise": "is_auto boom"}, ask=["答", ""]))

# ── ⑦ agent 泳道 ──────────────────────────────────────────────────────
LANE_ENV = {"POLYMAS_AGENT_LANE_MODEL": "1"}
LANE_MSGS = [m("user", "读"),
             m("assistant", None, tool_calls=[
                 {"id": "c0", "type": "function",
                  "function": {"name": "read", "arguments": "{}"}}]),
             m("tool", "内容", tool_call_id="c0"),
             m("user", "继续")]

add("lane_off", ["lane", "lane_off"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]))

add("lane_takeover", ["lane", "lane_takeover", "auto_flag_2"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

add("lane_no_tool_history", ["lane", "lane_no_history"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS,
       "messages": [m("user", "纯问答")]}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

add("lane_codes_throw", ["lane", "lane_codes_throw"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes={"raise": "codes boom"},
       ask=["答", ""]),
    env=LANE_ENV)

add("lane_codes_empty", ["lane", "lane_codes_empty"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=[], ask=["答", ""]),
    env=LANE_ENV)

add("lane_resolve_throw", ["lane", "lane_resolve_throw", "lane_log"], 
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane={"raise": "泳道炸了"}, ask=["答", ""]),
    env=LANE_ENV)

add("lane_resolve_throw_long", ["lane", "lane_resolve_throw", "err_trunc"], 
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane={"raise": "长" * 400}, ask=["答", ""]),
    env=LANE_ENV)

add("lane_empty_model", ["lane", "lane_empty_model"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", ""], ask=["答", ""]),
    env=LANE_ENV)

add("lane_course_only", ["lane", "lane_course_only"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], split_course_only="真课",
       ask=["答", ""]),
    env=LANE_ENV)

add("lane_course_known", ["lane", "lane_course_known"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], split_course_only="",
       courses=[{"courseName": "课A"}, {"courseName": "课B"}],
       ask=["答", ""]),
    env=LANE_ENV)

add("lane_course_unknown", ["lane", "lane_course_unknown"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], split_course_only="",
       courses=[{"courseName": "别的课"}], ask=["答", ""]),
    env=LANE_ENV)

add("lane_courses_throw", ["lane", "lane_courses_throw"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], split_course_only="",
       courses={"raise": "courses boom"}, ask=["答", ""]),
    env=LANE_ENV)

add("lane_courses_nondict", ["lane", "lane_courses_nondict"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], split_course_only="",
       courses=["不是字典"], ask=["答", ""]),
    env=LANE_ENV)

add("lane_course_only_throws", ["lane", "lane_course_only_throws"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"],
       split_course_only={"raise": "split boom"},
       courses=[{"courseName": "课A"}], ask=["答", ""]),
    env=LANE_ENV)

add("lane_bogus_env", ["lane", "lane_bogus"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]),
    env={"POLYMAS_AGENT_LANE_MODEL": "nope"})

add("lane_plain_request", ["lane", "lane_needs_agent"],
    J({"model": "polymas/课A/gpt", "messages": LANE_MSGS}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

# ── ⑧ resolve / ask 失败 ──────────────────────────────────────────────
add("resolve_throw", ["err_502", "resolve_throw"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(resolve={"raise": "课程不存在"}))

add("resolve_throw_long", ["err_502", "err_trunc"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(resolve={"raise": "长" * 400}))

add("ask_throw", ["err_502", "ask_throw", "speed_fail"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask={"raise": "上游 500"}))

add("ask_throw_long", ["err_502", "err_trunc", "speed_fail"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask={"raise": "长" * 400}))

add("ask_throw_agent", ["err_502", "ask_throw", "agent"], 
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask={"raise": "上游 500"}))

# ── ⑨ forward_system / inject_env ─────────────────────────────────────
add("fwd_on", ["forward_system", "fwd_on"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "你是助手"), m("developer", "补充"),
                     m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_FORWARD_SYSTEM": "1"})

add("fwd_off", ["forward_system", "fwd_off"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "你是助手"), m("user", "q")]}),
    gw(ask=["答", ""]))

add("fwd_zero", ["forward_system", "fwd_zero"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "你是助手"), m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_FORWARD_SYSTEM": "0"})

add("inject_on", ["inject_env", "inject_on", "env_calls"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "<env>\nWorking directory: /tmp\n</env>"),
                     m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_INJECT_ENV": "1"})

add("inject_on_throw", ["inject_env", "inject_throw"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "sys"), m("user", "q")]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_INJECT_ENV": "1"},
    facts_raise="facts boom")

add("inject_off", ["inject_env", "inject_off"],
    J({"model": "polymas", "tools": TOOLS,
       "messages": [m("system", "sys"), m("user", "q")]}),
    gw(ask=["答", ""]))

# ── ⑩ messages 里的非 dict（两边都必须抛）────────────────────────────
add("msg_nondict", ["raise", "msg_nondict"],
    J({"model": "polymas", "messages": ["不是字典"]}),
    gw(ask=["答", ""]))

add("msg_nondict_agent", ["raise", "msg_nondict", "agent"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q"), 7]}),
    gw(ask=["答", ""]))

add("msg_nondict_compact", ["raise", "msg_nondict", "compact"],
    J({"model": "polymas", "tools": TOOLS, "messages": [None, m("user", COMPACT)]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("msg_nondict_lane", ["raise", "msg_nondict"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS,
       "messages": [m("user", "q"), 7]}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

add("msg_string", ["raise", "msg_not_list"],
    J({"model": "polymas", "messages": "abc"}),
    gw(ask=["答", ""]))

add("msg_dict", ["raise", "msg_not_list"],
    J({"model": "polymas", "messages": {"role": "user"}}),
    gw(ask=["答", ""]))

add("msg_null", ["plain", "msg_null"],
    J({"model": "polymas", "messages": None}),
    gw(ask=["答", ""]))

add("msg_empty_list", ["plain", "msg_empty"],
    J({"model": "polymas", "messages": []}),
    gw(ask=["答", ""]))

add("lane_tool_calls_empty", ["lane", "tool_history", "truthy"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS,
       "messages": [m("user", "q"), m("assistant", "x", tool_calls=[])]}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["游道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

add("lane_tool_calls_zero", ["lane", "tool_history", "truthy"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS,
       "messages": [m("user", "q"), m("assistant", "x", tool_calls=0)]}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["游道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

add("lane_tool_role_msg", ["lane", "tool_history"],
    J({"model": "polymas/课A/gpt", "tools": TOOLS,
       "messages": [m("user", "q"), {"role": "tool"}]}),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["游道课", "lane-model"], ask=["答", ""]),
    env=LANE_ENV)

# ── ⑪ role 的真值 / 奇怪取值 ─────────────────────────────────────────
add("role_empty", ["role", "role_truthy"],
    J({"model": "polymas", "messages": [{"role": "", "content": "x"},
                                           m("user", "q")]}),
    gw(ask=["答", ""]))

add("role_null", ["role", "role_truthy"],
    J({"model": "polymas", "messages": [{"role": None, "content": "x"},
                                           m("user", "q")]}),
    gw(ask=["答", ""]))

add("role_num", ["role", "role_truthy"], 
    J({"model": "polymas", "messages": [{"role": 0, "content": "x"},
                                           m("user", "q")]}),
    gw(ask=["答", ""]))

add("role_missing", ["role", "role_missing"],
    J({"model": "polymas", "messages": [{"content": "x"}, m("user", "q")]}),
    gw(ask=["答", ""]))

add("role_upper", ["role", "role_case"],
    J({"model": "polymas", "messages": [m("USER", "x"), m("user", "q")]}),
    gw(ask=["答", ""]))

# ── ⑫ trace 的 incoming 形状 ──────────────────────────────────────────
add("trace_incoming_top", ["trace", "trace_incoming", "trace_top"],
    J({"model": "polymas", "stream": False, "max_tokens": 100,
       "temperature": 0.5, "tools": TOOLS,
       "messages": [m("system", "sys"), m("user", "q"),
                     m("assistant", "a"), m("tool", "t")]}),
    gw(ask=["答", ""]))

add("trace_incoming_no_user", ["trace", "trace_incoming", "trace_no_user"],
    J({"model": "polymas", "messages": [m("assistant", "a")]}),
    gw(ask=["答", ""]))

add("trace_incoming_many_roles", ["trace", "trace_incoming", "trace_roles_40"],
    J({"model": "polymas",
       "messages": [m("user", "q%d" % i) for i in range(45)]}),
    gw(ask=["答", ""]))

add("trace_incoming_tools_names", ["trace", "trace_incoming", "trace_tools"],
    J({"model": "polymas", "tools": TOOLS + [
        {"type": "function", "function": {"name": "read"}},
        {"type": "function", "function": {"name": ""}},
        {"name": "裸名"}],
       "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("trace_incoming_astral", ["trace", "trace_incoming", "astral"],
    J({"model": "polymas", "messages": [m("user", EMOJI * 3)]}),
    gw(ask=["答", ""]))

add("trace_question_agent", ["trace", "trace_question"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

add("trace_question_compact", ["trace", "trace_question", "compact"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", COMPACT)]}),
    gw(ask=["答", ""]),
    env={"POLYMAS_COMPACT_LITE": "1"})

add("trace_none_plain", ["trace", "trace_none"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(ask=["答", ""]))

# ── ⑬ 上游模型为空 ⇒ DEFAULT_MODEL ───────────────────────────────────
add("upstream_default", ["upstream", "default_model"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(split_model=["课", ""], ask=["答", ""]))

add("upstream_explicit", ["upstream"],
    J({"model": "polymas", "messages": [m("user", "q")]}),
    gw(split_model=["课", "my-model"], ask=["答", ""]))

add("upstream_default_agent", ["upstream", "default_model", "agent"],
    J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "q")]}),
    gw(split_model=["课", ""], ask=["答", ""]))

# ── ⑭ 早退（4b-2 → 4b-3 的接缝）──────────────────────────────────────
add("seam_bad_json", ["seam", "post_bad_json"],
    "{ x", gw())

add("seam_tools_str", ["seam", "post_tools_bad"],
    J({"tools": "nope", "stream": True, "messages": [m("user", "q")]}), gw())

add("seam_empty_body", ["seam", "post_empty_body"], "", gw())

add("seam_nonobj", ["seam", "post_non_object"], "[1,2]", gw())

add("seam_401", ["seam", "auth_401"], J({"messages": []}), gw(),
    api_key="KEY123")

add("seam_404", ["seam", "post_not_found"], "{}", gw(),
    path="/v1/other")

FIX = {
    "now_seq": [1700000000.5, 1700000002.25, 1700000002.5,
                 1700000003.75, 1700000004.125, 1700000005.0],
    "now_ns": "1700000000123456789",
    "facts": {"Working directory": "/tmp/x", "Platform": "linux"},
    "caps": {"gh": True, "git": True},
    "rendered": "\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n- 当前工作目录：/tmp/x\n",
    "cases": cases,
}

io.open(OUT, "w", encoding="utf-8").write(json.dumps(FIX, ensure_ascii=False, indent=1))
print("生成 %d 条 chat 用例 -> %s" % (len(cases), OUT))
