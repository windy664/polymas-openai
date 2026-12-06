#!/usr/bin/env python3
"""tools/gen_stream_cases.py —— 生成 tools/fixtures/stream_cases.json（阶段 4b-4 流式）。

⭐ 每个用例把**网关桩**全部写死（split_model / is_auto / resolve_auto / resolve /
   ask_stream 的事件序列 / 断在第几次写 / 心跳打在哪）⇒ Python 与 TS 拿同一份输入，
   逐字节对拍：status / headers / **全部写出的字节** / flush 次数 / close_connection
   + 每一条 LOG.request 字段（含顺序）+ SPEED.record + gw._trace + 桩的调用入参。

⚠️ 时钟：帧函数（chunk/finish/usage/tool_call）**各读一次** now()，
   与 t_s / _t0s / t_first_r / t_last_r / t_ans / LOG.ms 交织 ⇒ now_seq 必须够长，
   且两边消耗顺序必须完全一致（判据就是靠这个抓「少读/多读一次时钟」）。
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "stream_cases.json")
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
     "function": {"name": "read", "description": "读文件",
                   "parameters": {"type": "object",
                                   "properties": {"path": {"type": "string"}},
                                   "required": ["path"]}}},
    {"type": "function",
     "function": {"name": "write", "description": "写文件",
                   "parameters": {"type": "object",
                                   "properties": {"path": {"type": "string"},
                                                   "text": {"type": "string"}}}}},
]

BASE_GW = {
    "split_model": ["", ""],
    "is_auto": False,
    "course_model_codes": [],
    "resolve_auto_lane": ["", ""],
    "resolve_auto": ["", ""],
    "split_course_only": "",
    "courses": [],
    "resolve": "ok",
    "ask": ["", ""],
    "set_clean_time": "ok",
}


def gw(**kw):
    d = dict(BASE_GW)
    d.update(kw)
    return d


def m(role, content, **kw):
    d = {"role": role, "content": content}
    d.update(kw)
    return d


def S(body):
    """流式请求体：强制 stream=true"""
    d = json.loads(body)
    d["stream"] = True
    return J(d)


COMPACT = ("Update the existing checkpoint in the conversation above "
           "into one consolidated summary")

PLAIN = J({"model": "polymas", "messages": [m("user", "你好")]})
AGENT = J({"model": "polymas", "tools": TOOLS, "messages": [m("user", "读 a.txt")]})

# ── ① 普通流式（真流式 + HOLD 尾巴）──────────────────────────────────
add("s_plain_basic", ["plain", "hold", "frames", "log"], S(PLAIN),
    gw(), ask_stream=[["answer", "你好呀"]])

add("s_plain_multi", ["plain", "hold", "multi_chunk"], S(PLAIN),
    gw(), ask_stream=[["answer", "第一段"], ["answer", "第二段"]])

add("s_plain_hold_exact64", ["plain", "hold", "hold_boundary"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 64]])

add("s_plain_hold_65", ["plain", "hold", "hold_boundary"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 65]])

add("s_plain_hold_63", ["plain", "hold", "hold_boundary"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 63]])

add("s_plain_hold_200", ["plain", "hold"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 200]])

add("s_plain_hold_astral", ["plain", "hold", "astral", "codepoint"], S(PLAIN),
    gw(), ask_stream=[["answer", EMOJI * 40]])

add("s_plain_hold_split", ["plain", "hold", "decor_split"], S(PLAIN),
    gw(), ask_stream=[["answer", "正文" + "<br/><span style=\"color: #C9CDD4;\">（AI"
                      + "生成）</span>"]])

add("s_plain_decor_two_chunks", ["plain", "hold", "decor_split"], S(PLAIN),
    gw(), ask_stream=[["answer", "正文" + "<br/><span style=\"color: #C9CDD4;\">（AI"], ["answer", "生成）</span>"]])

add("s_plain_reasoning", ["plain", "reasoning", "think_ms"], S(PLAIN),
    gw(), ask_stream=[["reasoning", "我想想"], ["reasoning", "再想想"], ["answer", "答复"]])

add("s_plain_reasoning_decor", ["plain", "reasoning", "decor"], S(PLAIN),
    gw(), ask_stream=[["reasoning", DECOR + "思考"], ["answer", "答复"]])

add("s_plain_reasoning_empty", ["plain", "reasoning", "empty_text"], S(PLAIN),
    gw(), ask_stream=[["reasoning", ""], ["reasoning", DECOR], ["answer", "答复"]])

add("s_plain_no_reasoning", ["plain", "no_think_ms"], S(PLAIN),
    gw(), ask_stream=[["answer", "答复"]])

add("s_plain_events", ["plain", "up_events"], S(PLAIN),
    gw(), ask_stream=[["answer", "答复"], ["__events__", [["error", "上游报错了"], ["OUT_COMPLETE", ""]]]])

# ── ② 流式空答复保护 ─────────────────────────────────────────────────
add("s_empty_no_events", ["guard", "empty_stream"], S(PLAIN),
    gw(), ask_stream=[])

add("s_empty_blank", ["guard", "empty_stream"], S(PLAIN),
    gw(), ask_stream=[["answer", "   \n "]])

add("s_empty_guard_off", ["guard", "guard_off"], S(PLAIN),
    gw(), ask_stream=[], env={"POLYMAS_STREAM_EMPTY_GUARD": "0"})

add("s_empty_with_events", ["guard", "empty_stream", "up_events"], S(PLAIN),
    gw(), ask_stream=[["__events__", [["error", "上游炸了"], ["x", "y"], ["a", "b"], ["c", "d"], ["e", "f"]]]])

add("s_empty_agent", ["guard", "empty_stream", "agent"], S(AGENT),
    gw(), ask_stream=[])

add("s_empty_agent_events", ["guard", "empty_stream", "agent", "up_events"], S(AGENT),
    gw(), ask_stream=[["__events__", [["error", "上游炸了"]]]])

add("s_guard_not_triggered", ["guard", "guard_noop"], S(PLAIN),
    gw(), ask_stream=[["answer", "有内容"]])

# ── ③ agent 协议流式（缓冲 + 思考闸门）───────────────────────────────
add("s_agent_text", ["agent", "proto", "buffer", "parse_text"], S(AGENT),
    gw(), ask_stream=[["reasoning", "我先看看"], ["answer", "{\"action\":\"final\"," + "\"content\":\"我先看看\"}"]])

add("s_agent_call", ["agent", "proto", "tool_calls", "finish"], S(AGENT),
    gw(), ask_stream=[["answer", J({"action": "tool_call", "tool": "read",
                                        "arguments": {"path": "a.txt"}})]])

add("s_agent_call_two", ["agent", "proto", "tool_calls"], S(AGENT),
    gw(), ask_stream=[["answer", J({"tool_calls": [
        {"tool": "read", "arguments": {"path": "a.txt"}},
        {"tool": "write", "arguments": {"path": "b.txt", "text": EMOJI}}]})]])

add("s_agent_call_split", ["agent", "proto", "buffer", "split_json"], S(AGENT),
    gw(), ask_stream=[["answer", "{\"action\":\"tool_call\",\"tool\":\"read\","], ["answer", "\"arguments\":{\"path\":\"a\"}}"]])

add("s_agent_broken", ["agent", "proto", "diag_proto_broken", "diag_stripped"], S(AGENT),
    gw(), ask_stream=[["answer", "前言 " + J({"action": "tool_call", "tool": "read",
                                                 "arguments": {"path": "a"}})[:-3]]])

add("s_agent_truncated", ["agent", "proto", "diag_truncated"], S(AGENT),
    gw(), ask_stream=[["answer", J({"action": "tool_call", "tool": "read",
                                        "arguments": {"path": "a.txt"}})[:-1]]])

add("s_agent_unknown_tool", ["agent", "proto", "diag_tool_names"], S(AGENT),
    gw(), ask_stream=[["answer", J({"action": "tool_call", "tool": "nope",
                                        "arguments": {"x": 1}})]])

add("s_agent_loose", ["agent", "proto", "diag_loose"], S(AGENT),
    gw(), ask_stream=[["answer", "好的：" + J({"action": "tool_call", "tool": "read",
                                                  "arguments": {"path": "a"}}) + " 完毕"]])

add("s_agent_gate_draft", ["agent", "gate", "draft_marker"], S(AGENT),
    gw(), ask_stream=[["reasoning", "意图分析：我要读文件 " + J({"action": "tool_call",
                                                                          "tool": "read",
                                                                          "arguments": {"path": "a"}}) + " 结束"], ["answer", "答"]])

add("s_agent_gate_split", ["agent", "gate", "pending"], S(AGENT),
    gw(), ask_stream=[["reasoning", "意图：" + J({"action": "tool_call", "tool": "read",
                                                   "arguments": {"path": "a"}})[:20]],
                     ["reasoning", J({"action": "tool_call", "tool": "read",
                                      "arguments": {"path": "a"}})[20:] + " 尾巴"], ["answer", "答"]])

add("s_agent_gate_cut", ["agent", "gate", "cap"], S(AGENT),
    gw(), ask_stream=[["reasoning", "字" * 50000], ["answer", "答"]])

add("s_agent_gate_astral", ["agent", "gate", "astral"], S(AGENT),
    gw(), ask_stream=[["reasoning", EMOJI * 40], ["answer", "答"]])

add("s_agent_reasoning_only", ["agent", "reasoning", "empty_answer"], S(AGENT),
    gw(), ask_stream=[["reasoning", "只有思考"]])

add("s_agent_empty_answer", ["agent", "proto", "empty_answer", "speed_ok_false"], S(AGENT),
    gw(), ask_stream=[["answer", ""]])

# ── ④ 压缩轻量路径（流式）───────────────────────────────────────────
add("s_compact", ["compact", "kind_summary"],
    S(J({"model": "polymas", "tools": TOOLS, "messages": [m("user", COMPACT)]})),
    gw(), ask_stream=[["answer", "摘要内容"]],
    env={"POLYMAS_COMPACT_LITE": "1"})

add("s_compact_reasoning", ["compact", "kind_summary", "reasoning"], 
    S(J({"model": "polymas", "tools": TOOLS, "messages": [m("user", COMPACT)]})),
    gw(), ask_stream=[["reasoning", "想"], ["answer", "摘要"]],
    env={"POLYMAS_COMPACT_LITE": "1"})

add("s_compact_off", ["compact", "compact_off"], 
    S(J({"model": "polymas", "tools": TOOLS, "messages": [m("user", COMPACT)]})),
    gw(), ask_stream=[["answer", "{\"action\":\"final\",\"content\":\"答\"}"]])

# ── ⑤ 上游异常 / 客户端断开 ──────────────────────────────────────────
add("s_up_raise", ["err", "up_err", "err_frame", "status_502"], S(PLAIN),
    gw(), ask_stream={"raise": {"py": "RuntimeError", "msg": "上游 500"}})

add("s_up_raise_long", ["err", "up_err", "err_trunc"], S(PLAIN),
    gw(), ask_stream={"raise": {"py": "RuntimeError", "msg": "长" * 400}})

add("s_up_raise_mid", ["err", "up_err", "mid_stream"], S(PLAIN),
    gw(), ask_stream=[["reasoning", "想"], ["answer", "半截"]],
    ask_stream_raise_at=2, ask_stream_raise={"py": "ValueError", "msg": "中途炸"})

add("s_up_raise_agent", ["err", "up_err", "agent"], S(AGENT),
    gw(), ask_stream={"raise": {"py": "RuntimeError", "msg": "上游 500"}})

add("s_gone_early", ["err", "client_gone", "status_499"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 200]], break_at_write=1)

add("s_gone_mid", ["err", "client_gone", "status_499"], S(PLAIN),
    gw(), ask_stream=[["reasoning", "想"], ["answer", "字" * 200]], break_at_write=2)

add("s_gone_final", ["err", "client_gone", "swallowed"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]], break_at_write=2)

add("s_gone_reset", ["err", "client_gone", "py_name"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 200]], break_at_write=1,
    break_py="ConnectionResetError")

add("s_gone_long_msg", ["err", "client_gone", "err_trunc"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 200]], break_at_write=1,
    break_msg="断" * 200)

add("s_gone_agent", ["err", "client_gone", "agent"], S(AGENT),
    gw(), ask_stream=[["answer", J({"action": "tool_call", "tool": "read",
                                        "arguments": {"path": "a"}})]], break_at_write=1)

# ── ⑥ 心跳（脚本化，不靠真 sleep）───────────────────────────────────
add("s_hb_off", ["heartbeat", "hb_off"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]])

add("s_hb_on_plain", ["heartbeat", "hb_on"], S(PLAIN),
    gw(), ask_stream=[["answer", "字" * 200]], heartbeats_after=[1],
    env={"POLYMAS_HEARTBEAT": "5"})

add("s_hb_on_agent", ["heartbeat", "hb_on", "agent"], S(AGENT),
    gw(), ask_stream=[["reasoning", "想"], ["answer", "{\"action\":\"final\",\"content\":\"答\"}"]],
    heartbeats_after=[1, 2], env={"POLYMAS_HEARTBEAT": "3"})

add("s_hb_zero", ["heartbeat", "hb_zero"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]], heartbeats_after=[1],
    env={"POLYMAS_HEARTBEAT": "0"})

add("s_hb_bad_env", ["heartbeat", "hb_bad_env"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]], heartbeats_after=[1],
    env={"POLYMAS_HEARTBEAT": "abc"})

# ── ⑦ 前置段早退（**不是** SSE）─────────────────────────────────────
add("s_auto_throw", ["early", "auto_throw"], S(PLAIN),
    gw(is_auto=True, resolve_auto={"raise": "选路炸了"})),

add("s_resolve_throw", ["early", "resolve_throw"], S(PLAIN),
    gw(resolve={"raise": "课程不存在"})),

add("s_seam_bad_json", ["seam", "post_bad_json"], "{ x", gw()),

add("s_seam_tools_str", ["seam", "post_tools_bad"],
    J({"tools": "nope", "stream": True, "messages": [m("user", "q")]}), gw())

add("s_seam_401", ["seam", "auth_401"], S(PLAIN), gw(), api_key="KEY123")

add("s_seam_404", ["seam", "post_not_found"], "{}", gw(), path="/v1/other")

add("s_seam_nonobj", ["seam", "post_non_object"], "[1,2]", gw())

# ── ⑧ cleanTime / 泳道 / auto ────────────────────────────────────────
add("s_ct_agent", ["clean_time", "ct_agent"], S(AGENT),
    gw(), ask_stream=[["answer", "答"]], env={"POLYMAS_CLEAN_TIME": "agent"})

add("s_ct_always", ["clean_time", "ct_always"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]], env={"POLYMAS_CLEAN_TIME": "always"})

add("s_auto_ok", ["auto", "auto_ok"],
    S(J({"model": "polymas-auto", "messages": [m("user", "q")]})),
    gw(is_auto=True, resolve_auto=["自动课", "qwen3.7-max"]),
    ask_stream=[["answer", "答"]])

LANE_ENV = {"POLYMAS_AGENT_LANE_MODEL": "1"}
LANE_MSGS = [m("user", "读"),
             m("assistant", None, tool_calls=[
                 {"id": "c0", "type": "function",
                  "function": {"name": "read", "arguments": "{}"}}]),
             m("tool", "内容", tool_call_id="c0"),
             m("user", "继续")]

add("s_lane_takeover", ["lane", "lane_takeover", "auto_flag_2"], 
    S(J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS})),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane=["泳道课", "lane-model"]),
    ask_stream=[["answer", "答"]], env=LANE_ENV)

add("s_lane_resolve_throw", ["lane", "lane_log"], 
    S(J({"model": "polymas/课A/gpt", "tools": TOOLS, "messages": LANE_MSGS})),
    gw(split_model=["课A", "gpt"], course_model_codes=["m1"],
       resolve_auto_lane={"raise": "泳道炸了"}),
    ask_stream=[["answer", "答"]], env=LANE_ENV)

# ── ⑨ messages 里的非 dict（两边都必须抛）────────────────────────────
add("s_msg_nondict", ["raise", "msg_nondict"], 
    S(J({"model": "polymas", "messages": ["不是字典"]})),
    gw(), ask_stream=[["answer", "答"]])

add("s_msg_string", ["raise", "msg_not_list"], 
    S(J({"model": "polymas", "messages": "abc"})),
    gw(), ask_stream=[["answer", "答"]])

# ── ⑩ trace / 上游模型 / 其它 ───────────────────────────────────────
add("s_trace_reasoning", ["trace", "trace_reasoning"], S(PLAIN),
    gw(), ask_stream=[["reasoning", "想一"], ["reasoning", "想二"], ["answer", "答"]])

add("s_trace_none", ["trace", "trace_none"], S(PLAIN),
    gw(), ask_stream=[["answer", "答"]])

add("s_upstream_default", ["upstream", "default_model"], S(PLAIN),
    gw(split_model=["课", ""]), ask_stream=[["answer", "答"]])

add("s_model_null", ["model", "model_null"], 
    S(J({"model": None, "messages": [m("user", "q")]})),
    gw(), ask_stream=[["answer", "答"]])

add("s_fwd_on", ["forward_system", "fwd_on"], 
    S(J({"model": "polymas", "tools": TOOLS,
             "messages": [m("system", "你是助手"), m("user", "q")]})),
    gw(), ask_stream=[["answer", "{\"action\":\"final\",\"content\":\"答\"}"]],
    env={"POLYMAS_FORWARD_SYSTEM": "1"})

add("s_inject_on", ["inject_env", "env_calls"], 
    S(J({"model": "polymas", "tools": TOOLS,
             "messages": [m("system", "<env>\nWorking directory: /tmp\n</env>"),
                           m("user", "q")]})),
    gw(), ask_stream=[["answer", "{\"action\":\"final\",\"content\":\"答\"}"]],
    env={"POLYMAS_INJECT_ENV": "1"})

# ── ⑪ 变异测试抓出来的盲区（2026-12-06）─────────────────────────────
# ① HOLD 切片必须按**码点**：>64 码点的 astral 才测得出「码元 vs 码点」
add("s_plain_hold_astral_100", ["plain", "hold", "astral", "codepoint", "hold_astral_split"],
    S(PLAIN), gw(), ask_stream=[["answer", EMOJI * 100]])

# ② head（不是 tail）里带平台装饰 ⇒ 剥装饰必须在 head 上也生效
add("s_plain_hold_decor_head", ["plain", "hold", "decor_head"], S(PLAIN),
    gw(), ask_stream=[["answer", DECOR + "字" * 100]])

# ③ prompt_chars / tokens_in 必须按码点 ⇒ question 里要有 astral
add("s_astral_question", ["plain", "astral", "prompt_chars_codepoint"],
    S(J({"model": "polymas", "messages": [m("user", "问题" + EMOJI * 5)]})),
    gw(), ask_stream=[["answer", "答"]])

add("s_astral_question_agent", ["agent", "astral", "prompt_chars_codepoint"],
    S(J({"model": "polymas", "tools": TOOLS,
         "messages": [m("user", "读 " + EMOJI * 5)]})),
    gw(), ask_stream=[["answer", "{\"action\":\"final\",\"content\":\"答\"}"]])

# ④ 协议模式的思考块也要剥平台装饰
add("s_agent_reasoning_decor", ["agent", "reasoning", "decor"], S(AGENT),
    gw(), ask_stream=[["reasoning", DECOR + "思考"],
                      ["answer", "{\"action\":\"final\",\"content\":\"答\"}"]])

# ⑤ 协议模式多块思考 ⇒ t_first_r / t_last_r / think_ms
#    ⚠️ 块长必须 > 闸门 hold=32，否则 feed() 一直按着不放 ⇒ t_first_r 永不置位
#    （2026-12-06 变异测试抓到的盲区：原先用 2 字块 ⇒ 变异逃逸）
add("s_agent_reasoning_two", ["agent", "reasoning", "think_ms", "gate_hold"], S(AGENT),
    gw(), ask_stream=[["reasoning", "字" * 40], ["reasoning", "字" * 40],
                      ["answer", "{\"action\":\"final\",\"content\":\"答\"}"]])

# ⑥ Python 真值判定：**0.0 也算 falsy** ⇒ think_ms / gap_ms / first_r_ms 必须是 None
ZERO = [0.0] * 40
add("s_zero_clock", ["zero_clock", "falsy_zero", "think_ms", "gap_ms", "first_r_ms"],
    S(PLAIN), gw(), ask_stream=[["reasoning", "想"], ["answer", "答"]],
    now_seq=ZERO)

add("s_zero_clock_agent", ["zero_clock", "falsy_zero", "agent"], S(AGENT),
    gw(), ask_stream=[["reasoning", "想"],
                      ["answer", "{\"action\":\"final\",\"content\":\"答\"}"]],
    now_seq=ZERO)

# ⑦ `if not text` 是 Python 真值：空数组 falsy（JS 的 ![] 是 false）
add("s_reasoning_empty_list", ["reasoning", "falsy_list", "py_truthy"], S(PLAIN),
    gw(), ask_stream=[["reasoning", []], ["answer", "答"]])

# ⑧ 协议分支的 `if not text` 也是 Python 真值（空数组 falsy）
add("s_agent_reasoning_empty_list", ["agent", "reasoning", "falsy_list", "py_truthy"],
    S(AGENT), gw(), ask_stream=[["reasoning", []],
                                 ["answer", "{\"action\":\"final\",\"content\":\"答\"}"]])

# ⑨ loose_json 只有「①②③④ 全败、⑤ 宽松兜底救回来」才置位（尾逗号）
add("s_agent_loose_trailing", ["agent", "proto", "diag_loose"], S(AGENT),
    gw(), ask_stream=[["answer",
                      "{\"action\":\"tool_call\",\"tool\":\"read\",\"arguments\":{\"path\":\"a\",}}"]])
# ── 时钟：帧函数也读 ⇒ 必须够长；精确二进制分数避免浮点噪声 ─────────
now_seq = [1700000000.5 + 0.25 * i for i in range(400)]

FIX = {
    "now_seq": now_seq,
    "now_ns": "1700000000123456789",
    "facts": {"Working directory": "/tmp/x", "Platform": "linux"},
    "caps": {"gh": True, "git": True},
    "rendered": "\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n- 当前工作目录：/tmp/x\n",
    "cases": cases,
}

io.open(OUT, "w", encoding="utf-8").write(json.dumps(FIX, ensure_ascii=False, indent=1))
print("生成 %d 条 stream 用例 -> %s" % (len(cases), OUT))
