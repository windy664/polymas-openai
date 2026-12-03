#!/usr/bin/env python3
"""test_agent_http.py —— agent 路径的 **HTTP 层**离线自检（打桩上游，不触网）。

⭐ 为什么要有这一层：
   `tools/test_agent_protocol.py` 测的是**纯函数**（拼提示词 / 解析 / 翻 tool_calls），
   但**真正会出事的是「HTTP 层的分支」**：
     · 老客户端（不传 `tools`）会不会被新代码影响？
     · 流式路径会不会把协议 JSON 外壳泄给客户端？
     · 收尾帧是不是只有一个 `finish_reason`？
     · 畸形 `tools` 是不是被静默忽略？
   ⇒ 这几条**只有打桩上游 + 真 HTTP 请求**才测得到。

判据设计（**正负向对照**）：
   · 上游被换成**两种固定回答**：
       ① 普通文本（老客户端场景）
       ② 协议 JSON（agent 场景）
     ⇒ 同一个打桩上游，**只靠请求里有没有 tools** 决定走哪条分支
     ⇒ 两条分支的输出形态**必须不同** ⇒ 证明分支真的被 tools 触发。

跑法：
    python3 tools/test_agent_http.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— ⭐ 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402
import polymas_agent as AG  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


PLAIN = "《程序设计基础》里循环结构的三个关键字是 for、while、do-while。"
PROTO = ('{"action": "tool_call", "tool": "read", '
        '"arguments": {"path": "/tmp/pm/agent_test.txt"}}')
FINAL = '{"action": "final", "content": "文件内容是 polymas-test-marker-8888"}'

TOOLS = [{"type": "function", "function": {
    "name": "read", "description": "读文件",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]


class StubGateway(P.Gateway):
    """打桩网关：`resolve` 不联网，`ask`/`ask_stream` 返回固定回答。"""

    def __init__(self):  # noqa: D107  （故意不调 super().__init__ ⇒ 不建 Upstream）
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.upstream_answer = PLAIN
        self.seen: list[str] = []

    def resolve(self, course: str) -> dict:
        return {"kind": "course", "courseId": "1", "courseName": "网络空间安全导论",
                "botNid": "1", "conversationId": "1"}

    def ask(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        return self.upstream_answer, "思考中"

    def ask_stream(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        yield "reasoning", "思考中"
        yield "answer", self.upstream_answer


def serve(gw) -> tuple[str, threading.Thread]:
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
    return f"http://127.0.0.1:{srv.server_address[1]}", th


def post(url: str, payload: dict) -> tuple[int, dict | str]:
    req = urllib.request.Request(url + "/v1/chat/completions",
                                 data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def sse_choices(evs: list[dict]) -> list[dict]:
    """⇒ 只取**有 choices 的帧**。

    ⭐⭐ **为什么要有这个**（2026-12-02）：
       网关现在会多发一个 **usage 帧**（`choices: []` + `usage`）——
       这是 **OpenAI 规范**（`stream_options.include_usage` 时上游也这么发）⇒
       客户端必须能处理「choices 为空」的帧，否则会 IndexError。
       ⚠️ 这正是本测试自己踩到的那一跤（**判据自己会错**：老解析器崩了）。
    """
    return [e for e in evs if e.get("choices")]


def usage_frames(evs: list[dict]) -> list[dict]:
    """⇒ 只取 usage 帧（choices 为空 + 带 usage）。"""
    return [e for e in evs if not e.get("choices") and e.get("usage")]


def sse_events(body: str) -> list[dict]:
    out = []
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        p = line[6:].strip()
        if p == "[DONE]":
            continue
        try:
            out.append(json.loads(p))
        except Exception:
            pass
    return out


def main() -> int:
    print("=" * 68)
    print("agent 路径 · HTTP 层离线自检（打桩上游）")
    print("=" * 68)

    gw = StubGateway()
    base, _th = serve(gw)

    # ── ① 不传 tools ⇒ 老客户端路径必须**完全不变** ──────────────────
    print("\n[1] 不传 tools（老客户端）")
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "循环关键字"}]})
    j = json.loads(body)
    ch = j["choices"][0]
    check("HTTP 200", code == 200, str(code))
    check("content **逐字节**等于上游原文",
          ch["message"]["content"] == PLAIN, repr(ch["message"]["content"])[:60])
    check("**没有** tool_calls 字段", "tool_calls" not in ch["message"])
    check("finish_reason = stop", ch.get("finish_reason") == "stop")
    check("思考过程走独立字段",
          ch["message"].get("reasoning_content") == "思考中")
    check("提问就是原文（没被拼协议）",
          gw.seen[-1] == "循环关键字", repr(gw.seen[-1])[:60])

    # ── ② tools 是空数组 ⇒ 仍走老路径 ───────────────────────────────
    print("\n[2] tools 是空数组 ⇒ 仍走老路径")
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "循环关键字"}],
                             "tools": []})
    j = json.loads(body)
    check("HTTP 200", code == 200, str(code))
    check("**没有** tool_calls",
          "tool_calls" not in j["choices"][0]["message"])
    check("提问还是原文", gw.seen[-1] == "循环关键字")

    # ── ③ tools 不是数组 ⇒ 400（不再静默忽略） ──────────────────────
    print("\n[3] tools 不是数组 ⇒ 400")
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "x"}],
                             "tools": "not-an-array"})
    check("HTTP 400", code == 400, str(code))
    check("错误类型是 invalid_request_error",
          json.loads(body).get("error", {}).get("type") == "invalid_request_error")
    check("**没有**把畸形请求发到上游", len(gw.seen) == 2,
          f"上游调用数={len(gw.seen)}（应还是 2）")

    # ── ④ 带 tools + 上游吐协议 JSON ⇒ 标准 tool_calls ───────────────
    print("\n[4] 带 tools（上游吐协议 JSON）")
    gw.upstream_answer = PROTO
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user",
                                           "content": "读取 /tmp/pm/agent_test.txt"}],
                             "tools": TOOLS})
    j = json.loads(body)
    ch = j["choices"][0]
    check("HTTP 200", code == 200, str(code))
    check("finish_reason = tool_calls", ch.get("finish_reason") == "tool_calls",
          str(ch.get("finish_reason")))
    tcs = ch["message"].get("tool_calls") or []
    check("有 1 个 tool_call", len(tcs) == 1, str(len(tcs)))
    check("type = function", tcs and tcs[0].get("type") == "function")
    check("有 id", tcs and isinstance(tcs[0].get("id"), str) and tcs[0]["id"])
    check("function.name = read",
          tcs and tcs[0]["function"]["name"] == "read",
          str(tcs[0]["function"]["name"]) if tcs else "")
    check("function.arguments 是字符串",
          tcs and isinstance(tcs[0]["function"]["arguments"], str))
    check("参数解析正确",
          tcs and json.loads(tcs[0]["function"]["arguments"])
          == {"path": "/tmp/pm/agent_test.txt"},
          tcs[0]["function"]["arguments"] if tcs else "")
    check("提问**被拼了协议**（含工具清单）",
          "可用工具：" in gw.seen[-1] and "## 输出格式" in gw.seen[-1])

    # ── ⑤ 带 tools + 上游吐 action:final ⇒ 干净文本（不泄外壳） ──────
    print("\n[5] 带 tools + 上游吐 action:final ⇒ 客户端看到干净文本")
    gw.upstream_answer = FINAL
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "读"}],
                             "tools": TOOLS})
    j = json.loads(body)
    ch = j["choices"][0]
    check("HTTP 200", code == 200, str(code))
    check("finish_reason = stop", ch.get("finish_reason") == "stop",
          str(ch.get("finish_reason")))
    check("content 是**解析后**的文本，不是 JSON 外壳",
          ch["message"]["content"] == "文件内容是 polymas-test-marker-8888",
          repr(ch["message"]["content"])[:80])
    check("**没有** tool_calls", "tool_calls" not in ch["message"])

    # ── ⑥ 流式：老客户端路径不变 ─────────────────────────────────────
    print("\n[6] 流式 · 不传 tools（老客户端）")
    gw.upstream_answer = PLAIN
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "x"}],
                             "stream": True})
    evs = sse_events(body)
    cevs = sse_choices(evs)
    content = "".join(e["choices"][0]["delta"].get("content", "")
                      for e in cevs)
    check("HTTP 200", code == 200, str(code))
    check("delta.content 拼起来 == 上游原文", content == PLAIN, repr(content)[:60])
    check("思考过程走 reasoning_content",
          any(e["choices"][0]["delta"].get("reasoning_content") for e in cevs))
    fins = [e["choices"][0].get("finish_reason") for e in cevs
            if e["choices"][0].get("finish_reason")]
    # ⭐ **usage 帧**（choices 为空 = OpenAI 规范；客户端的上下文预算靠它）
    ufs = usage_frames(evs)
    check("**有 1 个 usage 帧**（choices 为空数组）", len(ufs) == 1, str(len(ufs)))
    _u = (ufs[0].get("usage") or {}) if ufs else {}
    check("usage 帧有 prompt/completion/total 三个字段",
          all(k in _u for k in ("prompt_tokens", "completion_tokens",
                                "total_tokens")), str(_u))
    check("usage 帧 total = prompt + completion",
          _u.get("total_tokens") ==
          _u.get("prompt_tokens", 0) + _u.get("completion_tokens", 0), str(_u))
    check("usage 帧的 completion_tokens > 0（本例提示词只有 1 个字 ⇒ prompt=0）",
          _u.get("completion_tokens", 0) > 0, str(_u))
    check("**只有 1 个** finish_reason，且是 stop",
          fins == ["stop"], str(fins))
    check("以 [DONE] 收尾", body.rstrip().endswith("data: [DONE]"))

    # ── ⑦ 流式 + tools：tool_calls 帧形状 + 不泄外壳 ─────────────────
    print("\n[7] 流式 · 带 tools")
    gw.upstream_answer = PROTO
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "读"}],
                             "tools": TOOLS, "stream": True})
    evs = sse_events(body)
    cevs = sse_choices(evs)
    tc_frames = []
    for e in cevs:
        d = e["choices"][0].get("delta") or {}
        for tc in (d.get("tool_calls") or []):
            tc_frames.append(tc)
    check("HTTP 200", code == 200, str(code))
    check("有 tool_calls 帧", len(tc_frames) >= 2, f"{len(tc_frames)} 帧")
    check("第一帧带 name",
          tc_frames and tc_frames[0].get("function", {}).get("name") == "read")
    check("第一帧带 id 且 type=function",
          tc_frames and tc_frames[0].get("id") and
          tc_frames[0].get("type") == "function")
    check("第二帧带 arguments 且不带 id",
          len(tc_frames) >= 2 and
          tc_frames[1].get("function", {}).get("arguments") and
          "id" not in tc_frames[1])
    check("两帧 index 相同",
          len(tc_frames) >= 2 and tc_frames[0].get("index") == tc_frames[1].get("index"))
    fins = [e["choices"][0].get("finish_reason") for e in cevs
            if e["choices"][0].get("finish_reason")]
    check("**只有 1 个** finish_reason，且是 tool_calls",
          fins == ["tool_calls"], str(fins))
    content = "".join(e["choices"][0]["delta"].get("content", "") for e in cevs)
    check("**没有**把协议 JSON 外壳泄给客户端",
          "action" not in content and "tool_call" not in content,
          repr(content)[:80])

    # ── ⑧ 流式 + tools + 上游 final ⇒ 干净文本（§12.15 的 bug #2 回归）──
    print("\n[8] 流式 · 带 tools + 上游吐 final ⇒ 干净文本（回归）")
    gw.upstream_answer = FINAL
    code, body = post(base, {"model": "netsec",
                             "messages": [{"role": "user", "content": "读"}],
                             "tools": TOOLS, "stream": True})
    evs = sse_events(body)
    cevs = sse_choices(evs)
    content = "".join(e["choices"][0]["delta"].get("content", "") for e in cevs)
    fins = [e["choices"][0].get("finish_reason") for e in cevs
            if e["choices"][0].get("finish_reason")]
    check("content 是**解析后**的文本",
          content == "文件内容是 polymas-test-marker-8888", repr(content)[:80])
    check("**没有** JSON 外壳", "action" not in content and "{" not in content)
    check("finish_reason = stop", fins == ["stop"], str(fins))

    print("\n" + "=" * 68)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
