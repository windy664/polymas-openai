#!/usr/bin/env python3
"""判别式探测：① chatim 能不能区分「路径不存在」和「参数不对」；
② KG 侧 list-chat 认哪种 sourceId / conversationId 形状。

用法：python3 tools/probe_history_shapes.py
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_openai as pm          # noqa: E402
import polymas_crypto                # noqa: E402

KG = "https://kg-knowledge-graph.upstream.example.com/knowledgegraph/gateway/t"
MAP_UID = "2039169827987841024"
SC_MAP_UID = "2116067647779602432"


def kg_post(mapc, path: str, payload: dict) -> dict:
    blob = mapc.blob()
    secret = polymas_crypto.secret_str(payload, blob)
    body = json.dumps({"secretStr": secret,
                       "date": int(time.time() * 1000)}).encode()
    hdr = dict(mapc._headers())
    hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(KG + path, data=body, headers=hdr)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"_err": f"{type(e).__name__}: {e}"}


def main() -> int:
    cfg = pm.Config()
    src = cfg.load_credentials()
    cfg.validate()
    print(f"凭证来源：{src}")
    up = pm.Upstream(cfg)
    mapc = pm.MapCourse(cfg)

    # ── ① chatim 判别：真路径 vs 假路径，响应是否不同？──────────
    print("\n=== ① chatim 路径判别 ===")
    body = {"appCode": "YGDPffRC7I", "userNid": cfg.user_nid,
            "question": "ping", "metadata": {}}
    for path in ["/chatim/v1/robot/chat/history/list",
                 "/chatim/v1/robot/chat/history/save",
                 "/chatim/v1/robot/chat/history/zzz-nonexistent-xyz",
                 "/chatim/v1/robot/zzz-nonexistent-xyz"]:
        st, _, raw = pm._urllib_post(pm.CLOUD_API + path, body, up._headers(), 30)
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
            brief = {k: j.get(k) for k in ("code", "msg", "message", "success")}
        except Exception:
            brief = raw[:120].decode("utf-8", "replace")
        print(f"  {path} → HTTP {st}  {brief}")

    # ── ② KG list-chat：各种 sourceId / conversationId 形状 ──────
    print("\n=== ② KG list-chat 形状 ===")
    shapes = [
        ("mapUid+scMapUid", {"mapUid": MAP_UID, "scMapUid": SC_MAP_UID}),
        ("sourceId=scMapUid", {"sourceId": SC_MAP_UID}),
        ("sourceId=mapUid", {"sourceId": MAP_UID}),
        ("sourceId=scMapUid,conversationId空", {"sourceId": SC_MAP_UID, "conversationId": ""}),
        ("sourceId=mapUid,conversationId空", {"sourceId": MAP_UID, "conversationId": ""}),
        ("courseId=scMapUid", {"courseId": SC_MAP_UID}),
        ("mapUid only", {"mapUid": MAP_UID}),
        ("scMapUid only", {"scMapUid": SC_MAP_UID}),
        ("空", {}),
    ]
    for name, payload in shapes:
        payload = dict(payload)
        payload["dateFormate"] = int(time.time() * 1000)
        r = kg_post(mapc, "/teach/repo/list-chat", payload)
        data = r.get("data")
        n = len(data) if isinstance(data, list) else data
        print(f"  [{name}] code={r.get('code')} msg={r.get('message')} 条数={n}")

    print("\n=== ③ KG list-session 形状 ===")
    for name, payload in shapes:
        payload = dict(payload)
        payload["dateFormate"] = int(time.time() * 1000)
        r = kg_post(mapc, "/teach/repo/list-session", payload)
        data = r.get("data")
        n = len(data) if isinstance(data, list) else data
        print(f"  [{name}] code={r.get('code')} msg={r.get('message')} 条数={n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
