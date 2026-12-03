#!/usr/bin/env python3
"""直连「AI 学伴路」（路 C），抓**完整原始响应**（HTTP 响应头 + SSE 原文）。

为什么需要它：
  1. 网关只透传答案文本，会剥掉上游的元信息 ⇒ 想查「Kimi 到底是第几代」，
     必须拿到上游的**原始**报文（前端常量 AI_MODEL_OPTIONS 里只有标签
     "KIMI"/"Kimi"，**没有任何版本字段**，也没有模型列表接口）。
  2. 复现网关的上游契约（body 字段 / 鉴权头），供网关侧对照。

⚠️ 真打上游：上游平台侧会留一条会话记录（平台不提供删除 ⇒ 不可逆）。

用法:
  python3 tools/kg_raw_capture.py --model KIMI --course "高等数学I(理)" \
      --question "..." --out /tmp/kg_raw_capture.txt
"""
import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.parse

API_HOST = "ai-course-assistant-api.upstream.example.com"
ORIGIN = "https://upstream-web.upstream.example.com"
COOKIE_FILE = os.path.expanduser("~/.local/share/polymas-openai/cookies.json")

# mapCourse 的 mapUid / scMapUid（来自前端 get-course-mapUid 实测）
COURSES = {
    "高等数学I(理)": ("2094326312302137344", "2102376296069148672"),
    "程序设计基础": ("2039169827987841024", "2116067647779602432"),
}

# 上游可能回传模型标识的关键词（用于判定「第几代」）
MODEL_HINTS = re.compile(
    r"model|version|engine|moonshot|kimi|k2|k1\.5|thinking|"
    r"模型|版本|通义|文心|豆包|deepseek|glm|qwen",
    re.I,
)


def load_cookie_header() -> str:
    with open(COOKIE_FILE, encoding="utf-8") as f:
        d = json.load(f)
    return "; ".join(f"{k}={v}" for k, v in d.items())


def numeric_uid(cookie_header: str) -> str:
    """CASLOGC 里的**数字** userId（⚠️ uuid 会被判 Type mismatch）。"""
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith("CASLOGC="):
            raw = urllib.parse.unquote(part.split("=", 1)[1])
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("userId"):
                return str(obj["userId"])
    raise SystemExit("取不到数字 userId")


def headers_for(cookie_header: str) -> dict:
    """照抄前端 createStreamRequest：**只带 Cookie + Content-Type**。
    多带 Authorization / XQJZXHIZ 会被判 400。"""
    return {
        "Cookie": cookie_header,
        "Content-Type": "application/json",
        "accept": "text/event-stream",
        "Origin": ORIGIN,
        "Referer": ORIGIN + "/",
        "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    }


def get_json(path: str, cookie_header: str, timeout: int = 30):
    conn = http.client.HTTPSConnection(API_HOST, timeout=timeout)
    conn.request("GET", path, headers=headers_for(cookie_header))
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    text = raw.decode("utf-8", "replace").strip()
    # ⚠️ 上游是 **SSE 包装**（data:{...}），不是纯 JSON
    if text.startswith("data:"):
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                try:
                    return resp.status, json.loads(line[5:].strip())
                except Exception:
                    continue
        return resp.status, {}
    try:
        return resp.status, json.loads(text)
    except Exception:
        return resp.status, {"_raw": text[:400]}


def build_body(map_uid: str, sc_map_uid: str, question: str, model_value: str,
               course_name: str, conversation_id: str, uid: str) -> dict:
    rel = [{"course_id": str(sc_map_uid), "map_uid": str(map_uid),
            "sc_map_uid": str(sc_map_uid)}]
    data_info = json.dumps({
        "history_recores": "", "relation_id_list": rel,
        "top_k": 5, "threshold": 0.95}, ensure_ascii=False)
    return {
        "query": question,
        "course_name": course_name or "",
        "node_name": "", "kg_node_name": "",
        "avatarRequest": {"courseId": str(sc_map_uid), "recruitId": "",
                          "chapterId": None, "videoId": None},
        "recruitId": "", "video_url": "",
        "node_ids": "[]", "video_segment": "[]", "video_summary": "",
        "data_info": data_info,
        "model": model_value,
        "intention": "",
        "user_id": uid,
        "courseId": str(sc_map_uid), "course_id": str(sc_map_uid),
        "conversationId": conversation_id or "",
        "isBaseCourse": False,
        "imgUrls": [], "files": [],
        "language": "chinese",
        "bizType": "HOME_PAGE", "scene": "HOME_PAGE",
        "is_share_course": False, "messageId": "",
        "relation_id_list": json.dumps(rel, ensure_ascii=False),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="KIMI",
                    help="上游 model 取值（KIMI / 豆包 / 通义千问 / 文心一言 / DeepSeek）")
    ap.add_argument("--course", default="高等数学I(理)")
    ap.add_argument("--question", default="你好")
    ap.add_argument("--out", default="/tmp/kg_raw_capture.txt")
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--conv", default="auto", choices=["auto", "empty"],
                    help="auto=新建会话 id（隔离）；empty=传空（走平台默认会话）")
    args = ap.parse_args()

    if args.course not in COURSES:
        print(f"未知课程 {args.course}；可选：{'、'.join(COURSES)}")
        return 2
    map_uid, sc_map_uid = COURSES[args.course]

    cookie_header = load_cookie_header()
    uid = numeric_uid(cookie_header)

    if args.conv == "empty":
        conv = ""
        print("[1/3] conversationId: (传空 ⇒ 平台默认会话)")
    else:
        status, obj = get_json(
            f"/api/v4/ai-assistant/conversationId?userId={uid}", cookie_header)
        conv = str((obj or {}).get("data") or "")
        print(f"[1/3] conversationId: HTTP {status} -> {conv[:24] or '(空)'}")

    body = build_body(map_uid, sc_map_uid, args.question, args.model,
                      args.course, conv, uid)

    t0 = time.time()
    conn = http.client.HTTPSConnection(API_HOST, timeout=args.timeout)
    conn.request("POST", f"/api/v4/ai-assistant/chatHome?userId={uid}",
                 body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                 headers=headers_for(cookie_header))
    resp = conn.getresponse()
    hdrs = resp.getheaders()
    raw = resp.read()
    conn.close()
    elapsed = time.time() - t0

    text = raw.decode("utf-8", "replace")
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(f"### HTTP {resp.status} {resp.reason}  ({elapsed:.1f}s)\n")
        for k, v in hdrs:
            f.write(f"### {k}: {v}\n")
        f.write("### ---- SSE 原文 ----\n")
        f.write(text)

    print(f"[2/3] HTTP {resp.status} {resp.reason}  {elapsed:.1f}s  "
          f"原始 {len(raw)} 字节 -> {args.out}")

    # 解析 SSE
    ev, answer, events = "", [], []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("event:"):
            ev = line[6:].strip()
            events.append(ev)
        elif line.startswith("data:") and ev == "TEXT":
            try:
                piece = json.loads(line[5:].strip()).get("text")
            except Exception:
                piece = None
            if piece:
                answer.append(piece)
    ans = "".join(answer)
    print(f"[3/3] SSE 事件序列: {events}")
    print("-" * 70)
    print(ans.strip() or "(空答案)")
    print("-" * 70)

    # 找模型标识
    print("=== 原文里与「模型/版本」有关的行（判据：上游有没有回传型号）===")
    seen = 0
    for line in text.splitlines():
        if MODEL_HINTS.search(line):
            print("  " + line[:400])
            seen += 1
            if seen >= 25:
                break
    if not seen:
        print("  （无 ⇒ 上游**没有**在响应里回传模型名/版本号）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
