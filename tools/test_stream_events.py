#!/usr/bin/env python3
'''test_stream_events.py —— 上游**非答复事件**不许静默丢 的离线自检（打桩上游，不触网）。

⭐ 为什么要有这条判据（2026-12-04 实测 23:34 两轮）：
   上游 0.47 秒返回**空流**（答复 0 字、思考 0 字）⇒ 网关的空答复保护正确触发，
   但**真实原因查不出来** —— 因为流式路径原来只认 answer / reasoning，
   上游的 error / OUT_COMPLETE 被**整个丢掉**（不进日志、不进 trace、不抛异常）。
   ⇒ 「上游报错」和「上游真的空流」在网关看来一模一样。
   ⇒ 现在：事件记进 trace + 日志，空答复时带进给客户端的说明里。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块的常量取期望）。
   · 被测对象是**真实的** Gateway.ask_stream / _guard_empty_stream，只桩上游。
   · 判据打在**用户可见的结果**上（客户端收到的那句说明里有没有真实原因）。

跑法：python3 tools/test_stream_events.py
'''
from __future__ import annotations

import contextlib
import io
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAILED.append(name)


# ── 硬编码的期望（不从被测模块取）──────────────────────────────────────
NOTE_PLAIN = "[网关] 上游这一轮没有返回任何内容，本轮未完成；请重试。"
ERR_PLAIN = "empty_answer: 上游未返回任何内容"
EV_ERR_TEXT = "oops~服务器开小差了"
EV_ERR_SUMMARY = "error=" + EV_ERR_TEXT
WARN_MARK = "上游非答复事件"
EV_MAX_LEN = 80


class StubUp:
    def __init__(self, events):
        self._events = events

    def _build_chat_body(self, app_code, question, model, clean_time=""):
        return {}

    def _chat_events(self, body, timeout=None):
        for kind, text in self._events:
            yield (kind, text)


class StubGW(P.Gateway):
    """只桩上游与外部依赖；**不调** super().__init__ ⇒ 顺带验懒建 _tls。"""

    def __init__(self, events):
        self.up = StubUp(events)
        self.traced = []

    def resolve(self, course):
        return {"kind": "hikeAiCourse", "appCode": "app"}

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
        self.traced.append((kind, text, extra))


class FakeFile:
    def __init__(self):
        self.writes = []

    def write(self, b):
        self.writes.append(b)

    def flush(self):
        pass


class FakeHandler:
    def __init__(self):
        self.wfile = FakeFile()


def drain(gw, course="c", question="q", model="kimi"):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = list(P.Gateway.ask_stream(gw, course, question, model))
    return out, buf.getvalue()


print("[1] 混合流：reasoning + answer + error + OUT_COMPLETE")
evs = [("reasoning", "think"), ("answer", "hello"),
       ("error", EV_ERR_TEXT), ("OUT_COMPLETE", "")]
gw = StubGW(evs)
out, printed = drain(gw)
check("1.1 只 yield answer/reasoning（事件不许混进答复流）",
      out[:2] == [("reasoning", "think"), ("answer", "hello")], str(out))
check("1.6 末尾带哨兵帧（把事件交给 handler）",
      out[-1] == ("__events__", [("error", EV_ERR_TEXT), ("OUT_COMPLETE", "")]),
      str(out[-1]))
evs_got = gw.take_stream_events()
check("1.2 事件被记下（硬编码期望）",
      evs_got == [("error", EV_ERR_TEXT), ("OUT_COMPLETE", "")], str(evs_got))
check("1.3 读走即清", gw.take_stream_events() == [])
check("1.4 trace 里带 events",
      len(gw.traced) == 1 and gw.traced[0][2].get("events") == [
          {"kind": "error", "text": EV_ERR_TEXT},
          {"kind": "OUT_COMPLETE", "text": ""}], str(gw.traced))
check("1.5 日志打了警告行", (WARN_MARK in printed) and (EV_ERR_SUMMARY in printed),
      repr(printed[:120]))

print("[2] 正常轮（只有 answer / reasoning）⇒ 零事件、不打警告")
gw2 = StubGW([("reasoning", "t"), ("answer", "a")])
out2, printed2 = drain(gw2)
check("2.1 正常 yield", out2[:2] == [("reasoning", "t"), ("answer", "a")], str(out2))
check("2.5 末尾哨兵帧为空", out2[-1] == ("__events__", []), str(out2[-1]))
check("2.2 没有事件", gw2.take_stream_events() == [])
check("2.3 trace 的 events 为空", gw2.traced[0][2].get("events") == [])
check("2.4 不打警告行", WARN_MARK not in printed2, repr(printed2[:80]))

print("[3] 事件文本归一：换行压成空格 + 截到 80 字")
long_txt = "x" * 200 + chr(10) + "y"
gw3 = StubGW([("error", long_txt), ("error", "line1" + chr(10) + "line2")])
drain(gw3)
got = gw3.take_stream_events()
check("3.1 长文本截到 80 字", len(got[0][1]) == EV_MAX_LEN, str(len(got[0][1])))
check("3.2 换行被压成空格", got[1][1] == "line1 line2", repr(got[1][1]))

