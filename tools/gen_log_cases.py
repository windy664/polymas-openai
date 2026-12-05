#!/usr/bin/env python3
"""tools/gen_log_cases.py —— 生成 tools/fixtures/log_cases.json（阶段 4a 日志层用例）。

⭐ 用例**一次生成、产物入库**（CI 不需要重跑本脚本）。
⭐ 覆盖 polymas_log 的全部 12 个入口：default_path / content_enabled / full_enabled /
   incoming_path / _scale / _shape / _human / _rotate / event / request /
   summarize_body / incoming。
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "log_cases.json")

BASE_ENV = {
    "POLYMAS_LOG_FILE": "__DIR__/requests.jsonl",
    "POLYMAS_REQLOG_FILE": "__DIR__/requests_in.jsonl",
    "HOME": "__DIR__/home",
}

BODY = {
    "model": "polymas/网络空间安全导论/glm-5.3",
    "messages": [
        {"role": "system", "content": "S" * 100},
        {"role": "user", "content": "帮我看看这个项目"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "1", "type": "function",
                         "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "content": "T" * 50, "tool_call_id": "1"},
    ],
    "tools": [
        {"type": "function", "function": {"name": "read", "description": "d",
                                         "parameters": {}}},
        {"type": "function", "function": {"name": "edit", "description": "d",
                                         "parameters": {}}},
    ],
    "stream": True,
    "temperature": 0.7,
    "tool_choice": "auto",
    "max_tokens": 4096,
}

cases = []


def add(cid, kind, covers, **kw):
    c = {"id": cid, "kind": kind, "covers": covers}
    c.update(kw)
    cases.append(c)


# ── 路径与开关 ──
add("dp_base", "default_path", ["dp_env"], env={})
add("dp_explicit", "default_path", ["dp_env"], env={"POLYMAS_LOG_FILE": "__DIR__/x.jsonl"})
add("dp_off", "default_path", ["dp_off"], env={"POLYMAS_LOG_FILE": "off"})
add("dp_none", "default_path", ["dp_off"], env={"POLYMAS_LOG_FILE": "none"})
add("dp_dash", "default_path", ["dp_off"], env={"POLYMAS_LOG_FILE": "-"})
add("dp_empty", "default_path", ["dp_default"], env={"POLYMAS_LOG_FILE": ""})
add("ce_1", "content_enabled", ["content"], env={"POLYMAS_LOG_CONTENT": "1"})
add("ce_0", "content_enabled", ["content"], env={"POLYMAS_LOG_CONTENT": "0"})
add("ce_empty", "content_enabled", ["content"], env={"POLYMAS_LOG_CONTENT": ""})
add("ce_yes", "content_enabled", ["content"], env={"POLYMAS_LOG_CONTENT": "yes"})
add("fe_1", "full_enabled", ["full"], env={"POLYMAS_REQLOG_FULL": "1"})
add("fe_0", "full_enabled", ["full"], env={"POLYMAS_REQLOG_FULL": "0"})
add("fe_empty", "full_enabled", ["full"], env={"POLYMAS_REQLOG_FULL": ""})
add("ip_base", "incoming_path", ["ip_env"], env={})
add("ip_off", "incoming_path", ["ip_off"], env={"POLYMAS_REQLOG_FILE": "off"})
add("ip_explicit", "incoming_path", ["ip_env"], env={"POLYMAS_REQLOG_FILE": "__DIR__/in.jsonl"})

# ── _scale / _shape ──
for v in (0, 1, 999, 1000, 9999, 10000, 12345, 199670, -5):
    add("scale_%d" % (v + 100000), "scale", ["scale"], value_json=json.dumps(v))
for i, v in enumerate(["hello", [{"type": "text"}],
                       [{"type": "image_url"}, {"type": "text"}],
                       None, 123, [1, 2], {"a": 1}]):
    add("shape_%d" % i, "shape", ["shape"], value_json=json.dumps(v, ensure_ascii=False))

# ── _human ──
add("hu_event", "human", ["human_event"],
    rec_json=json.dumps({"event": "startup", "port": 8402, "skip": None, "blank": ""}))
add("hu_req_full", "human", ["human_request"],
    rec_json=json.dumps({
        "event": "request", "ok": 1, "model": "polymas", "upstream": "qwen3.7-max",
        "ms": 1500, "first_r_ms": 200, "think_ms": 3000, "prompt_chars": 199670,
        "tokens_in": 10, "tokens_out": 20, "reasoning_chars": 5000,
        "status": 200, "tool_calls": 1, "auto": 0, "ct": 1, "agent": 1,
        "stream": 1, "finish": "tool_calls"}))
add("hu_req_same", "human", ["human_same_model"],
    rec_json=json.dumps({"event": "request", "ok": 1, "model": "m", "upstream": "m",
                         "ms": 0, "prompt_chars": 0}))
add("hu_req_fail", "human", ["human_error"],
    rec_json=json.dumps({"event": "request", "ok": 0, "model": "m", "upstream": "u",
                         "ms": 120000, "status": 502,
                         "error": "TimeoutError: read timed out"}))
add("hu_req_cap", "human", ["human_cap"], cap=1000,
    rec_json=json.dumps({"event": "request", "ok": 1, "model": "m", "upstream": "u",
                         "ms": 100, "reasoning_chars": 5000}))
add("hu_req_nocap", "human", ["human_cap"], cap=None,
    rec_json=json.dumps({"event": "request", "ok": 1, "model": "m", "upstream": "u",
                         "ms": 100, "reasoning_chars": 5000}))
add("hu_req_notail", "human", ["human_empty_tail"],
    rec_json=json.dumps({"event": "request", "ok": 1}))

# ── _rotate ──
add("rot_below", "rotate", ["rotate_below"], target="a.jsonl", max_bytes=100, keep=3,
    files={"a.jsonl": "x" * 10})
add("rot_over", "rotate", ["rotate_over"], target="a.jsonl", max_bytes=100, keep=3,
    files={"a.jsonl": "x" * 200, "a.jsonl.1": "y" * 5})
add("rot_keep", "rotate", ["rotate_keep"], target="a.jsonl", max_bytes=100, keep=2,
    files={"a.jsonl": "x" * 200, "a.jsonl.1": "y" * 5, "a.jsonl.2": "z" * 5})
add("rot_missing", "rotate", ["rotate_missing"], target="none.jsonl", max_bytes=100, keep=3,
    files={})

# ── event / request ──
add("ev_fields", "event", ["event"], name="startup",
    fields_json=json.dumps({"port": 8402, "note": None, "tag": "x"}))
add("ev_nofile", "event", ["event_no_file"], name="boot", fields_json=json.dumps({"a": 1}),
    env={"POLYMAS_LOG_FILE": "off"})
add("rq_fields", "request", ["request"],
    fields_json=json.dumps({"model": "polymas", "upstream": "u", "ok": 1, "ms": 120,
                            "proto_broken": 0, "tool_names": ["read"],
                            "json_keys": ["action"], "proto_shape": None}))

# ── summarize_body ──
add("sum_body", "summarize", ["sum_body"], body_json=json.dumps(BODY, ensure_ascii=False))
add("sum_empty", "summarize", ["sum_empty"], body_json=json.dumps({}))
add("sum_nondict", "summarize", ["sum_nondict"], body_json=json.dumps([1, 2]))
add("sum_content", "summarize", ["sum_preview"], body_json=json.dumps(BODY, ensure_ascii=False),
    env={"POLYMAS_LOG_CONTENT": "1"})
#: ⭐ 变异测试抓到的盲区：上面的 system 只有 100 字 ⇒ 截断 200 与 100 结果一样
#:   ⇒ 必须有一条**超过 200 字**的用例，否则「截断长度」这个分支永远测不到
LONG_BODY = json.loads(json.dumps(BODY))
LONG_BODY["messages"][0]["content"] = "A" * 300
add("sum_preview_long", "summarize", ["sum_preview_len"],
    body_json=json.dumps(LONG_BODY, ensure_ascii=False),
    env={"POLYMAS_LOG_CONTENT": "1"})

# ── incoming ──
add("inc_body", "incoming", ["inc"], body_json=json.dumps(BODY, ensure_ascii=False),
    extra_json=json.dumps({"agent": 1}))
add("inc_full", "incoming", ["inc_full"], body_json=json.dumps(BODY, ensure_ascii=False),
    env={"POLYMAS_REQLOG_FULL": "1"})
add("inc_off", "incoming", ["inc_off"], body_json=json.dumps(BODY, ensure_ascii=False),
    env={"POLYMAS_REQLOG_FILE": "off"})

io.open(OUT, "w", encoding="utf-8").write(
    json.dumps({"base_env": BASE_ENV, "cases": cases}, ensure_ascii=False, indent=1))
print("生成 %d 条日志用例 -> %s" % (len(cases), OUT))
