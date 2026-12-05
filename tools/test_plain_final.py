#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_plain_final.py —— POLYMAS_PLAIN_FINAL 的离线判据（打桩上游，不触网）。

⭐ 为什么（2026-12-05 用户授权）：上游被逼把最终回答包进
   final 外壳 ⇒ 今日 346 条里 loose_json 6 条（全是 6~9 千字长文本转义出错）
   + truncated 5 条（正文只有 58~70 字）。而 final 的 JSON 包装完全没必要：
   没有工具调用 ⇒ 整段正文就是最终回答。

⚠️ 期望值全部硬编码在本文件里（纪律①）；判据打在客户端 SSE 上（纪律⑥）；
   每条判据都做过变异测试（改坏被测对象 ⇒ 必须红）。

跑法：python3 tools/test_plain_final.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②

import polymas_agent as A  # noqa: E402
import polymas_openai as P  # noqa: E402

FAILED: list[str] = []
ENV = "POLYMAS_PLAIN_FINAL"
ENVS = ("POLYMAS_PLAIN_FINAL", "POLYMAS_TOOL_WORDING", "POLYMAS_TOOL_ORDER",
        "POLYMAS_AGENT_SOFT_PROTOCOL", "POLYMAS_TOOL_FENCE", "POLYMAS_TOOL_BLOCK_AT",
        "POLYMAS_AGENT_TOOL_HINT", "POLYMAS_BRACKET_COMPLETE",
        "POLYMAS_QUEST_REAL_USER", "POLYMAS_AGENT_EXTRA_PROMPT")

Q = chr(34)
F3 = chr(96) * 3


def setenv(**kw):
    for k in ENVS:
        os.environ.pop(k, None)
    for k, v in kw.items():
        os.environ[k] = v


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + str(detail)[:200])
    if not cond:
        FAILED.append(name)


TOOLS = [{"type": "function", "function": {
    "name": "shell", "description": "跑命令",
    "parameters": {"type": "object", "properties": {"command": {"type": "string"}},
                   "required": ["command"]}}},
    {"type": "function", "function": {
    "name": "read", "description": "读文件",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]
ALLOWED = ["shell", "read"]

# ── 硬编码的期望（纪律①：绝不从被测模块的常量取）──────────────────────
FINAL_LINE = ("{" + Q + "action" + Q + ": " + Q + "final" + Q + ", "
              + Q + "content" + Q + ": " + Q + "最终回答" + Q + "}")
TOOL_LINE = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
             + Q + "tool" + Q + ": " + Q + "shell" + Q + ", "
             + Q + "arguments" + Q + ": {...}}")
REQ_JSON = "直接输出 JSON 本身"
PLAIN_WORD = "不调工具 ⇒ **直接写回答正文**。"
SOFT_WORD = "不需要看任何东西 ⇒ **直接写回答正文**。"
OLD_PLAIN = "直接用自然语言写回答正文"
BANNED_CONTENT_FIELD = "不要写 content 字段"
FENCE_BAN = "不要加代码块"
BANNED_SHELL = "不要把整段回答包成 JSON 外壳"
JSON_OK_MARKERS = ("要调工具", "调用方", "tool_call")
NO_JSON_NOTE = "不调工具时直接写回答正文"
CALLER = "调用方"
ACTION_FINAL = "action=final"
TAIL_OFF = "够了就输出最终回答（action=final）"
TAIL_ON = "够了就直接写最终回答"
TRIGGER_PATH = "路径"
TRIGGER_FILE = "文件名"

PROSE = "## 结论" + chr(10) + "已经弄好了。"
PROSE_CONTENT = ("举例：写成 {" + Q + "content" + Q + ": " + Q + "x" + Q
                 + "} 就行。")
LEGACY = ("{" + Q + "action" + Q + ": " + Q + "final" + Q + ", "
          + Q + "content" + Q + ": " + Q + "搞定" + Q + "}")
LEGACY_TAIL = "好的，结论如下。" + chr(10) + LEGACY
LEGACY_FENCED = F3 + "json" + chr(10) + LEGACY + chr(10) + F3
CALL = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
        + Q + "tool" + Q + ": " + Q + "shell" + Q + ", "
        + Q + "arguments" + Q + ": {" + Q + "command" + Q + ": " + Q + "date" + Q + "}}")
