#!/usr/bin/env python3
"""test_trace_dump.py —— 「调试留证 + 实时查看器」的**离线**自检（不触网）。

⭐ 2026-12-04 用户要求：「增加点调试日志，以及我怎么看到这个实时日志」
   ⇒ 判据（**全离线**）：
     ① 入站请求**原文**落进 trace：顶层字段 / system 全文 / messages / tools
     ② 网关拼的提问、上游思考、上游答复**都**落进 trace
     ③ trace 文件**轮转**（超上限转一代）⇒ 不会撑爆磁盘
     ④ watch_log --trace 能把它读成**人话**（不崩、不漏字段）

⚠️ 上游用打桩替身 ⇒ **一个上游请求都不发**。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TRACE_DIR = tempfile.mkdtemp(prefix="pm-trace-test-")
os.environ["POLYMAS_TRACE_DIR"] = TRACE_DIR

import isolate_state  # noqa: F401,E402  —— ⭐ 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print("  " + ("✅" if cond else "❌") + " " + name + ("  " + detail if detail else ""))
    if not cond:
        FAILED.append(name)


PLAIN = "这是一段普通回答。"
TOOLS = [{"type": "function", "function": {
    "name": "shell", "description": "跑命令",
    "parameters": {"type": "object",
                   "properties": {"command": {"type": "string"}},
                   "required": ["command"]}}}]
SYSTEM = ("You are an agent.\n"
          "<env>\n  Working directory: /home/user\n  Platform: linux\n</env>\n")
USER = "帮我看一下这个目录"


class StubGateway(P.Gateway):
    """打桩网关：不联网，answer 固定。"""

    def __init__(self):  # noqa: D107
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.seen: list = []
        # ⚠️ **必须建这把锁**：Gateway.__init__ 里有，但本替身**故意不调 super()**
        #    ⇒ 少了它，_trace 会抛 AttributeError ⇒ **被 except 静默吞掉**
        #    ⇒ 表现是「trace 什么都没写」⇒ 排查时极难定位（这坑踩过一次）
        self._trace_lock = threading.Lock()

    def resolve(self, course: str) -> dict:
        return {"kind": "course", "courseId": "1", "courseName": "网络空间安全导论",
                "botNid": "1", "conversationId": "1"}

    def ask(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        # ⚠️ 生产里 "answer" 这条 trace 是**上游客户端**写的（Upstream 类）
        #    ⇒ 打桩替身要**自己补上** ⇒ 否则测试覆盖不到 answer 分支
        self._trace("answer", PLAIN, {"stub": True})
        return PLAIN, "思考中"

    def ask_stream(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        self._trace("answer", PLAIN, {"stub": True})
        yield "reasoning", "思考中"
        yield "answer", PLAIN


def serve(gw):
    class H(P.Handler):
        pass

    H.gw = gw

    class _Server(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = _Server(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return "http://127.0.0.1:%d" % srv.server_address[1], th


def post(url: str, payload: dict):
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def trace_rows():
    path = os.path.join(TRACE_DIR, "upstream.jsonl")
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def main() -> int:
    print("=" * 66)
    print("调试留证（trace）自检 —— 全离线，不触网")
    print("=" * 66)
    gw = StubGateway()
    url, _th = serve(gw)
    payload = {"model": "netsec-glm", "stream": False,
               "max_completion_tokens": 32000,
               "messages": [{"role": "system", "content": SYSTEM},
                            {"role": "user", "content": USER}],
               "tools": TOOLS}
    st, _body = post(url, payload)
    check("请求跑通（200）", st == 200, str(st))

    rows = trace_rows()
    kinds = [r.get("kind") for r in rows]
    print("  trace 记录 kind:", kinds)

    check("trace 文件生成了", len(rows) > 0, str(len(rows)))
    check("有 incoming 记录", "incoming" in kinds, str(kinds))
    check("有 question 记录（网关拼的提问）", "question" in kinds, str(kinds))
    check("有 reasoning 记录（上游思考）", "reasoning" in kinds, str(kinds))
    check("有 answer 记录（上游答复）", "answer" in kinds, str(kinds))

    inc = next((r for r in rows if r.get("kind") == "incoming"), None)
    if inc:
        check("incoming 带顶层字段（model/stream/max_completion_tokens）",
              (inc.get("top") or {}).get("model") == "netsec-glm"
              and (inc.get("top") or {}).get("max_completion_tokens") == 32000,
              json.dumps(inc.get("top") or {}, ensure_ascii=False))
        # ⚠️ _text_of 会 **strip** ⇒ 比对要用 strip 后的值
        check("incoming 带 system 全文（客户端发来的、被网关丢弃的那份）",
              inc.get("system") == SYSTEM.strip(), repr(inc.get("system"))[:80])
        check("incoming 带本轮任务原文", inc.get("last_user") == USER,
              repr(inc.get("last_user")))
        check("incoming 带 messages 原文",
              isinstance(inc.get("messages"), list)
              and len(inc["messages"]) == 2, str(type(inc.get("messages"))))
        check("incoming 带 tools 原文",
              isinstance(inc.get("tools"), list) and len(inc["tools"]) == 1,
              str(type(inc.get("tools"))))
        check("incoming 带各角色体量",
              (inc.get("chars_by_role") or {}).get("system", 0) > 0, "")
        check("incoming 带工具名清单",
              inc.get("tools_names") == ["shell"], str(inc.get("tools_names")))
    else:
        check("incoming 记录存在", False, "没找到")

    # ── 轮转：把上限调到很小 ⇒ 写几笔就应转出一代 ──
    old = P.TRACE_MAX_BYTES
    P.TRACE_MAX_BYTES = 200
    try:
        for i in range(4):
            gw._trace("answer", "x" * 300, {"i": i})
        rotated = os.path.exists(os.path.join(TRACE_DIR, "upstream.jsonl.1"))
        check("trace 超上限会轮转（upstream.jsonl.1）", rotated, "")
    finally:
        P.TRACE_MAX_BYTES = old

    # ── 查看器能把它读成人话 ──
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import watch_log as W
    try:
        txt = W.fmt_trace_line(inc, full=False) if inc else ""
        check("查看器能渲染 incoming", "本轮任务" in txt and "system" in txt, txt[:120])
        q = next((r for r in rows if r.get("kind") == "question"), None)
        if q:
            t2 = W.fmt_trace_line(q, full=False)
            # 判据跟渲染格式对齐（2026-12-04）：kind 原值已渲染成中文标签
            # ⇒ 原来那招「找 question 字样」必然失配（kind 不再出现在行里）。
            # 改判「**标签在 + 正文在**」⇒ 仍能证明这条 question 真被渲染成人话，
            # 且比原来更强：原来只要行里出现 question 字样就算过。
            # 契约值**独立硬编码**在判据里（不跟被测对象共表）
            # ⇒ 否则「表里写什么都算过」＝ 自证型假绿（2026-12-04 变异测试抓到）。
            EXPECT_Q_LABEL = "网关提问"
            label = (getattr(W, "KIND_LABEL", {}) or {}).get("question") or ""
            body = (q.get("text") or "").strip().splitlines()
            head = body[0].strip() if body else ""
            ok = (EXPECT_Q_LABEL in t2) and (label == EXPECT_Q_LABEL)
            ok = ok and (not head or head in t2)
            check("查看器能渲染 question", ok, t2[:120])
        else:
            check("有 question 记录可渲染", False, "")
    except Exception as e:  # noqa: BLE001
        check("查看器渲染不炸", False, "%s: %s" % (type(e).__name__, e))

    print()
    if FAILED:
        print("❌ %d 项失败：%s" % (len(FAILED), FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
