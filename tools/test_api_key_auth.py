#!/usr/bin/env python3
"""test_api_key_auth.py —— 网关 **API key 鉴权**的离线自检。

⭐ 为什么要测：
   网关持有**真实课程凭证** ⇒ 没鉴权 = 任何能访问到端口的进程都能
   以你的课代表身份随便问。配到 opencode 时更是必须走 key。
   ⇒ 鉴权必须有**正负向对照**：错 key 必须被拒、对 key 必须放行、
     没设 key 时必须**照旧放行**（向后兼容，别把现有用法打断）。

跑法：
    python3 tools/test_api_key_auth.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— ⭐ 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []
KEY = "test-key-0123456789abcdef"


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _post(url: str, key: str | None) -> tuple[int, str]:
    body = json.dumps({"model": "polymas/x", "messages": [{"role": "user",
                                                            "content": "hi"}],
                       "stream": False}).encode()
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


def _get(url: str, key: str | None) -> tuple[int, str]:
    req = urllib.request.Request(url)
    if key is not None:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


class _StubHandler(BaseHTTPRequestHandler):
    """不接上游，只验「鉴权这一层」⇒ 离线、确定。"""

    gw = None  # 由 main 注入

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _check_auth(self) -> bool:
        return P.Handler._check_auth(self)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/health":
            self._json(200, {"status": "ok"})
        elif path == "/v1/models":
            if not self._check_auth():
                return
            self._json(200, {"data": []})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._check_auth():
            return
        self._json(200, {"choices": [{"message": {"content": "ok"}}]})


def _serve(key: str | None) -> tuple[str, threading.Thread, object]:
    cfg = P.Config()
    cfg.api_key = key
    gw = P.Gateway.__new__(P.Gateway)      # 不跑 __init__（免得连网）
    gw.cfg = cfg
    handler = type("H", (_StubHandler,), {"gw": gw})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return f"http://127.0.0.1:{srv.server_address[1]}", th, srv


def main() -> int:
    print("=" * 60)
    print("polymas-openai API key 鉴权自检")
    print("=" * 60)

    print("\n[1] 设了 key ⇒ 错/缺 key 必须被拒，对 key 必须放行")
    url, _th, srv = _serve(KEY)
    try:
        code, body = _post(url + "/v1/chat/completions", None)
        check("不带 Authorization ⇒ 401", code == 401, f"code={code}")
        check("401 报文是 OpenAI 形状",
              json.loads(body).get("error", {}).get("type") == "invalid_request_error",
              body[:80])

        code, _ = _post(url + "/v1/chat/completions", "wrong-key")
        check("错误 key ⇒ 401", code == 401, f"code={code}")

        code, _ = _get(url + "/v1/models", "wrong-key")
        check("错误 key ⇒ /v1/models 也 401", code == 401, f"code={code}")

        code, _ = _post(url + "/v1/chat/completions", KEY)
        check("正确 key ⇒ 放行", code == 200, f"code={code}")

        code, _ = _get(url + "/v1/models", KEY)
        check("正确 key ⇒ /v1/models 放行", code == 200, f"code={code}")

        code, _ = _get(url + "/health", None)
        check("/health 不校验（探针免鉴权）", code == 200, f"code={code}")
    finally:
        srv.shutdown()

    print("\n[2] 没设 key ⇒ 照旧放行（向后兼容）")
    url, _th, srv = _serve(None)
    try:
        code, _ = _post(url + "/v1/chat/completions", None)
        check("不带 key 也放行", code == 200, f"code={code}")
        code, _ = _post(url + "/v1/chat/completions", "whatever")
        check("带错 key 也放行（没设 key 时不校验）", code == 200, f"code={code}")
    finally:
        srv.shutdown()

    print("\n[3] 环境变量解析")
    old = os.environ.get("POLYMAS_API_KEY")
    try:
        os.environ["POLYMAS_API_KEY"] = "  abc  "
        check("两侧空格被 strip", P.Config().api_key == "abc",
              repr(P.Config().api_key))
        os.environ["POLYMAS_API_KEY"] = ""
        check("空串 ⇒ None（不校验）", P.Config().api_key is None,
              repr(P.Config().api_key))
        os.environ.pop("POLYMAS_API_KEY", None)
        check("没设 ⇒ None（不校验）", P.Config().api_key is None)
    finally:
        if old is None:
            os.environ.pop("POLYMAS_API_KEY", None)
        else:
            os.environ["POLYMAS_API_KEY"] = old

    print("\n" + "=" * 60)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