TRUNC_CALL = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
              + Q + "tool" + Q + ": " + Q + "shell" + Q + ", "
              + Q + "arguments" + Q + ": {" + Q + "command" + Q + ": " + Q + "rm -rf } /")
BAD_NAME = ("{" + Q + "action" + Q + ": " + Q + "tool_call" + Q + ", "
            + Q + "tool" + Q + ": " + Q + "rm_rf" + Q + ", "
            + Q + "arguments" + Q + ": {}}")
TRUNC_FINAL = ("{" + Q + "action" + Q + ": " + Q + "final" + Q + ", "
               + Q + "content" + Q + ": " + Q + "结论：搞定")

EXPECT_LEGACY = "搞定"
EXPECT_TRUNC_FINAL = "结论：搞定"
EXPECT_MANGLED = "x"
NOTE_TRUNC = "拆成几次较短的调用"
NOTE_NOT_DISPATCHED = "未派发"
SHELL_NAME = "shell"
DATE_ARG = "date"

MSGS_TAIL = [{"role": "user", "content": "看看 /home/user 下有什么"},
            {"role": "assistant", "content": "好"},
            {"role": "tool", "content": "a.txt"}]
MSGS = [{"role": "user", "content": "看看 /home/user 下有什么"}]


def ins(**kw):
    setenv(**kw)
    return A.tool_instructions(TOOLS)


def parse(text, **kw):
    setenv(**kw)
    d: dict = {}
    k, v = A.parse_agent_reply_safe(text, ALLOWED, d)
    return k, v, d


def quest(**kw):
    setenv(**kw)
    return A.build_agent_question(MSGS_TAIL, TOOLS, "继续", forward_system=False)


def json_outside_tool_lines(text):
    """纪律①：期望硬编码 —— 我们的协议里，JSON 只许出现在工具调用相关的行。"""
    bad = []
    for line in text.splitlines():
        if line.startswith("- "):
            continue
        if ("JSON" in line) or ("action=" in line):
            if not any(m in line for m in JSON_OK_MARKERS):
                bad.append(line)
    return bad


print("[1] 缺省关 ⇒ 生产逐字不变（现状）")
i_off = ins()
check("1.1 缺省：提示词含 final 外壳样例", FINAL_LINE in i_off, repr(i_off[-120:]))
check("1.2 缺省：含「直接输出 JSON 本身」", REQ_JSON in i_off)
check("1.3 缺省：严格版禁止句在", "不许**直接输出 action=final" in i_off)
check("1.4 缺省：tool_tail 句写 action=final", TAIL_OFF in quest())
k, v, d = parse(PROSE_CONTENT)
check("1.5 缺省：散文里的 content 键会被解出来（现状）", v == EXPECT_MANGLED, repr(v))

print("[2] 开关开 ⇒ 提示词不再逼 final 的 JSON")
i_on = ins(POLYMAS_PLAIN_FINAL="1")
check("2.1 开：不含 final 外壳样例", FINAL_LINE not in i_on, repr(i_on[-160:]))
check("2.2 开：不含「直接输出 JSON 本身」", REQ_JSON not in i_on)
check("2.3 开：tool_call 样例仍在", TOOL_LINE in i_on)
check("2.4 开：写明直接写回答正文", PLAIN_WORD in i_on)
check("2.5 开：仍写明工具由调用方执行", CALLER in i_on)
check("2.6 开：仍保留触发条件（路径/文件名）",
      TRIGGER_PATH in i_on and TRIGGER_FILE in i_on)
check("2.7 开：全文不再出现 action=final", ACTION_FINAL not in i_on, repr(i_on))
check("2.8 开：no_tools 追加了「不调工具时直接写回答正文」", NO_JSON_NOTE in i_on)
i_on_soft = ins(POLYMAS_PLAIN_FINAL="1", POLYMAS_AGENT_SOFT_PROTOCOL="1")
check("2.9 开+软化：也不出现 action=final", ACTION_FINAL not in i_on_soft)
check("2.10 开+软化：保留触发条件", TRIGGER_PATH in i_on_soft)
q_on = quest(POLYMAS_PLAIN_FINAL="1")
check("2.11 开：tool_tail 句改成直接写最终回答", TAIL_ON in q_on)
check("2.12 开：整条提问不再出现 action=final", ACTION_FINAL not in q_on)
# ⭐ 2026-12-05 文案方案1（用户指出「已经自然语言了还约束」）：
#   删掉有害的「不要加代码块」（会禁掉回答里合法的代码块）+ 冗余的「不要写 content 字段」
check("2.13 开：不再写「不要写 content 字段」", BANNED_CONTENT_FIELD not in i_on, repr(i_on[-160:]))
check("2.14 开：「不要加代码块」只剩工具 JSON 那一句（回答正文不再被禁代码块）",
      i_on.count(FENCE_BAN) == 1, "count=" + str(i_on.count(FENCE_BAN)))