print("[4] 不串轮：上一轮的事件不许带到下一轮")
gw4 = StubGW([("error", EV_ERR_TEXT)])
drain(gw4)
gw4.up = StubUp([("answer", "a")])
drain(gw4)
check("4.1 第二轮没有残留事件", gw4.take_stream_events() == [])
check("4.2 第二轮 trace 的 events 为空", gw4.traced[-1][2].get("events") == [])

print("[5] 空答复保护：把事件带进给客户端的说明")
h = FakeHandler()
emitted = []
err = P._guard_empty_stream(h, emitted, [("error", EV_ERR_TEXT)])
body = b"".join(h.wfile.writes).decode("utf-8", "replace")
check("5.1 返回串含硬编码的 empty_answer", ERR_PLAIN in err, repr(err))
check("5.2 返回串含事件摘要", EV_ERR_SUMMARY in err, repr(err))
check("5.3 客户端收到的说明里有真实原因",
      (NOTE_PLAIN in body) and (EV_ERR_SUMMARY in body), repr(body[:160]))
check("5.4 只写一帧", len(h.wfile.writes) == 1, str(len(h.wfile.writes)))

print("[6] 空答复保护：无事件时逐字不变")
h2 = FakeHandler()
emitted2 = []
err2 = P._guard_empty_stream(h2, emitted2, None)
body2 = b"".join(h2.wfile.writes).decode("utf-8", "replace")
check("6.1 返回串逐字等于硬编码", err2 == ERR_PLAIN, repr(err2))
check("6.2 说明逐字等于硬编码", (NOTE_PLAIN in body2) and (EV_ERR_SUMMARY not in body2),
      repr(body2[:120]))

print("[7] 已有内容 ⇒ 不触发")
h3 = FakeHandler()
err3 = P._guard_empty_stream(h3, ["已经有内容"], [("error", EV_ERR_TEXT)])
check("7.1 返回空串", err3 == "", repr(err3))
check("7.2 一个字节都不写", len(h3.wfile.writes) == 0)

print("[8] 开关关 ⇒ 不触发（回退路径）")
os.environ["POLYMAS_STREAM_EMPTY_GUARD"] = "0"
try:
    h4 = FakeHandler()
    err4 = P._guard_empty_stream(h4, [], [("error", EV_ERR_TEXT)])
    check("8.1 返回空串", err4 == "", repr(err4))
    check("8.2 一个字节都不写", len(h4.wfile.writes) == 0)
finally:
    os.environ.pop("POLYMAS_STREAM_EMPTY_GUARD", None)

print("[9] 摘要上限：最多 4 条、总长 200")
many = [("error", "e" + str(i)) for i in range(6)]
s = P._fmt_stream_events(many)
check("9.1 只取前 4 条", s.count("error=") == 4, repr(s))
check("9.2 总长不超过 200", len(s) <= 200, str(len(s)))

print("[10] 兼容性：桩网关没有 take_stream_events ⇒ 返回空")
check("10.1 返回空列表", P._take_stream_events(object()) == [])

print("[11] 端到端：真 Handler + 真心跳 + 上游只回 ERROR ⇒ 客户端必须看到真实原因")
import json as _json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

TOOLS_E2E = [{"type": "function", "function": {
    "name": "read", "description": "读文件",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]
UPSTREAM_ERR = "oops~服务器开小差了,请稍后重试"


class E2EGW(P.Gateway):
    """不覆盖 ask_stream ⇒ 走**真实**的流式实现（含哨兵帧）。"""

    def __init__(self, events):
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.up = StubUp(events)
        self.traced = []

    def resolve(self, course):
        return {"kind": "course", "courseId": "1", "courseName": "网络空间安全导论",
                "botNid": "1", "conversationId": "1", "appCode": "app"}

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
        self.traced.append((kind, text, extra))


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


def _post_content(url, payload):
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=_json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
    content = ""
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        data = line[6:].strip()
        if data == "[DONE]":
            continue
        try:
            ch = _json.loads(data)
        except Exception:
            continue
        for c in ch.get("choices") or []:
            d = c.get("delta") or {}
            if d.get("content"):
                content += d["content"]
    return content


gw_e2e = E2EGW([("error", UPSTREAM_ERR)])
url, srv = _serve(gw_e2e)
os.environ["POLYMAS_HEARTBEAT"] = "15"
try:
    content = _post_content(url, {"model": "polymas", "stream": True,
                                  "messages": [{"role": "user", "content": "测试"}],
                                  "tools": TOOLS_E2E})
finally:
    os.environ.pop("POLYMAS_HEARTBEAT", None)
    srv.shutdown()
check("11.1 客户端收到空答复说明", NOTE_PLAIN in content, repr(content[:120]))
check("11.2 说明里带上游事件名", "上游事件：error=" in content, repr(content[:200]))
check("11.3 说明里带上游原文", "服务器开小差" in content, repr(content[:200]))

print("")
if FAILED:
    print("FAILED: " + ", ".join(FAILED))
    sys.exit(1)
print("ALL OK")
