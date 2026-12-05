#!/usr/bin/env python3
"""tools/gen_http_cases.py —— 生成 tools/fixtures/http_cases.json（阶段 4b-2）。

覆盖：响应外壳 / 鉴权 / GET 路由 / POST 早退。

⚠️ 两条 Python 现状（判据要照抄，不许顺手改）：
   ① **诊断端点不校验 auth**：do_GET 里只有 /v1/models 走 _check_auth；
      /polymas/models、/polymas/env、/polymas/courses 都不校验。
   ② **Content-Length 决定读多少**：没有这个头 ⇒ read(0) ⇒ b"" 是 falsy
      ⇒ 退回 b"{}" ⇒ **请求体被完全忽略**。

⚠️ 不覆盖「客户端发非对象 JSON（[1,2]）」：Python 侧 AttributeError 冒到
   socketserver（连接被重置），对拍做不出稳定形状 ⇒ 记入 docs 待修清单。
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "http_cases.json")
DQ = chr(34)
EMOJI = chr(0x1F600)

cases = []


def add(cid, method, path, covers, **kw):
    c = {"id": cid, "method": method, "path": path, "covers": covers}
    c.update(kw)
    cases.append(c)


def add_post(cid, covers, body, path="/v1/chat/completions", **kw):
    """POST 用例：默认按 body 的**字节数**写 Content-Length（手写容易错）"""
    h = dict(kw.pop("headers", {}) or {})
    h["Content-Length"] = str(len(body.encode("utf-8")))
    add(cid, "POST", path, covers, body=body, headers=h, **kw)


# ── GET /health ──
add("h_default", "GET", "/health", ["health"])
add("h_env", "GET", "/health", ["health", "mode_env"],
    env={"POLYMAS_CLEAN_TIME": "always", "POLYMAS_AGENT_LANE_MODEL": "1"})
add("h_bogus", "GET", "/health", ["health", "mode_bogus"],
    env={"POLYMAS_CLEAN_TIME": "bogus", "POLYMAS_AGENT_LANE_MODEL": "nope"})
add("h_upper", "GET", "/health", ["health", "mode_case"],
    env={"POLYMAS_AGENT_LANE_MODEL": "ON", "POLYMAS_CLEAN_TIME": "AGENT"})
add("h_query", "GET", "/health?x=1", ["health", "path_query"])

# ── GET /polymas/models ──
add("m_plain", "GET", "/polymas/models", ["models"])
add("m_course", "GET", "/polymas/models?course=%E7%BD%91%E7%BB%9C%E7%A9%BA%E9%97%B4%E5%AE%89%E5%85%A8%E5%AF%BC%E8%AE%BA",
    ["models", "models_query"])
add("m_throw", "GET", "/polymas/models", ["models_throw"], throw_models=True)

# ── GET /polymas/env ──
add("e_ok", "GET", "/polymas/env", ["env"])
add("e_throw", "GET", "/polymas/env", ["env_throw"], throw_env=True)

# ── GET 404 ──
add("g_404", "GET", "/nope", ["not_found"])
add("g_404_query", "GET", "/nope?x=1", ["not_found", "path_query"])
add("g_root", "GET", "/", ["not_found"])

# ── 诊断端点**不**校验 auth（Python 现状）──
add("a_diag_open", "GET", "/polymas/models", ["auth_diag_open"], api_key="KEY123")
add("a_diag_env", "GET", "/polymas/env", ["auth_diag_open"], api_key="KEY123")
add("a_health_open", "GET", "/health", ["auth_diag_open"], api_key="KEY123")

# ── POST 早退 ──
add_post("p_404", ["post_not_found"], "{}", path="/v1/other")
add_post("p_404_query", ["post_not_found"], "{}", path="/v1/chat/completions?x=1")
add("p_badjson", "POST", "/v1/chat/completions", ["post_bad_json"],
    headers={"Content-Length": "3"}, body="{ x")
add("p_empty", "POST", "/v1/chat/completions", ["post_empty_body"],
    headers={"Content-Length": "0"}, body="")
add("p_no_cl", "POST", "/v1/chat/completions", ["post_no_cl"], body="")
add_post("p_ok", ["post_ok"], "{" + DQ + "model" + DQ + ": " + DQ + "polymas" + DQ + "}")
add_post("p_tools_str", ["post_tools_bad", "post_log"],
         "{" + DQ + "tools" + DQ + ": " + DQ + "nope" + DQ + ", " + DQ + "stream" + DQ + ": 1}")
add_post("p_tools_dict", ["post_tools_bad", "post_log"],
         "{" + DQ + "tools" + DQ + ": {}}")
add_post("p_tools_str_nostream", ["post_tools_bad", "post_log"],
         "{" + DQ + "tools" + DQ + ": 7}")
add_post("p_tools_null", ["post_tools_null"], "{" + DQ + "tools" + DQ + ": null}")
add_post("p_tools_empty", ["post_tools_empty"], "{" + DQ + "tools" + DQ + ": []}")
add_post("p_astral", ["post_ok"], "{" + DQ + "q" + DQ + ": " + DQ + "U0001F600" + DQ + "}")

# ── Content-Length 的边界（Python: `int(headers.get("Content-Length", "0"))`）──
#    ⚠️ 头**存在**但不是合法整数 ⇒ ValueError 冒到 socketserver（连接被重置）
add("p_cl_abc", "POST", "/v1/chat/completions", ["cl_bad_int"],
    headers={"Content-Length": "abc"}, body="{}")
add("p_cl_hex", "POST", "/v1/chat/completions", ["cl_bad_int"],
    headers={"Content-Length": "0x10"}, body="{}")
add("p_cl_empty", "POST", "/v1/chat/completions", ["cl_bad_int"],
    headers={"Content-Length": ""}, body="{}")
add("p_cl_float", "POST", "/v1/chat/completions", ["cl_bad_int"],
    headers={"Content-Length": "1.5"}, body="{}")
add("p_cl_neg", "POST", "/v1/chat/completions", ["cl_neg"],
    headers={"Content-Length": "-1"}, body="{}")
add("p_cl_big", "POST", "/v1/chat/completions", ["cl_big"],
    headers={"Content-Length": "999"}, body="{}")
add("p_cl_pad", "POST", "/v1/chat/completions", ["cl_pad", "post_ok"],
    headers={"Content-Length": " 2 "}, body="{}")
add("p_cl_short", "POST", "/v1/chat/completions", ["cl_short", "post_bad_json"],
    headers={"Content-Length": "2"}, body="{" + DQ + "a" + DQ + ": 1}")
add("p_cl_underscore", "POST", "/v1/chat/completions", ["cl_underscore", "post_ok"],
    headers={"Content-Length": "1_0"}, body="{}")

# ── stream 的**真值**（Python bool()）—— tools 非数组那条日志字段 ──
add_post("p_stream_empty_list", ["post_tools_bad", "post_log", "stream_truthy"],
         "{" + DQ + "tools" + DQ + ": 1, " + DQ + "stream" + DQ + ": []}")
add_post("p_stream_zero", ["post_tools_bad", "post_log", "stream_truthy"],
         "{" + DQ + "tools" + DQ + ": 1, " + DQ + "stream" + DQ + ": 0}")
add_post("p_stream_emptystr", ["post_tools_bad", "post_log", "stream_truthy"],
         "{" + DQ + "tools" + DQ + ": 1, " + DQ + "stream" + DQ + ": " + DQ + DQ + "}")
add_post("p_stream_str0", ["post_tools_bad", "post_log", "stream_truthy"],
         "{" + DQ + "tools" + DQ + ": 1, " + DQ + "stream" + DQ + ": " + DQ + "0" + DQ + "}")
add_post("p_stream_obj", ["post_tools_bad", "post_log", "stream_truthy"],
         "{" + DQ + "tools" + DQ + ": 1, " + DQ + "stream" + DQ + ": {}}")

# ── 非法 UTF-8（Python json.loads(bytes) ⇒ UnicodeDecodeError ⇒ 400）──
add("p_badutf8", "POST", "/v1/chat/completions", ["post_bad_utf8"],
    headers={"Content-Length": "9"}, body_hex="7b2261223a22ff227d")

# ── 非对象 JSON（**已知偏差**，两边都要钉住）──
#    Python: json.loads 成功 ⇒ 后面 req.get() 抛 AttributeError ⇒ 连接被重置
#    TS    : 回 400 bad json（记入 docs/TS侧待修清单-2026-12-05.md）
add_post("p_nonobj_list", ["post_non_object"], "[1, 2]")
add_post("p_nonobj_str", ["post_non_object"], DQ + "hello" + DQ)
add_post("p_nonobj_num", ["post_non_object"], "7")

# ── POST 鉴权 ──
add_post("p_auth_401", ["auth_401"], "{}", api_key="KEY123")
add_post("p_auth_ok", ["auth_ok"], "{}", api_key="KEY123",
         headers={"Authorization": "Bearer KEY123"})
add_post("p_auth_wrong", ["auth_401"], "{}", api_key="KEY123",
         headers={"Authorization": "Bearer WRONG"})
add_post("p_auth_lower", ["auth_ok", "header_case"], "{}", api_key="KEY123",
         headers={"authorization": "Bearer KEY123"})
add_post("p_auth_pad", ["auth_ok"], "{}", api_key="KEY123",
         headers={"Authorization": "  Bearer KEY123  "})
add_post("p_auth_nobearer", ["auth_401"], "{}", api_key="KEY123",
         headers={"Authorization": "KEY123"})

FIX = {
    "api_key": "",
    "models": [{"modelCode": "x", "modelName": "X", "reasoningEffort": "a,b"}],
    "freshness": {
        "fresh": True,
        "started_at_iso": "2026-12-06 00:00:00",
        "source_newest_iso": "2026-12-06 00:00:00",
        "stale_files": [],
    },
    "env_report": {"capabilities": {"gh": {"ok": True}}, "rendered": "x", "probes": ["gh"]},
    "cases": cases,
}

io.open(OUT, "w", encoding="utf-8").write(json.dumps(FIX, ensure_ascii=False, indent=1))
print("生成 %d 条 HTTP 用例 -> %s" % (len(cases), OUT))