check("2.15 开：旧的自然语言长句已换掉", OLD_PLAIN not in i_on)
check("2.16 开+软化：软化臂也是新文案",
      SOFT_WORD in i_on_soft and BANNED_CONTENT_FIELD not in i_on_soft
      and i_on_soft.count(FENCE_BAN) == 1,
      "soft=" + str(SOFT_WORD in i_on_soft) + " fence=" + str(i_on_soft.count(FENCE_BAN)))
# ⭐ 2026-12-05 用户拍板：上游本身就是普通问答 ⇒ 不需要问 JSON 的地方一个字都不提 JSON
check("2.17 开：JSON 只出现在工具调用相关的行",
      json_outside_tool_lines(i_on) == [],
      repr(json_outside_tool_lines(i_on))[:200])
check("2.18 开：不再提「不要把整段回答包成 JSON 外壳」", BANNED_SHELL not in i_on)
check("2.19 开+软化：JSON 也只出现在工具调用相关的行",
      json_outside_tool_lines(i_on_soft) == [],
      repr(json_outside_tool_lines(i_on_soft))[:200])
check("2.20 开：整条提问里 JSON 也只在工具调用相关的行",
      json_outside_tool_lines(q_on) == [],
      repr(json_outside_tool_lines(q_on))[:200])

print("[3] 开关开 ⇒ 解析（客户端可见结果）")
k, v, d = parse(PROSE, POLYMAS_PLAIN_FINAL="1")
check("3.1 纯散文逐字返回", k == "text" and v == PROSE, repr(v))
check("3.2 记了 plain_final", d.get("plain_final") is True, str(d))
k, v, d = parse(PROSE_CONTENT, POLYMAS_PLAIN_FINAL="1")
check("3.3 散文里的 content 键不再被解出来（逐字）", v == PROSE_CONTENT, repr(v))
k, v, d = parse(LEGACY, POLYMAS_PLAIN_FINAL="1")
check("3.4 老式 final 外壳仍认", k == "text" and v == EXPECT_LEGACY, repr(v))
check("3.5 记了 plain_final_legacy", d.get("plain_final_legacy") is True, str(d))
k, v, d = parse(LEGACY_TAIL, POLYMAS_PLAIN_FINAL="1")
check("3.6 散文在前的外壳仍认", v == EXPECT_LEGACY, repr(v))
k, v, d = parse(LEGACY_FENCED, POLYMAS_PLAIN_FINAL="1")
check("3.7 围栏包裹的外壳仍认", v == EXPECT_LEGACY, repr(v))
k, v, d = parse(CALL, POLYMAS_PLAIN_FINAL="1")
check("3.8 正常工具调用仍派发", k == "calls" and v and v[0][0] == SHELL_NAME, str(v))
k, v, d = parse(TRUNC_CALL, POLYMAS_PLAIN_FINAL="1")
check("3.9 截断的工具调用仍然拦截", k == "text", k)
check("3.10 拦截提示含硬编码片段", NOTE_TRUNC in v, repr(v))
check("3.11 半截命令没外泄", "rm -rf" not in v, repr(v))
k, v, d = parse(BAD_NAME, POLYMAS_PLAIN_FINAL="1")
check("3.12 白名单外工具名不派发", k == "text", k)
check("3.13 明说未派发", NOTE_NOT_DISPATCHED in v, repr(v))
check("3.14 裸 JSON 没泄给客户端", "rm_rf" not in v, repr(v))
k, v, d = parse(TRUNC_FINAL, POLYMAS_PLAIN_FINAL="1")
check("3.15 截断的 final 仍救回正文", v == EXPECT_TRUNC_FINAL, repr(v))


