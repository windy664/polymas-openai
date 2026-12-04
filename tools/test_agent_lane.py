#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_agent_lane.py —— **agent 泳道接管**的判据（2026-12-04）。

⭐⭐⭐ 这个判据防的是「12-03 回退过的那个坑」：
   「agent 泳道独立」曾把**纯问答轮**也换成快档模型
   （用户反馈「我选了 netsec-glm 却在用 qwen」）⇒ 12-03 20:57 回退。
   ⇒ 这次重启接管，补了两样：
     ① **判据**：客户端历史里**有没有工具轨迹**
        （role=tool 消息 或 assistant.tool_calls）
        ⇒ 「这轮在干活」才接管；**纯问答轮不动**。
     ② **披露**：接管时日志记 auto=2，且同一条记录里同时有
        model=（客户端指定的）与 upstream=（实际用的）⇒ 不许静默换模型。

⭐ 全离线：桩网关 + 桩上游，**不触网**。
"""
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

import isolate_state  # noqa: F401,E402

import polymas_openai as P  # noqa: E402

FAILED: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  | " + str(detail)[:200]) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)


PROTO = ('{"action": "tool_call", "tool": "read", '
         '"arguments": {"path": "/tmp/pm/agent_test.txt"}}')

TOOLS = [{"type": "function", "function": {
    "name": "read", "description": "读文件",
    "parameters": {"type": "object",
                   "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}]

CLIENT_MODEL = "glm-5.3"     # 客户端显式指定的（= netsec-glm）
LANE_MODEL = "qwen3.7-max"   # 泳道选出来的


class StubGateway(P.Gateway):
    """打桩网关：**完全不联网**（resolve/split_model/resolve_auto 全桩掉）。"""

    def __init__(self):  # noqa: D107
        self.cfg = P.Config()
        self.cfg.api_key = ""
        self.upstream_answer = PROTO
        self.seen: list = []
        self.models: list = []
        #: 该课的模型码（接管的安全兜底靠它 ⇒ 空 ⇒ 不接管）
        self.course_codes: list = ["glm-5.3", "qwen3.7-max"]

    # ── 桩：不联网 ──
    def resolve(self, course: str) -> dict:
        return {"kind": "course", "courseId": "1",
                "courseName": "网络空间安全导论", "botNid": "1",
                "conversationId": "1"}

    def courses(self, refresh: bool = False) -> list:
        return []

    def alias_table(self) -> dict:
        return {}

    def split_model(self, model_str: str):
        return ("网络空间安全导论", CLIENT_MODEL)

    def resolve_auto(self, model_str: str = "", agent_mode: bool = False,
                     prompt_chars: int = 0, force_lane: bool = False):
        if force_lane:
            return ("网络空间安全导论", LANE_MODEL)
        return ("网络空间安全导论", CLIENT_MODEL)

    def _split_course_only(self, model_str: str) -> str:
        return "网络空间安全导论"

    def _course_model_codes(self, course: str) -> list:
        return list(self.course_codes)

    def ask(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        self.models.append(model)
        return self.upstream_answer, "思考中"

    def ask_stream(self, course: str, question: str, model: str = ""):
        self.seen.append(question)
        self.models.append(model)
        yield "reasoning", "思考中"
        yield "answer", self.upstream_answer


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


def main() -> int:
    print("[1] 开关解析")
    old = os.environ.pop("POLYMAS_AGENT_LANE_MODEL", None)
    check("默认 off", P._agent_lane_mode() == "off")
    os.environ["POLYMAS_AGENT_LANE_MODEL"] = "1"
    check("1 ⇒ 保守模式（tool-history）",
          P._agent_lane_mode() == "tool-history")
    os.environ["POLYMAS_AGENT_LANE_MODEL"] = "all"
    check("all ⇒ **当 off**（「全量」档已删：会把纯问答也换成别的模型）",
          P._agent_lane_mode() == "off")
    os.environ["POLYMAS_AGENT_LANE_MODEL"] = "all-agent tokenizer"
    check("乱写 ⇒ 当 off（防误开）", P._agent_lane_mode() == "off")
    os.environ.pop("POLYMAS_AGENT_LANE_MODEL", None)
    if old is not None:
        os.environ["POLYMAS_AGENT_LANE_MODEL"] = old

    print("[2] 工具轨迹判据")
    check("有 role=tool ⇒ True",
          P._has_tool_history([{"role": "user", "content": "x"},
                               {"role": "tool", "content": "y"}]))
    check("有 assistant.tool_calls ⇒ True",
          P._has_tool_history([{"role": "assistant", "content": "",
                                 "tool_calls": [{"function": {"name": "read"}}]}]))
    check("只有 system/user ⇒ False",
          not P._has_tool_history([{"role": "system", "content": "s"},
                                   {"role": "user", "content": "u"}]))
    check("空 ⇒ False", not P._has_tool_history([]))

    log_path = os.path.join(tempfile.mkdtemp(prefix="lane-"), "req.jsonl")
    os.environ["POLYMAS_LOG_FILE"] = log_path

    def scenario(mode: str, with_tool_history: bool, label: str,
                 course_codes=None):
        if mode is None:
            os.environ.pop("POLYMAS_AGENT_LANE_MODEL", None)
        else:
            os.environ["POLYMAS_AGENT_LANE_MODEL"] = mode
        gw = StubGateway()
        if course_codes is not None:
            gw.course_codes = list(course_codes)
        url, _th = serve(gw)
        msgs = [{"role": "system", "content": "S"},
                {"role": "user", "content": "U"}]
        if with_tool_history:
            msgs.append({"role": "assistant", "content": "",
                         "tool_calls": [{"function": {"name": "read",
                                                     "arguments": "{}"}}]})
            msgs.append({"role": "tool", "content": "R"})
        code, _body = post(url, {"model": "netsec-glm", "messages": msgs,
                                 "tools": TOOLS, "stream": False})
        used = gw.models[-1] if gw.models else "(没调用上游)"
        check("%s ⇒ HTTP 200" % label, code == 200, str(code))
        return used

    print("[3] 端到端（桩上游）")
    used_off = scenario(None, True, "默认 off（有工具轨迹）")
    check("默认 off ⇒ 客户端指定的模型赢（不被接管）",
          used_off == CLIENT_MODEL, used_off)

    used_tool = scenario("1", True, "保守模式（有工具轨迹）")
    check("保守模式 + 有工具轨迹 ⇒ **接管**到泳道模型",
          used_tool == LANE_MODEL, used_tool)

    used_plain = scenario("1", False, "保守模式（纯问答轮）")
    check("保守模式 + 纯问答轮 ⇒ **不接管**（12-03 的坑不重犯）",
          used_plain == CLIENT_MODEL, used_plain)

    # ⛔ **「全量」档已删**（2026-12-04 用户明确否决）：
    #   「全量」= 连纯问答轮也换成别的模型 ⇒「我选了这个模型就变成全是别的模型」
    #   ⇒ 现在写 "all" 只会落到 off ⇒ **不接管**。
    used_all = scenario("all", True, "all 值（已删该档）")
    check("写 all ⇒ **不接管**（全量档已删）",
          used_all == CLIENT_MODEL, used_all)

    # ⭐ 安全兜底：该课模型列表拿不到 ⇒ **不接管**
    #   （否则 resolve_auto 会退回全量候选 ⇒ 混着图谱课的 kg-* 模型）
    used_nocodes = scenario("1", True, "该课模型列表为空", course_codes=[])
    check("该课模型列表为空 ⇒ **不接管**（安全兜底）",
          used_nocodes == CLIENT_MODEL, used_nocodes)

    os.environ.pop("POLYMAS_AGENT_LANE_MODEL", None)

    print("[4] 披露：接管时日志记 auto=2，且同时有 model 与 upstream")
    rows = []
    if os.path.exists(log_path):
        for line in open(log_path, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    taken = [r for r in rows if int(r.get("auto") or 0) == 2]
    # ⭐ 恰好 1 次：只有「保守模式 + 有工具轨迹」那一个场景接管
    #   （默认 off / 纯问答轮 / all 值 / 课程模型列表为空 ⇒ 都不接管）
    check("日志里恰好 1 条 auto=2（只有用工具的那轮接管）", len(taken) == 1,
          "auto=2 记录数 %d / 共 %d" % (len(taken), len(rows)))
    if taken:
        r = taken[-1]
        check("同一条记录里有 model=（客户端指定的）",
              str(r.get("model") or "") == "netsec-glm", str(r.get("model")))
        check("同一条记录里有 upstream=（实际用的）",
              str(r.get("upstream") or "") == LANE_MODEL, str(r.get("upstream")))
    else:
        check("同一条记录里有 model=（客户端指定的）", False, "没有 auto=2 记录")
        check("同一条记录里有 upstream=（实际用的）", False, "没有 auto=2 记录")

    print("")
    print("—— 失败 %d 项 ——" % len(FAILED))
    if FAILED:
        print("失败项: " + ", ".join(FAILED))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
