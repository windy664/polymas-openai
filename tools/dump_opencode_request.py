#!/usr/bin/env python3
"""dump_opencode_request.py —— 抓 opencode **真实发来的** chat/completions 请求。

⭐ 为什么要有这个：
   agent 路径的提示词长度由**客户端给的 tools** 决定
   （opencode 实测 12 个工具、每个带完整 JSON schema ⇒ 清单 7369 字）
   ⇒ 压缩效果必须用**真实载荷**量，不能靠猜。

⚠️ **必须说 SSE**：opencode 发的是 `stream:true`，
   返回普通 JSON ⇒ opencode 解析不出 tool_calls ⇒ 第二轮请求里
   **没有** assistant/tool 消息（这是 mock 的锅，不是网关的锅）。

用法：
    python3 tools/dump_opencode_request.py --port 8411 --out /tmp/pm/opencode_req.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


def make_handler(out_path: str, n_max: int):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 静音
            pass

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(ln)
            try:
                body = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                body = {"_raw": raw.decode("utf-8", "replace")[:4000]}
            n = 0
            if os.path.exists(out_path):
                try:
                    n = sum(1 for _ in open(out_path, encoding="utf-8"))
                except Exception:
                    n = 0
            if n < n_max:
                with open(out_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(body, ensure_ascii=False) + "\n")

            # ── SSE 响应：一个 content 块 + finish ─────────────────────
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            chunk = {
                "id": "chatcmpl-dump",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": body.get("model", "dump"),
                "choices": [{"index": 0, "delta": {"role": "assistant",
                                                    "content": "ok"},
                             "finish_reason": None}],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            done = {
                "id": "chatcmpl-dump",
                "object": "chat.completion.chunk",
                "created": 0,
                "model": body.get("model", "dump"),
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            self.wfile.write(f"data: {json.dumps(done)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    return H


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8411)
    ap.add_argument("--out", default="/tmp/pm/opencode_req.json")
    ap.add_argument("--max", type=int, default=5)
    a = ap.parse_args()
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    srv = HTTPServer(("127.0.0.1", a.port), make_handler(a.out, a.max))
    print(f"[dump] 监听 127.0.0.1:{a.port} → {a.out}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
