#!/usr/bin/env python3
"""test_client_gone.py —— **客户端中途断开 ⇒ 网关不许再记「成功」**（2026-12-04）

⭐ 为什么要有这个（2026-12-04 实测抓到）：
   一次真实 agent 轮：思考流在 13:22:55 停 ⇒ 上游**静默 474 秒** ⇒
   用户以为卡死 ⇒ 13:27:56 敲了新消息 ⇒ opencode 取消了这轮 ⇒
   网关 13:30:53 往已断开的 socket 写 ⇒ BrokenPipeError/ConnectionResetError ⇒
   旧代码 `except (BrokenPipeError, ConnectionResetError): pass` **静默吞掉** ⇒
   ⇒ 日志写着「200 / ok=1 / kind='' / tool_calls=0」
   ⇒ 而这轮的工具调用**根本没派发** ⇒ **650 秒白跑**且用户毫不知情。

⭐ 判据要证两件事（且要有反例）：
   ① 客户端 RST 断开 ⇒ 日志必须 ok=0 / status=499 / error 说明断开；
   ② 正常客户端 ⇒ 仍必须 ok=1 / status=200（**不许误伤**）。

⭐⭐ 全部**离线**：不发上游请求（桩网关）、日志写临时目录（isolate_state）。
"""
from __future__ import annotations

import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TMP = tempfile.mkdtemp(prefix="pm-clientgone-")
LOGFILE = os.path.join(_TMP, "requests.jsonl")
os.environ["POLYMAS_LOG_FILE"] = LOGFILE      # ⭐ 先设 ⇒ isolate_state 的 setdefault 不覆盖
os.environ.pop("POLYMAS_REQLOG_FILE", None)
os.environ["POLYMAS_TRACE_DIR"] = os.path.join(_TMP, "trace")

import isolate_state  # noqa: F401,E402  —— 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ✅ " if cond else "  ❌ ") + name + (("  " + detail) if detail else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [{"type": "function", "function": {
    "name": "shell", "description": "跑命令",
    "parameters": {"type": "object",
                   "properties": {"command": {"type": "string"}},
                   "required": ["command"]}}}]
PAYLOAD = {
    "model": "polymas/网络空间安全导论/glm-5.3",
    "messages": [{"role": "system", "content": "S" * 500},
                 {"role": "user", "content": "跑个命令"}],
    "tools": TOOLS, "stream": True, "max_completion_tokens": 2048,
}


class StubGateway(P.Gateway):
    """桩上游：吐一串思考（有间隔）⇒ 客户端可以在中途 RST 断开。"""

    def __init__(self, n_chunks: int = 40, gap: float = 0.12):
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.seen: list = []
        self._trace_lock = threading.Lock()
        self.n_chunks = n_chunks
        self.gap = gap

    def resolve(self, course: str) -> dict:
        return {"kind": "course", "courseId": "1", "courseName": "网络空间安全导论",
                "botNid": "1", "conversationId": "1"}

    def ask(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        return "普通回答", "思考"

    def ask_stream(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        for i in range(self.n_chunks):
            time.sleep(self.gap)
            yield "reasoning", "推理片段 %d " % i
        self._trace("answer", '{"action":"final","content":"好了"}', {"stub": True})
        yield "answer", '{"action":"final","content":"好了"}'


def serve(gw):
    class H(P.Handler):
        pass

    H.gw = gw

    class S(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = S(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1], srv


def log_rows() -> list:
    if not os.path.exists(LOGFILE):
        return []
    out = []
    for line in open(LOGFILE, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return [r for r in out if r.get("event") == "request"]


def wait_rows(n: int, timeout: float = 20.0) -> list:
    end = time.time() + timeout
    while time.time() < end:
        rows = log_rows()
        if len(rows) >= n:
            return rows
        time.sleep(0.2)
    return log_rows()


def post_normal(port: int) -> None:
    req = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % port,
                                 data=json.dumps(PAYLOAD).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read()


def post_then_rst(port: int) -> None:
    """发请求 ⇒ 读到第一块 ⇒ **RST 断开**（SO_LINGER 0）⇒ 服务端下次 write 会 ECONNRESET。"""
    s = socket.create_connection(("127.0.0.1", port), timeout=10)
    body = json.dumps(PAYLOAD).encode()
    head = ("POST /v1/chat/completions HTTP/1.1\r\nHost: localhost\r\n"
            "Content-Type: application/json\r\nContent-Length: %d\r\n\r\n"
            % len(body)).encode()
    s.sendall(head + body)
    s.settimeout(5)
    try:
        s.recv(4096)          # 等第一块到 ⇒ handler 已经在写
    except Exception:
        pass
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except Exception:
        pass
    s.close()                # ⇒ RST


def main() -> int:
    print("== 客户端中途断开 ⇒ 日志不许记成功 ==")
    port, srv = serve(StubGateway())
    try:
        # ── ① 正常客户端（反例：不许误伤）──
        post_normal(port)
        rows = wait_rows(1)
        ok_rows = [r for r in rows if r.get("ok") == 1]
        check("① 正常客户端 ⇒ 记成成功（ok=1/status=200）",
              bool(ok_rows) and ok_rows[-1].get("status") == 200,
              json.dumps(ok_rows[-1], ensure_ascii=False)[:160] if ok_rows else str(rows)[:160])
        check("① 正常客户端 ⇒ 没有断开标记",
              bool(ok_rows) and not ok_rows[-1].get("error"),
              str(ok_rows[-1].get("error")) if ok_rows else "")

        # ── ② 客户端 RST 断开 ──
        before = len(log_rows())
        post_then_rst(port)
        rows = wait_rows(before + 1)
        new = [r for r in rows if r.get("status") == 499 or r.get("ok") == 0]
        check("② 客户端断开 ⇒ 记成 499/失败（不是 200/ok=1）",
              bool(new) and new[-1].get("status") == 499 and new[-1].get("ok") == 0,
              json.dumps(new[-1], ensure_ascii=False)[:200] if new else "没有 499 记录")
        check("② 客户端断开 ⇒ error 里说清是断开",
              bool(new) and "client_gone" in str(new[-1].get("error") or "").lower(),
              str(new[-1].get("error")) if new else "")
        check("② 客户端断开 ⇒ 没派发的工具调用不谎报",
              bool(new) and int(new[-1].get("tool_calls") or 0) == 0,
              str(new[-1].get("tool_calls")) if new else "")
    finally:
        try:
            srv.shutdown()
        except Exception:
            pass

    print()
    if FAILED:
        print("❌ %d 项失败：%s" % (len(FAILED), FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())