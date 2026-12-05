#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_clean_time.py —— **上游会话游标（cleanTime）**的判据（2026-12-04）。

⭐⭐⭐ 这个判据防的是「加了开关但**没真进 body**」这类**静默失效**：
   - off 档 ⇒ 请求体必须**逐字**不含 cleanTime（⇒ 生产行为不变）
   - agent 档 ⇒ **只**给 agent 轮次带（纯问答轮不带 ⇒ 上游不失忆）
   - always 档 ⇒ 全带
   - 未知值 ⇒ 一律当 off（防手滑写错开关名就误开）

⭐ **断言打在「上游真正收到的 body」上**（桩上游捕获 body），
   **不是**断言「函数参数传对了」⇒ 参数对了但没进 body 也会红。

⭐ 全离线：桩上游，**不触网**（不产生任何上游会话）。
"""
import datetime
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ⭐⭐ 纪律②（2026-12-05 实测补的洞）：这个判据**起真 HTTP 服务器 + 走真 Handler**
#   ⇒ 会写 speed.json / requests.jsonl / requests_in.jsonl。
#   之前**漏了隔离** ⇒ 每跑一遍离线全集就改写**生产 speed.json**
#   （实测 9457 → 9452 字节）⇒ 会影响 auto 选路（历史上就因此一直挑最慢的模型）。
#   ⚠️ 必须排在 import polymas_openai **之前**。
import isolate_state  # noqa: F401,E402

import polymas_openai as P  # noqa: E402

FAILED: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  | " + str(detail)[:220]) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [{"type": "function", "function": {
    "name": "read", "description": "读文件",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]

CLIENT_MODEL = "glm-5.3"
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


class StubUpstream(P.Upstream):
    """桩上游：**不联网**，只把**真正要发出去的 body** 抓下来。"""

    def __init__(self, cfg) -> None:  # noqa: D107
        super().__init__(cfg)
        self.bodies: list = []

    def _chat_events(self, body, timeout=None):
        self.bodies.append(body)
        yield ("answer", "好的，这是测试回答。")


class StubGateway(P.Gateway):
    """桩网关：课程/别名/选路全桩掉；**上游也桩掉**（只抓 body）。"""

    def __init__(self) -> None:  # noqa: D107
        cfg = P.Config()
        cfg.api_key = ""
        super().__init__(cfg)
        self.up = StubUpstream(cfg)

    def resolve(self, course: str) -> dict:
        return {"kind": "course", "courseId": "1",
                "courseName": "网络空间安全导论", "appCode": "APP1",
                "botNid": "1", "conversationId": "1"}

    def courses(self, refresh: bool = False) -> list:
        return []

    def alias_table(self) -> dict:
        return {}

    def split_model(self, model_str: str):
        return ("网络空间安全导论", CLIENT_MODEL)

    def resolve_auto(self, model_str: str = "", agent_mode: bool = False,
                     prompt_chars: int = 0, force_lane: bool = False):
        return ("网络空间安全导论", CLIENT_MODEL)

    def _split_course_only(self, model_str: str) -> str:
        return "网络空间安全导论"

    def _course_model_codes(self, course: str) -> list:
        return []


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
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def scenario(mode, with_tools: bool, stream: bool = False):
    """跑一轮 ⇒ 返回 (HTTP 状态, 桩上游收到的 body 列表)。"""
    if mode is None:
        os.environ.pop("POLYMAS_CLEAN_TIME", None)
    else:
        os.environ["POLYMAS_CLEAN_TIME"] = mode
    gw = StubGateway()
    url, _th = serve(gw)
    payload = {"model": "netsec-glm",
               "messages": [{"role": "system", "content": "S"},
                            {"role": "user", "content": "U"}],
               "stream": stream}
    if with_tools:
        payload["tools"] = TOOLS
    code, _body = post(url, payload)
    return code, gw.up.bodies


def ct_of(bodies):
    if not bodies:
        return None
    return (bodies[0].get("metadata", {}).get("configMsg", {}) or {}).get("cleanTime")


def time_gap(stamp: str) -> float:
    """时间戳字符串与当前时间的差（秒）。"""
    try:
        t = datetime.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return 1e9
    return abs((datetime.datetime.now() - t).total_seconds())


def main() -> int:
    print("[1] 开关解析（未知值一律当 off ⇒ 防手滑误开）")
    old = os.environ.pop("POLYMAS_CLEAN_TIME", None)
    check("默认 off", P._clean_time_mode() == "off")
    os.environ["POLYMAS_CLEAN_TIME"] = "off"
    check("off ⇒ off", P._clean_time_mode() == "off")
    os.environ["POLYMAS_CLEAN_TIME"] = "agent"
    check("agent ⇒ agent", P._clean_time_mode() == "agent")
    os.environ["POLYMAS_CLEAN_TIME"] = "always"
    check("always ⇒ always", P._clean_time_mode() == "always")
    os.environ["POLYMAS_CLEAN_TIME"] = "AGENT"
    check("大写 AGENT ⇒ agent（容忍大小写）", P._clean_time_mode() == "agent")
    os.environ["POLYMAS_CLEAN_TIME"] = " agent "
    check("带空格 ⇒ agent", P._clean_time_mode() == "agent")
    for bad in ("on", "1", "true", "yes", "all", ""):
        os.environ["POLYMAS_CLEAN_TIME"] = bad
        check("乱写 %r ⇒ off" % bad, P._clean_time_mode() == "off")
    if old is not None:
        os.environ["POLYMAS_CLEAN_TIME"] = old
    else:
        os.environ.pop("POLYMAS_CLEAN_TIME", None)

    print("[2] 时间戳格式（必须与平台前端同格式）")
    st = P._now_stamp()
    check("格式 YYYY-MM-DD HH:MM:SS", bool(STAMP_RE.match(st)), st)
    check("是本地时间（与 now 一致 ±2s）", time_gap(st) < 2, st)

    print("[3] body 构造：off 档必须逐字不含 cleanTime")
    cfg = P.Config()
    up = P.Upstream(cfg)
    b0 = up._build_chat_body("APP1", "问", "glm-5.3")
    check("默认（不传 clean_time）⇒ configMsg 无 cleanTime",
          "cleanTime" not in b0["metadata"]["configMsg"],
          sorted(b0["metadata"]["configMsg"].keys()))
    check("默认 ⇒ configMsg 其它字段没被动过",
          b0["metadata"]["configMsg"]["bizCode"] == P.BIZ_CODE
          and b0["metadata"]["configMsg"]["useAgent"] == 0
          and b0["metadata"]["configMsg"]["useTools"] == 1
          and b0["metadata"]["configMsg"]["webRetrieve"] == 1)
    b1 = up._build_chat_body("APP1", "问", "glm-5.3", "2026-12-04 10:07:52")
    check("显式传 ⇒ configMsg.cleanTime 原样写入",
          b1["metadata"]["configMsg"].get("cleanTime") == "2026-12-04 10:07:52",
          b1["metadata"]["configMsg"].get("cleanTime"))

    tmp = tempfile.mkdtemp(prefix="ct-")
    log_path = os.path.join(tmp, "req.jsonl")
    os.environ["POLYMAS_LOG_FILE"] = log_path
    os.environ["POLYMAS_REQLOG_FILE"] = os.path.join(tmp, "req_in.jsonl")
    os.environ.pop("POLYMAS_TRACE_DIR", None)
    os.environ.pop("POLYMAS_AGENT_LANE_MODEL", None)

    print("[4] 端到端（真 HTTP + 桩上游 ⇒ 断言上游真收到的 body）")
    code, bodies = scenario(None, True)
    check("off 档 + agent 轮 ⇒ HTTP 200", code == 200, str(code))
    check("off 档 + agent 轮 ⇒ body **无** cleanTime", ct_of(bodies) is None,
          ct_of(bodies))

    code, bodies = scenario("agent", True)
    check("agent 档 + agent 轮 ⇒ HTTP 200", code == 200, str(code))
    ct = ct_of(bodies)
    check("agent 档 + agent 轮 ⇒ body **有** cleanTime", bool(ct), ct)
    check("cleanTime 格式对（平台同款）",
          bool(ct) and bool(STAMP_RE.match(ct or "")), ct)

    code, bodies = scenario("agent", False)
    check("agent 档 + 纯问答轮（无 tools）⇒ HTTP 200", code == 200, str(code))
    check("agent 档 + 纯问答轮 ⇒ body **无** cleanTime（上游不失忆）",
          ct_of(bodies) is None, ct_of(bodies))

    code, bodies = scenario("always", False)
    ct = ct_of(bodies)
    check("always 档 + 纯问答轮 ⇒ body **有** cleanTime", bool(ct), ct)

    code, bodies = scenario("all", True)
    check("乱写 all + agent 轮 ⇒ body **无** cleanTime（防误开）",
          ct_of(bodies) is None, ct_of(bodies))

    code, bodies = scenario("agent", True, stream=True)
    check("agent 档 + **流式** ⇒ body 也带 cleanTime（流式路别漏）",
          bool(ct_of(bodies)), ct_of(bodies))

    print("[5] 披露：日志里的 ct 字段（1=带游标 / 0=没带）")
    rows = []
    if os.path.exists(log_path):
        for line in open(log_path, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    reqs = [r for r in rows if r.get("event") == "request" and "ct" in r]
    check("日志里有 ct 字段", len(reqs) >= 5, len(reqs))
    check("带游标那轮 ct=1", any(r.get("ct") == 1 for r in reqs))
    check("没带游标那轮 ct=0", any(r.get("ct") == 0 for r in reqs))

    if old is not None:
        os.environ["POLYMAS_CLEAN_TIME"] = old
    else:
        os.environ.pop("POLYMAS_CLEAN_TIME", None)

    print()
    if FAILED:
        print("FAILED: %d" % len(FAILED))
        for f in FAILED:
            print("  - " + f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
