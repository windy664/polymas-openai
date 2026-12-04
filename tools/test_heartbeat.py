#!/usr/bin/env python3
"""test_heartbeat.py —— **静默期心跳**的离线自检。

⭐ 判据：
  ① 关闭（interval<=0）⇒ **完全不改变**原迭代行为（逐字一致）；
  ② 开启 ⇒ 上游长时间不产出时，**心跳会被触发**（客户端的读计时器别到点）；
  ③ 上游异常要**原样传出去**（不能被心跳吞掉）；
  ④ 心跳只在**静默**时发（上游正常产出时不乱发）。
"""
from __future__ import annotations

import json as _json
import os
import socket as _socket
import sys
import tempfile
import threading as _threading
import time
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TMP = tempfile.mkdtemp(prefix="pm-heartbeat-")
os.environ["POLYMAS_LOG_FILE"] = os.path.join(_TMP, "requests.jsonl")
os.environ.pop("POLYMAS_REQLOG_FILE", None)
os.environ["POLYMAS_TRACE_DIR"] = os.path.join(_TMP, "trace")

import isolate_state  # noqa: F401,E402  —— ⭐ 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    # ── ① 关闭 ⇒ 行为逐字不变 ──
    def g():
        yield "a"
        yield "b"

    seen = []
    for x in P._with_heartbeat(g(), lambda: seen.append(1), 0):
        seen.append(x)
    check_("关闭时 ⇒ 原样迭代（不插心跳）",
           seen == ["a", "b"], str(seen))

    # ── ② 静默期 ⇒ 心跳被触发 ──
    beats = []

    def slow():
        yield "first"
        time.sleep(1.2)          # 静默 1.2 秒
        yield "second"

    t0 = time.time()
    out = []
    for x in P._with_heartbeat(slow(), lambda: beats.append(time.time() - t0), 0.5):
        out.append(x)
    check_("静默期 ⇒ 心跳被触发", len(beats) >= 1, str(beats))
    check_("数据一个不少", out == ["first", "second"], str(out))

    # ── ③ 上游异常原样传出去 ──
    def boom():
        yield "x"
        raise RuntimeError("上游炸了")

    got = None
    try:
        for _ in P._with_heartbeat(boom(), lambda: None, 0.5):
            pass
    except Exception as e:
        got = e
    check_("上游异常原样传出去", isinstance(got, RuntimeError)
           and str(got) == "上游炸了", repr(got))

    # ── ④ 正常快速产出 ⇒ 不乱发心跳 ──
    beats2 = []

    def fast():
        for i in range(5):
            yield i

    for _ in P._with_heartbeat(fast(), lambda: beats2.append(1), 5.0):
        pass
    check_("上游连续产出 ⇒ 不发心跳（不刷屏）",
           len(beats2) == 0, str(beats2))

    # ── ⑤ 端到端：真 Handler + 桩上游静默 ⇒ 客户端真的收到心跳字节 ──
    # ⭐ 为什么必须端到端（2026-12-04）：单元判据只证「心跳函数被调用了」
    #   ⇒ **没证字节真的到了客户端** ⇒ 而 opencode 的看门狗盯的正是字节流
    #   （AI SDK：timeout.chunk 默认 900000ms = 15 分钟，两个 chunk 之间的空闲超时）
    print("[5] 端到端：静默期客户端真的收到 : keep-alive")

    class _Stub(P.Gateway):
        def __init__(self):
            self.cfg = P.Config()
            self.cfg.api_key = ""
            self._trace_lock = _threading.Lock()

        def resolve(self, course):
            return {"kind": "course", "courseId": "1",
                    "courseName": "网络空间安全导论", "botNid": "1",
                    "conversationId": "1"}

        def ask(self, course, question, model=""):
            return "好", "思考"

        def ask_stream(self, course, question, model=""):
            yield "reasoning", "先想一下"
            time.sleep(3.0)          # ⭐ 上游静默 3 秒（真实场景 17~30 分钟）
            yield "answer", '{"action":"final","content":"好了"}'

    class _H(P.Handler):
        pass

    _H.gw = _Stub()

    class _S(ThreadingHTTPServer):
        request_queue_size = 8
        daemon_threads = True
        allow_reuse_address = True

    os.environ["POLYMAS_HEARTBEAT"] = "1"     # 1 秒一次
    srv = _S(("127.0.0.1", 0), _H)
    _threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        payload = {"model": "polymas/网络空间安全导论/glm-5.3",
                   "messages": [{"role": "system", "content": "S"},
                                {"role": "user", "content": "跑个命令"}],
                   "tools": [{"type": "function", "function": {
                       "name": "shell", "description": "d",
                       "parameters": {"type": "object",
                                      "properties": {"command": {"type": "string"}},
                                      "required": ["command"]}}}],
                   "stream": True}
        s = _socket.create_connection(("127.0.0.1", port), timeout=15)
        body = _json.dumps(payload).encode()
        head = ("POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
                "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n"
                % len(body)).encode()
        s.sendall(head + body)
        s.settimeout(12)
        buf = b""
        t0 = time.time()
        got_kb = False
        while time.time() - t0 < 8:
            try:
                chunk = s.recv(4096)
            except Exception:
                break
            if not chunk:
                break
            buf += chunk
            if b": keep-alive" in buf:
                got_kb = True
                break
        try:
            s.close()
        except Exception:
            pass
        check_("⑤ 静默期 ⇒ 客户端真的收到 : keep-alive 字节",
               got_kb, repr(buf[:160]))
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass
        os.environ.pop("POLYMAS_HEARTBEAT", None)

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
