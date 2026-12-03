#!/usr/bin/env python3
"""清理 polymas 账号里的**测试历史记录**（两套平台），并**核验**清理结果。

两套平台各一套存储（实测得出）：
  ① 图谱课（mapCourse）⇒ 上游平台知识图谱侧
     GET  POST {kg}/teach/repo/list-chat     （空 body ⇒ 返回**全量**）
     GET  POST {kg}/teach/repo/list-session  （同上）
     DEL  POST {kg}/teach/repo/del-chat      {id: <chatId>}
     DEL  POST {kg}/teach/repo/del-session   {id: <sessionId>}
     ⚠️ 请求体必须是 {"secretStr":…, "date":…}（JSON）⇒ 明文会 500
  ② AI 课代表（hikeAiCourse）⇒ polymas cloudapi 的 chatim IM 侧
     LIST POST {cloudapi}/chatim/v1/robot/chat/history
              {page, pageSize, fromUserNid: 我, toUserNid: <appCode>}
     DEL  POST {cloudapi}/teachingCenterAi/representative/delHistory {appCode}
              （删某个 AI 学伴的**全部**历史）

⭐ 结论都靠**实测**：接口是从前端 bundle（aiConversation / main-DjMpYG_k）
   里挖出调用形状后**逐个验证**的；chatim 那边**猜路径没用**（所有路径都回
   同一个 500），必须靠 bundle + 浏览器抓包。

用法：
    python3 tools/cleanup_history.py --list          # 只看现状（不动数据）
    python3 tools/cleanup_history.py --apply         # 真删 + 核验
    python3 tools/cleanup_history.py --apply --only-appcode YGDPffRC7I
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_openai as pm          # noqa: E402
import polymas_crypto                # noqa: E402

KG = "https://kg-knowledge-graph.upstream.example.com/knowledgegraph/gateway/t"


# ────────────────────────────── 底层请求 ──────────────────────────────
def _post_json(url: str, body: dict, headers: dict, timeout: float = 60.0,
               body_bytes: bytes | None = None):
    data = body_bytes if body_bytes is not None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


class Kg:
    """知识图谱侧（带 secretStr 加密）。

    ⭐ 三种请求形态实测结果（**只有一种能删掉**）：
      ① body = {secretStr,date}（JSON）            ⇒ 列表✅ / 删除❌（回 OK 但没删）
      ② body = form-urlencoded {secretStr,date}     ⇒ 500
      ③ **URL query 带 secretStr&date + JSON body** ⇒ 列表✅ / 删除✅
    ⇒ 删除的 body 字段必须是 **`sessionId`**（`chatId` 单独给**无效**）。
    """

    def __init__(self, mapc):
        self.mapc = mapc

    def post(self, path: str, payload: dict, *, query: bool = False) -> dict:
        blob = self.mapc.blob()
        secret = polymas_crypto.secret_str(payload, blob)
        headers = dict(self.mapc._headers())
        headers["Content-Type"] = "application/json"
        url = KG + path
        if query:
            url += "?" + urllib.parse.urlencode(
                {"secretStr": secret, "date": int(time.time() * 1000)})
            body = json.dumps(payload).encode()
        else:
            body = json.dumps({"secretStr": secret,
                               "date": int(time.time() * 1000)}).encode()
        st, raw = _post_json(url, {}, headers, body_bytes=body)
        try:
            return json.loads(raw)
        except Exception:
            return {"code": st, "message": raw[:200]}

    def list_all(self, kind: str = "chat") -> list[dict]:
        """空 body ⇒ 返回全量（实测：带 mapUid 过滤反而只回子集）。"""
        r = self.post(f"/teach/repo/list-{kind}",
                      {"dateFormate": int(time.time() * 1000)})
        return r.get("data") or []

    def delete(self, kind: str, session_id: str) -> dict:
        """删一条会话（kind: chat|session）。"""
        return self.post(f"/teach/repo/del-{kind}", {"sessionId": session_id},
                         query=True)


class Cloud:
    """polymas cloudapi 侧（ai-poly 鉴权）。"""

    def __init__(self, up):
        self.up = up

    def post(self, path: str, body: dict) -> dict:
        st, raw = _post_json(pm.CLOUD_API + path, body, self.up._headers())
        try:
            return json.loads(raw)
        except Exception:
            return {"code": st, "message": raw[:200]}

    def post_form(self, path: str, body: dict) -> dict:
        """⚠️ `teachingCenterAi/representative/delHistory` 只吃 **form-urlencoded**
        （JSON body ⇒ 「appCode 不能为空」；实测踩过）。"""
        data = urllib.parse.urlencode(body).encode()
        headers = dict(self.up._headers())
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        st, raw = _post_json(pm.CLOUD_API + path, {}, headers, body_bytes=data)
        try:
            return json.loads(raw)
        except Exception:
            return {"code": st, "message": raw[:200]}

    def history(self, app_code: str, page: int = 1, page_size: int = 20) -> dict:
        return self.post("/chatim/v1/robot/chat/history", {
            "page": page, "pageSize": page_size,
            "fromUserNid": self.up.cfg.user_nid, "toUserNid": app_code})


# ────────────────────────────── 主流程 ──────────────────────────────
def snapshot(cfg, kg: Kg, cloud: Cloud, gw) -> dict:
    snap: dict = {"kg_chat": [], "kg_session": [], "cloud": {}}
    snap["kg_chat"] = kg.list_all("chat")
    snap["kg_session"] = kg.list_all("session")
    agents = []
    for c in gw.courses():
        if c.get("courseType") != "hikeAiCourse":
            continue
        agent = gw.up.agent_of_course(str(c["courseId"]))
        if not agent:
            continue
        agents.append((str(c["courseName"]), str(agent.get("appCode")),
                       str(agent.get("appName") or "")))
    for name, app_code, app_name in agents:
        h = cloud.history(app_code, page=1, page_size=1)
        data = h.get("data") or {}
        snap["cloud"][app_code] = {
            "course": name, "app": app_name,
            "total": data.get("totalCount") if isinstance(data, dict) else h.get("data"),
            "code": h.get("code"),
        }
    return snap


def print_snapshot(snap: dict) -> None:
    print("\n=== 知识图谱侧（mapCourse）===")
    for kind in ("kg_chat", "kg_session"):
        rows = snap.get(kind) or []
        print(f"  {kind}: {len(rows)} 条")
        for r in rows[:20]:
            print(f"    id={r.get('id')} sessionId={r.get('sessionId')} "
                  f"mapUid={r.get('mapUid')} title={r.get('title')!r} "
                  f"createTime={r.get('createTime')}")
    print("\n=== AI 课代表侧（chatim IM）===")
    for code, v in (snap.get("cloud") or {}).items():
        print(f"  {v['course']}（学伴={v['app']} appCode={code}）：{v['total']} 条消息")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="只看现状")
    ap.add_argument("--apply", action="store_true", help="真删")
    ap.add_argument("--only-appcode", default="", help="只处理某个 AI 学伴")
    ap.add_argument("--out", default="/tmp/pm/artifact/cleanup.json")
    args = ap.parse_args()

    cfg = pm.Config()
    src = cfg.load_credentials()
    cfg.validate()
    print(f"凭证来源：{src}")
    up = pm.Upstream(cfg)
    gw = pm.Gateway(cfg)
    kg = Kg(pm.MapCourse(cfg))
    cloud = Cloud(up)

    before = snapshot(cfg, kg, cloud, gw)
    print_snapshot(before)

    if not args.apply:
        print("\n（只读模式：加 --apply 才真删）")
        return 0

    log: dict = {"before": before, "kg_deleted": [], "cloud_deleted": []}

    # ── ① 知识图谱侧：删 chat + session ──────────────────────────
    #    ⚠️ 顺序：先删 chat，再删 session（session 是 chat 的父）
    for kind, path in (("kg_chat", "chat"), ("kg_session", "session")):
        rows = before.get(kind) or []
        for r in rows:
            sid = r.get("sessionId")
            if sid is None:
                continue
            resp = kg.delete(path, str(sid))
            ok = str(resp.get("code")) == "200"
            log["kg_deleted"].append({"kind": kind, "sessionId": sid,
                                      "ok": ok, "resp": resp.get("message")})
            print(f"  [KG] {kind} sessionId={sid} → {'✅' if ok else '❌'} {resp.get('message')}")

    # ── ② AI 课代表侧：尝试删（实测结论见下）────────────────────
    for app_code, v in (before.get("cloud") or {}).items():
        if args.only_appcode and app_code != args.only_appcode:
            continue
        if not v.get("total"):
            continue
        resp = cloud.post_form("/teachingCenterAi/representative/delHistory",
                                {"appCode": app_code})
        ok = str(resp.get("code")) == "200"
        log["cloud_deleted"].append({"appCode": app_code, "course": v["course"],
                                     "total": v["total"], "api_ok": ok,
                                     "resp": resp.get("message") or resp.get("msg"),
                                     "effective": None})
        print(f"  [IM] {v['course']} appCode={app_code} "
              f"({v['total']} 条) → 接口回 {resp.get('message') or resp.get('msg')} "
              f"（⚠️ 实测**不生效**，见下）")

    time.sleep(2)
    after = snapshot(cfg, kg, cloud, gw)
    print_snapshot(after)
    log["after"] = after

    # ── 核验 ───────────────────────────────────────────────────
    checks = []
    for kind in ("kg_chat", "kg_session"):
        n_before = len(before.get(kind) or [])
        n_after = len(after.get(kind) or [])
        checks.append({"id": f"知识图谱 {kind} 归零",
                       "before": n_before, "after": n_after, "pass": n_after == 0,
                       "note": "图谱课会话已清空（实测：删完再列，条数归零）"})
    for app_code, v in (before.get("cloud") or {}).items():
        a = (after.get("cloud") or {}).get(app_code) or {}
        checks.append({
            "id": f"AI 学伴历史归零：{v['course']}",
            "before": v.get("total"), "after": a.get("total"),
            "pass": (a.get("total") in (0, "0", None)),
            "note": "⚠️ **平台没给删除接口**："
                    "① `teachingCenterAi/representative/delHistory`（form 编码）返回『操作成功』"
                    "但条数与对话页都不变（删的是另一份存储）；"
                    "② chatim 的候选删除端点与『故意编的假路径』返回完全一样（catch-all 500）"
                    "⇒ 没有可达的删除 API；③ 对话页 UI 里也**没有删除入口**。"
                    "⇒ 这部分**清不掉**（需平台侧处理）。"})
    print("\n=== 核验 ===")
    for c in checks:
        print(f"  {'✅' if c['pass'] else '❌'} {c['id']}：{c['before']} → {c['after']}")
        if not c["pass"] and c.get("note"):
            print(f"      {c['note']}")
    log["checks"] = checks
    log["passed"] = sum(1 for c in checks if c["pass"])
    log["total"] = len(checks)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)
    print(f"\n{log['passed']}/{log['total']} 通过 ⇒ {args.out}")
    return 0 if log["passed"] == log["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
