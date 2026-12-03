#!/usr/bin/env python3
"""探测 polymas 账号历史的**列表/删除**接口（两套平台各一组候选）。

为什么需要探测：
  写历史的接口是已知的（`/chatim/v1/robot/chat/history/save`），
  但**列表/删除**接口在前端 bundle 里没找到（chat 组件不在 agent_course_app 里）
  ⇒ 只能拿真凭证挨个试 ⇒ 用「状态码 + 响应体形状」判断哪个是真的。

⚠️⚠️ **本脚本不是纯只读**（2026-12-03 纠正）：它会挨个试**候选路径**，
   其中包含 `teach/repo/save-session`（**会真的建空会话**）与几个 `del-*`
   （带空参数 ⇒ 删不掉东西，但 save-session 会留垃圾记录）。
   ⇒ 想看现状请用 **`tools/cleanup_history.py`（默认干读，不加 --apply 不删）**；
   ⇒ 本脚本只在「要挖接口形状」时用，用完记得核验并清掉它建出来的空会话。

用法：
    python3 tools/probe_history_api.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_openai as pm  # noqa: E402
import polymas_crypto  # noqa: E402

KG = "https://kg-knowledge-graph.upstream.example.com/knowledgegraph/gateway/t"

CANDIDATES = [
    # (平台, 路径)
    ("polymas", "/chatim/v1/robot/chat/history/list"),
    ("polymas", "/chatim/v1/robot/chat/history/query"),
    ("polymas", "/chatim/v1/robot/chat/history/page"),
    ("polymas", "/chatim/v1/robot/chat/history/delete"),
    ("polymas", "/chatim/v1/robot/chat/history/del"),
    ("polymas", "/chatim/v1/robot/chat/history/remove"),
    ("polymas", "/chatim/v1/robot/chat/history/clear"),
    ("polymas", "/chatim/v1/robot/chat/history"),
    ("polymas", "/chatim/v1/robot/chat/list"),
    ("polymas", "/chatim/v1/robot/history/list"),
    ("polymas", "/chatim/v1/robot/session/list"),
    ("polymas", "/chatim/v1/robot/conversation/list"),
    ("polymas", "/chatim/v1/robot/chat/history/list-chat"),
    ("polymas", "/chatim/v1/robot/chat/history/list-session"),
    ("polymas", "/chatim/v1/robot/chat/history/del-chat"),
    ("polymas", "/chatim/v1/robot/chat/history/del-session"),
    ("polymas", "/chatim/v1/robot/chat/history/save-chat"),
    ("polymas", "/chatim/v1/robot/chat/history/save-session"),
    ("polymas", "/chatim/v1/robot/chat/history/save"),
    ("kg", "/teach/repo/list-chat"),
    ("kg", "/teach/repo/list-session"),
    ("kg", "/teach/repo/del-chat"),
    ("kg", "/teach/repo/del-session"),
    ("kg", "/teach/repo/del-chat-list"),
    ("kg", "/teach/repo/save-chat"),
    ("kg", "/teach/repo/save-session"),
    ("kg", "/teach/repo/session-detail"),
]


def short(raw: bytes, n: int = 220) -> str:
    return raw.decode("utf-8", "replace")[:n].replace("\n", " ")


def probe_polymas(cfg, up, path: str, body: dict) -> list[tuple[str, int, str]]:
    out = []
    url = pm.CLOUD_API + path
    hdr = up._headers()
    # 变体 A：JSON body
    st, _, raw = pm._urllib_post(url, body, hdr, 30)
    out.append(("json", st, short(raw)))
    # 变体 B：query 参数 + 空 body
    q = urllib.parse.urlencode(body)
    st, _, raw = pm._urllib_post(url + "?" + q, {}, hdr, 30)
    out.append(("query", st, short(raw)))
    return out


def probe_kg(cfg, mapc, path: str, body: dict) -> list[tuple[str, int, str]]:
    out = []
    blob = mapc.blob()
    hdr = mapc._headers()
    # 变体 A：form-urlencoded body（前端 axios 拦截器就是这么发的）
    secret = polymas_crypto.secret_str(body, blob)
    form = urllib.parse.urlencode({"secretStr": secret, "date": int(time.time() * 1000)})
    h2 = dict(hdr)
    h2["Content-Type"] = "application/x-www-form-urlencoded"
    # _urllib_post 只支持 dict body ⇒ 自己拼
    req = urllib.request.Request(KG + path, data=form.encode(),
                                 headers={k: v for k, v in h2.items()})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            st, raw = r.status, r.read()
    except Exception as e:
        st, raw = getattr(e, "code", 0), str(e).encode()
    out.append(("form", st, short(raw)))
    # 变体 B：JSON body {secretStr,date}
    secret2 = polymas_crypto.secret_str(body, blob)
    js = json.dumps({"secretStr": secret2, "date": int(time.time() * 1000)}).encode()
    h3 = dict(hdr)
    h3["Content-Type"] = "application/json"
    req = urllib.request.Request(KG + path, data=js, headers=h3)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            st, raw = r.status, r.read()
    except Exception as e:
        st, raw = getattr(e, "code", 0), str(e).encode()
    out.append(("json-body", st, short(raw)))
    # 变体 C：URL query + JSON body（原样 payload）
    secret3 = polymas_crypto.secret_str(body, blob)
    url = KG + path + "?" + urllib.parse.urlencode(
        {"secretStr": secret3, "date": int(time.time() * 1000)})
    st, _, raw = pm._urllib_post(url, body, hdr, 30)
    out.append(("query+json", st, short(raw)))
    return out


def main() -> int:
    cfg = pm.Config()
    src = cfg.load_credentials()
    cfg.validate()
    print(f"凭证来源：{src}")
    up = pm.Upstream(cfg)
    mapc = pm.MapCourse(cfg)

    # 图谱课标识（list-chat 需要 mapUid/scMapUid）
    kg_body = {"mapUid": "2039169827987841024",
               "scMapUid": "2116067647779602432",
               "dateFormate": int(time.time() * 1000)}
    pm_body = {"pageNum": 1, "pageSize": 10}

    for platform, path in CANDIDATES:
        try:
            if platform == "polymas":
                res = probe_polymas(cfg, up, path, pm_body)
            else:
                res = probe_kg(cfg, mapc, path, kg_body)
        except Exception as e:
            print(f"[{platform}] {path}  ⇒ 异常 {type(e).__name__}: {e}")
            continue
        for variant, st, body in res:
            # 「有戏」的信号：200 且响应体是 JSON（不是 404/500）
            flag = ""
            if st == 200:
                flag = "  ★"
            print(f"[{platform}] {path}  [{variant}] {st}{flag}  {body[:180]}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