# ── 端到端：真 Handler + 真 HTTP + 桩上游（纪律⑤⑥）───────────────────
class FakeUp:
    def __init__(self, events):
        self._events = events
        self.cfg = types.SimpleNamespace(user_nid="u1")

    def _take_clean_time(self):
        return ""

    def _build_chat_body(self, app_code, question, model, clean_time=""):
        return P.Upstream._build_chat_body(self, app_code, question, model, clean_time)

    def _chat_events(self, body, timeout=None):
        for kind, text in self._events:
            yield (kind, text)

    def chat(self, app_code, question, model, timeout=None):
        ans = "".join(t for k, t in self._events if k == "answer")
        return (ans, "", "")


class E2EGW(P.Gateway):
    def __init__(self, events):
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.up = FakeUp(events)

    def resolve(self, course):
        return {"kind": "course", "courseId": "1",
                "courseName": "网络空间安全导论", "botNid": "1",
                "conversationId": "1", "appCode": "app"}

    def is_auto(self, model):
        return False

    def split_model(self, model):
        return ("网络空间安全导论", "kimi-k3.1-pro")

    def _breaker_open(self):
        return False

    def _breaker_ok(self):
        pass

    def _timeout_for(self, n):
        return 60

    def _take_clean_time(self):
        return ""

    def _forward_clean_time(self, ct):
        pass

    def _trace(self, kind, text, extra=None):
        pass


def _serve(gw):
    class H(P.Handler):
        pass
    H.gw = gw

    class _S(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = _S(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d" % srv.server_address[1], srv


def run_case(events, payload):
    gw = E2EGW(events)
    url, srv = _serve(gw)
    try:
        req = urllib.request.Request(url + "/v1/chat/completions",
                                     data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
    finally:
        srv.shutdown()
        srv.server_close()
    return raw


def collect(raw):
    """客户端真正收到的东西：正文 / 工具调用 / finish_reason。"""
    content = ""
    calls = []
    finish = ""
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line or line == "[DONE]":
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        for ch in obj.get("choices") or []:
            delta = ch.get("delta") or ch.get("message") or {}
            c = delta.get("content")
            if c:
                content += c
            for tc in delta.get("tool_calls") or []:
                fn = tc.get("function") or {}
                calls.append((fn.get("name") or "", fn.get("arguments") or ""))
            fr = ch.get("finish_reason")
            if fr:
                finish = fr
    return content, calls, finish


def e2e(answer_text, **kw):
    setenv(**kw)
    raw = run_case([("answer", answer_text)],
                   {"model": "polymas", "stream": True,
                    "messages": MSGS, "tools": TOOLS})
    return collect(raw)


ON = {ENV: "1"}
print("[4] 端到端（真 Handler + 真 HTTP + 桩上游）")
c, calls, fin = e2e(PROSE_CONTENT, **ON)
check("4.1 开：客户端拿到的正文逐字等于上游原文", c == PROSE_CONTENT, repr(c))
c, calls, fin = e2e(PROSE, **ON)
check("4.2 开：纯散文逐字到客户端", c == PROSE, repr(c))
check("4.3 开：finish_reason=stop", fin == "stop", fin)
c, calls, fin = e2e(LEGACY, **ON)
check("4.4 开：老式外壳不会泄给客户端", c == EXPECT_LEGACY, repr(c))
check("4.5 开：正文里没有 action 外壳", "action" not in c, repr(c))
c, calls, fin = e2e(CALL, **ON)
name = "".join(n for n, _ in calls)
args = "".join(a for _, a in calls)
check("4.6 开：工具调用仍派发到客户端", name == SHELL_NAME, repr(calls))
check("4.7 开：参数完整", DATE_ARG in args, repr(args))
check("4.8 开：finish_reason=tool_calls", fin == "tool_calls", fin)
c, calls, fin = e2e(BAD_NAME, **ON)
check("4.9 开：白名单外工具名不派发", not calls, repr(calls))
check("4.10 开：正文明说未派发", NOTE_NOT_DISPATCHED in c, repr(c))
check("4.11 开：裸 JSON 没泄给客户端", "rm_rf" not in c, repr(c))
c, calls, fin = e2e(PROSE_CONTENT)
check("4.12 对照（缺省关）：同一条答复会被改写成 x", c == EXPECT_MANGLED, repr(c))

print("")
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")