#!/usr/bin/env python3
"""kg_probe.py —— 图谱课上游的**只读/一次性**探测工具（真打上游）。

⚠️⚠️ 每次运行都会**真的请求上游**：
   · config    —— 读按课配置（ai/config/qa/info）⇒ 不产生聊天记录
   · deepseek  —— 对照 deepseek 直答的两条路径 ⇒ 会产生 Dify 会话记录（删不掉）
   · platform  —— 试探 AI 学伴那条带 model 的路（KIMI）⇒ 视上游实现而定

默认干跑：加 --live 才真发。

用法：
  python3 tools/kg_probe.py config --live
  python3 tools/kg_probe.py deepseek --live
  python3 tools/kg_probe.py platform --live --model KIMI
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_crypto  # noqa: E402

KG_AI_RUN = "https://kg-ai-run.upstream.example.com/run/gateway/t"
KG_DIFY_V1 = "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1"
KG_DEEPSEEK_V2 = ("https://kg-dify-proxy.upstream.example.com/dify/gateway/t"
                  "/deepseek/deepseek-qa-v2")
KG_DIFY_ROOT = "https://kg-dify-proxy.upstream.example.com/dify/gateway/t"
PLATFORM_STREAM = ("https://ai-knowledge-map-platform.upstream.example.com"
                   "/knowledgemap/gateway/t/qa/platform/stream")
KG_ORIGIN = "https://upstream-web.upstream.example.com"
SIGN_SALT = "8ZflKEagfL"

COOKIE_FILE = os.path.expanduser(
    "~/.local/share/polymas-openai/cookies.json")

# 图谱课两门课（scMapUid 是平台侧 courseId）
COURSES = {
    "高等数学I(理)": {"sc": "2102376296069148672",
                      "map": "2094326312302137344"},
    "程序设计基础": {"sc": "2116067647779602432",
                    "map": "2039169827987841024"},
}


def load_cookies() -> dict:
    try:
        d = json.load(open(COOKIE_FILE, encoding="utf-8"))
    except Exception as exc:  # pragma: no cover
        raise SystemExit(f"读不到 cookie 文件 {COOKIE_FILE}: {exc}")
    if isinstance(d, list):
        d = {c.get("name"): c.get("value", "") for c in d}
    return d


def cookie_header(m: dict) -> str:
    return "; ".join(f"{k}={v}" for k, v in m.items()
                     if k not in ("AI-POLY-UINFO",))


def cas_token(m: dict) -> str:
    return (m.get("zhs-jt-cas") or m.get("jt-cas") or "")


def kg_headers(m: dict) -> dict:
    return {
        "Cookie": cookie_header(m),
        "Authorization": cas_token(m),
        "Content-Type": "application/json",
        "accept": "application/json, text/plain, */*",
        "Origin": KG_ORIGIN,
        "Referer": KG_ORIGIN + "/",
        "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    }


def http_get(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={
        "User-Agent": kg_headers({})["User-Agent"]})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.read().decode("utf-8", "replace")


_BLOB: dict = {}


def blob() -> str:
    if "v" not in _BLOB:
        _BLOB["v"] = polymas_crypto.fetch_enc_blob(http_get, 6)
    return _BLOB["v"]


def post(url: str, body, headers: dict, timeout: int = 60):
    data = body if isinstance(body, bytes) else json.dumps(
        body, ensure_ascii=False).encode()
    safe = {k: (v.encode("latin-1", "replace").decode("latin-1")
                if any(ord(c) > 127 for c in v) else v)
            for k, v in headers.items()}
    req = urllib.request.Request(url, data=data, headers=safe, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc).encode()


def sort_ascii(obj: dict) -> str:
    """复刻前端 sortASCII：按 key 排序，拼 k=v&k=v（值用 JS 字符串化语义）。"""
    def jsval(v):
        if v is True:
            return "true"
        if v is False:
            return "false"
        if v is None:
            return "null"
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, (list, dict)):
            return str(v)
        return str(v)
    parts = [f"{k}={jsval(obj[k])}" for k in sorted(obj)]
    return "&".join(parts)


def sign(body: dict) -> str:
    filtered = {k: v for k, v in body.items()
                if v != "" and v is not None and v != [] and v != {}}
    return hashlib.md5((SIGN_SALT + sort_ascii(filtered)).encode()).hexdigest()


def show(label: str, status: int, raw: bytes, limit: int = 500) -> None:
    txt = raw.decode("utf-8", "replace")
    print(f"  [{label}] HTTP {status} · {len(raw)} bytes")
    print("   ", txt[:limit].replace("\n", "\\n"))


# ── ① 按课配置 ─────────────────────────────────────────────────────────────
def cmd_config(live: bool) -> int:
    m = load_cookies()
    print("CAS 票据长度:", len(cas_token(m)))
    for name, ids in COURSES.items():
        print(f"\n=== {name} ===")
        for idlabel, cid in (("scMapUid", ids["sc"]), ("mapUid", ids["map"])):
            payload = {"courseId": cid, "mapUid": ids["map"],
                       "dateFormate": int(time.time() * 1000)}
            q = polymas_crypto.signed_query(payload, blob())
            url = KG_AI_RUN + "/ai/config/qa/info?" + q
            if not live:
                print(f"  (dry-run) {idlabel}={cid} → {url.split('?')[0]}?…")
                continue
            st, raw = post(url, payload, kg_headers(m), 60)
            show(f"query-json {idlabel}", st, raw, 700)
            if st == 200:
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    continue
                data = obj.get("data") or {}
                lm = data.get("lmJson")
                print("   data.lmJson:", json.dumps(
                    json.loads(lm), ensure_ascii=False, indent=2)
                    if lm else None)
    return 0


# ── ④ 教师/管理侧「模型设置」查询（lmJson 在这里）────────────────────────
TEACHER_MODEL_SETTING = ("https://kg-knowledge-course.upstream.example.com"
                         "/course/gateway/t/large/model/setting/query")


def cmd_teacher(live: bool) -> int:
    """教师侧 axios 是 form-urlencoded **且不加密**（无 secretStr）⇒ 两种都试。"""
    m = load_cookies()
    headers = {
        "Cookie": cookie_header(m),
        "Authorization": cas_token(m),
        "Content-Type": "application/x-www-form-urlencoded",
        "accept": "application/json, text/plain, */*",
        "Origin": KG_ORIGIN,
        "Referer": KG_ORIGIN + "/",
        "User-Agent": kg_headers(m)["User-Agent"],
    }
    for name, ids in COURSES.items():
        print(f"\n=== {name} ===")
        for idlabel, cid in (("scMapUid", ids["sc"]), ("mapUid", ids["map"])):
            form = urllib.parse.urlencode({
                "courseId": cid, "dateFormate": int(time.time() * 1000)})
            if not live:
                print(f"  (dry-run) {idlabel}={cid}")
                continue
            st, raw = post(TEACHER_MODEL_SETTING, form.encode(), headers, 60)
            show(f"teacher form {idlabel}", st, raw, 900)
            try:
                obj = json.loads(raw.decode("utf-8", "replace"))
                lm = (obj.get("data") or {}).get("lmJson")
                if lm:
                    print("   lmJson:", json.dumps(json.loads(lm),
                                                 ensure_ascii=False, indent=2))
            except Exception:
                pass
    return 0


# ── ② deepseek 直答：两条路径对照 ─────────────────────────────────────────
def _kg_payload(map_uid: str, sc_map_uid: str, question: str) -> dict:
    data_info = json.dumps({
        "history_recores": "",
        "relation_id_list": [{"map_uid": map_uid, "sc_map_uid": sc_map_uid}],
        "top_k": 5, "threshold": 0.95,
    }, ensure_ascii=False)
    return {
        "query": question,
        "response_mode": "streaming",
        "taskType": "chat-message",
        "user_id": "",
        "conversation_id": "",
        "data_info": data_info,
        "chat_id": "",
    }


def cmd_deepseek(live: bool) -> int:
    m = load_cookies()
    q = "这门课一共有多少学分和学时？"
    ids = COURSES["高等数学I(理)"]
    payload = _kg_payload(ids["map"], ids["sc"], q)
    body = {"secretStr": polymas_crypto.secret_str(payload, blob()),
            "date": int(time.time() * 1000)}
    for label, url in (("前端路径 deepseek-qa-v2", KG_DEEPSEEK_V2),
                       ("网关当前路径(根)", KG_DIFY_ROOT)):
        if not live:
            print(f"  (dry-run) {label} → {url}")
            continue
        st, raw = post(url, body, kg_headers(m), 120)
        show(label, st, raw, 700)
    return 0


# ── ③ AI 学伴 platform/stream（带 model=KIMI）─────────────────────────────
def cmd_platform(live: bool, model: str, course: str) -> int:
    m = load_cookies()
    ids = COURSES[course]
    data_info = json.dumps({
        "history_recores": "",
        "relation_id_list": [{"course_id": ids["sc"], "map_uid": ids["map"],
                               "sc_map_uid": ids["sc"]}],
        "top_k": 5, "threshold": 0.95,
    }, ensure_ascii=False)
    body = {
        "query": "这门课一共有多少学分和学时？",
        "course_name": course,
        "node_name": "",
        "data_info": data_info,
        "model": model,
        "intention": "",
        "user_id": "",
        "courseId": ids["sc"],
        "course_id": ids["sc"],
        "conversationId": "",
        "isBaseCourse": False,
        "stream": True,
    }
    url = PLATFORM_STREAM + "?sign=" + sign(body)
    if not live:
        print("  (dry-run) POST", PLATFORM_STREAM, "sign=" + sign(body))
        print("  body =", json.dumps(body, ensure_ascii=False, indent=2)[:900])
        return 0
    headers = {
        "Cookie": cookie_header(m),
        "service-code": "SI_POLYMAS",
        "content-type": "application/json",
        "Origin": KG_ORIGIN,
        "Referer": KG_ORIGIN + "/",
        "User-Agent": kg_headers(m)["User-Agent"],
    }
    st, raw = post(url, body, headers, 180)
    show(f"platform/stream model={model}", st, raw, 2000)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["config", "teacher", "deepseek", "platform"])
    ap.add_argument("--live", action="store_true", help="真打上游（默认干跑）")
    ap.add_argument("--model", default="KIMI")
    ap.add_argument("--course", default="高等数学I(理)")
    args = ap.parse_args()
    if not args.live:
        print("⚠️ 干跑模式（加 --live 才真发请求）")
    else:
        print("🚨 真实请求模式")
    if args.cmd == "platform":
        return cmd_platform(args.live, args.model, args.course)
    if args.cmd == "teacher":
        return cmd_teacher(args.live)
    return {"config": cmd_config, "deepseek": cmd_deepseek}[args.cmd](args.live)


if __name__ == "__main__":
    sys.exit(main())
