#!/usr/bin/env python3
"""test_map_kimi.py —— 图谱课「AI 学伴路」（kg-kimi 等）的离线自检。

⭐ 全部**离线**：不发上游请求、不写生产 speed.json。

判据（每条一个）：
  ① 模型码 → 上游 model 值（KIMI/豆包/通义/文心）与前端 AI_MODEL_OPTIONS 一致；
  ② 扁平别名（math-kimi / cs-kimi）能解析成「课程 + kg-*」；
  ③ **指定 kg-* ⇒ 走 AI 学伴路**；不指定 ⇒ 仍走 Dify 路（默认行为不变）；
  ④ 图谱课 + 别的模型码 ⇒ 明确报错（并提示 kg-* 怎么用）；
  ⑤ 课代表课 + kg-* ⇒ 明确报错（别把图谱课的模型码发给 polymas 上游）；
  ⑥ SSE 解析：event TEXT 拼答案，END 收尾；
  ⑦ **每次都新建会话 id**（沿用旧的 ⇒ 会串到上一门课/上一问）；
     ⚠️ 桩必须**照抄真实上游的封装**（SSE 包装 data:{...}），
        否则测不出解析 bug（线上 conv 恒空 ⇒ 平台默认会话 ⇒ 串上下文）；
  ⑧ 响应解析：**纯 JSON 与 SSE 包装都要认**，坏输入不抛异常。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

_TMP = tempfile.mkdtemp(prefix="polymas-mapkimi-")
os.environ["POLYMAS_SPEED_FILE"] = os.path.join(_TMP, "speed.json")

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


class _FakeMap:
    """桩：记录被调用的是哪条路。"""

    def __init__(self) -> None:
        self.assistant_calls: list = []
        self.dify_calls: list = []

    def chat(self, map_uid, sc_map_uid, question, *a, **kw):
        self.dify_calls.append((map_uid, sc_map_uid, question))
        return "Dify 路答案（课程知识库）", "conv-dify", []

    def chat_stream(self, map_uid, sc_map_uid, question, *a, **kw):
        self.dify_calls.append((map_uid, sc_map_uid, question))
        yield "Dify 流式"

    def chat_assistant(self, map_uid, sc_map_uid, question, model_value="KIMI",
                       course_name=""):
        self.assistant_calls.append((map_uid, sc_map_uid, question, model_value))
        return f"AI 学伴路答案（{model_value}）", "conv-assistant"

    def chat_assistant_stream(self, map_uid, sc_map_uid, question,
                              model_value="KIMI", course_name=""):
        self.assistant_calls.append((map_uid, sc_map_uid, question, model_value))
        yield f"AI 学伴流式（{model_value}）"


class _FakeGW(P.Gateway):
    def __init__(self, kind: str = "mapCourse"):
        self.kind = kind
        self.mapc = _FakeMap()
        self.traced: list = []

    def resolve(self, course: str) -> dict:
        if self.kind == "mapCourse":
            return {"kind": "mapCourse", "courseId": "c1",
                    "courseName": "高等数学I(理)2026年秋冬学期",
                    "mapUid": "2094326312302137344",
                    "scMapUid": "2102376296069148672"}
        return {"kind": "hikeAiCourse", "courseId": "c2",
                "courseName": "网络空间安全导论", "appCode": "YGDPffRC7I"}

    def _trace(self, kind: str, *args, **kw) -> None:
        self.traced.append(kw)

    def _breaker_open(self) -> bool:
        return False

    def _breaker_ok(self) -> None:
        pass

    def _breaker_fail(self, *a, **kw) -> None:
        pass


class _FakeResp:
    def __init__(self, lines):
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        pass


def main() -> int:
    # ① 模型码映射
    m = P.KG_ASSISTANT_MODELS
    check_("① kg-kimi → KIMI", m.get("kg-kimi") == "KIMI", str(m))
    check_("① kg-doubao → 豆包", m.get("kg-doubao") == "豆包", str(m))
    check_("① kg-tongyi → 通义千问", m.get("kg-tongyi") == "通义千问", str(m))
    check_("① kg-wenxin → 文心一言", m.get("kg-wenxin") == "文心一言", str(m))
    check_("① kg-deepseek → DeepSeek", m.get("kg-deepseek") == "DeepSeek", str(m))
    # ⚠️ 「大明白 4.0」的 value 与 DeepSeek 相同 ⇒ 只能靠 id `damingbai` 区分
    check_("① kg-damingbai → damingbai", m.get("kg-damingbai") == "damingbai",
          str(m))
    check_("① kg-bot → bot", m.get("kg-bot") == "bot", str(m))

    # ② 扁平别名
    al = P.MODEL_ALIASES
    check_("② math-kimi 别名", al.get("math-kimi") == "高等数学I/kg-kimi",
          str(al.get("math-kimi")))
    check_("② cs-kimi 别名", al.get("cs-kimi") == "程序设计基础/kg-kimi",
          str(al.get("cs-kimi")))

    # ②b split_model
    class _GW(P.Gateway):
        def __init__(self):
            self._codes = set(P.KG_ASSISTANT_MODELS) | {"glm-5.3"}

        def alias_table(self):
            return P.MODEL_ALIASES

        def _match_model_code(self, s):
            return s if s in self._codes else ""

    gw = _GW()
    c, u = gw.split_model("polymas/高等数学I(理)/kg-kimi")
    check_("②b split_model 课程+kg-kimi",
          c == "高等数学I(理)" and u == "kg-kimi", f"{c!r} {u!r}")
    c, u = gw.split_model("math-kimi")
    check_("②b split_model 扁平别名",
          c == "高等数学I" and u == "kg-kimi", f"{c!r} {u!r}")

    # ③ 图谱课 + kg-kimi ⇒ AI 学伴路
    g = _FakeGW("mapCourse")
    ans, _r = g.ask("高等数学I(理)", "问题？", "kg-kimi")
    check_("③ kg-kimi 走 AI 学伴路",
          len(g.mapc.assistant_calls) == 1 and not g.mapc.dify_calls,
          f"assistant={g.mapc.assistant_calls} dify={g.mapc.dify_calls}")
    check_("③ 传给上游的 model 值是 KIMI",
          bool(g.mapc.assistant_calls) and g.mapc.assistant_calls[0][3] == "KIMI",
          str(g.mapc.assistant_calls))
    check_("③ 答案来自 AI 学伴路", "AI 学伴路答案" in ans, ans)

    # ③b 图谱课 + 默认模型 ⇒ 仍走 Dify 路（默认行为不变）
    g2 = _FakeGW("mapCourse")
    g2.ask("高等数学I(理)", "问题？", P.DEFAULT_MODEL)
    check_("③b 默认模型仍走 Dify 路",
          len(g2.mapc.dify_calls) == 1 and not g2.mapc.assistant_calls,
          f"dify={g2.mapc.dify_calls} assistant={g2.mapc.assistant_calls}")

    # ④ 图谱课 + 不认识的模型码 ⇒ 报错并提示 kg-*
    g3 = _FakeGW("mapCourse")
    try:
        g3.ask("高等数学I(理)", "问题？", "glm-5.3")
        check_("④ 图谱课+别的模型报错", False, "没抛错")
    except ValueError as e:
        check_("④ 图谱课+别的模型报错", "kg-kimi" in str(e), str(e))

    # ⑤ 课代表课 + kg-* ⇒ 报错
    g4 = _FakeGW("hikeAiCourse")
    try:
        g4.ask("网络空间安全导论", "问题？", "kg-kimi")
        check_("⑤ 课代表课+kg-* 报错", False, "没抛错")
    except ValueError as e:
        check_("⑤ 课代表课+kg-* 报错", "图谱课" in str(e), str(e))

    # ⑥ SSE 解析
    lines = [
        "id:1", "event:TEXT", 'data:{"text":"你好"}', "",
        "id:2", "event:TEXT", 'data:{"text":"，世界"}', "",
        "id:3", "event:FULL_TEXT", 'data:{"text":"你好，世界"}', "",
        "id:4", "event:END", "data:{}", "",
    ]
    lines = [ln.encode("utf-8") for ln in lines]
    orig = P._urllib_post_stream
    captured: dict = {}

    def _fake_stream(url, body, headers, timeout):
        captured["url"] = url
        captured["body"] = body
        captured["headers"] = headers
        return _FakeResp(lines)

    P._urllib_post_stream = _fake_stream
    try:
        mc = P.MapCourse.__new__(P.MapCourse)
        mc.cfg = P.Config.__new__(P.Config)
        mc.cfg.cookie = "jt-cas=TICKET; CASLOGC=%7B%22userId%22%3A123456789%7D"
        mc.cfg.kg_timeout = 60
        mc.assistant_conversation = lambda: "CONV-NEW"
        out, conv = mc.chat_assistant("2094326312302137344",
                                      "2102376296069148672", "问题？",
                                      "KIMI", "高等数学I(理)")
        check_("⑥ SSE 拼出答案", out == "你好，世界", out)
        check_("⑥ 会话 id 传下去了",
               captured["body"].get("conversationId") == "CONV-NEW",
               str(captured["body"].get("conversationId")))
        check_("⑥ 请求体带 model=KIMI",
               captured["body"].get("model") == "KIMI",
               str(captured["body"].get("model")))
        check_("⑥ 请求体带课程三元组",
               json.loads(captured["body"]["relation_id_list"])[0]["map_uid"]
               == "2094326312302137344", captured["body"]["relation_id_list"])
        check_("⑥ URL 带数字 userId", "userId=123456789" in captured["url"],
               captured["url"])
    finally:
        P._urllib_post_stream = orig

    # ⑦ 会话 id：每次都新建（桩计数）
    # ⚠️ 桩必须照抄真实上游的封装：上游是 **SSE 包装**
    #    data:{"code":"200","data":"...","success":true}
    #    （原桩用纯 JSON ⇒ 测不出解析 bug ⇒ 线上 conv 恒空 ⇒ 串上下文）
    mc2 = P.MapCourse.__new__(P.MapCourse)
    mc2.cfg = P.Config.__new__(P.Config)
    mc2.cfg.cookie = "CASLOGC=%7B%22userId%22%3A123456789%7D"
    mc2.cfg.kg_timeout = 60
    calls = {"n": 0}

    def _fake_get(url, headers, timeout):
        calls["n"] += 1
        payload = json.dumps({"code": "200", "data": f"CONV{calls['n']}",
                              "success": True}, ensure_ascii=False)
        return 200, {}, (f"data:{payload}\n\n").encode()

    orig_get = P._urllib_get
    P._urllib_get = _fake_get
    try:
        c1 = mc2.assistant_conversation()
        c2v = mc2.assistant_conversation()
        check_("⑦ 每次新建会话", c1 != c2v and calls["n"] == 2, f"{c1} {c2v}")
    finally:
        P._urllib_get = orig_get

    # ⑧ 响应解析：两种封装都要认 + 坏输入不炸
    check_("⑧ SSE 包装能解析",
           P._json_or_sse(b'data:{"code":"200","data":"abc"}').get("data")
           == "abc", "SSE 包装解析失败")
    check_("⑧ 纯 JSON 也能解析",
           P._json_or_sse(b'{"code":"200","data":"xyz"}').get("data")
           == "xyz", "纯 JSON 解析失败")
    check_("⑧ 坏输入不抛异常",
           P._json_or_sse(b"not json at all") == {},
           "坏输入应返回空 dict")

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：" + "、".join(FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
