#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_courses_endpoint.py —— /polymas/courses 端点的离线判据。

⭐ 依据：2026-12-06 盘点发现 Python `do_GET` 有 `/polymas/courses`，TS 侧**没有**
   ⇒ 对外 404（「看起来有、实际没有」）。本判据锁住移植后的形状与失败语义。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做变异测试（纪律⑧）。
⚠️ 零网络、零副作用（纪律②）：网关是内存桩，不碰生产、不碰仓库。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_courses_probe.mjs")

SPOC_NOTE = "翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用"
AGENT = {"appCode": "APP1", "appName": "学伴", "appType": "x", "isV5": True, "friendNid": "N1"}

# ── 硬编码期望（纪律①）──
WANT_THREE = {"courses": [
    {"courseId": 101, "courseName": "测试课", "courseType": "hikeAiCourse",
     "termName": "2026秋", "classId": "C1", "kind": "hikeAiCourse", "agent": AGENT},
    {"courseId": "202", "courseName": "图谱课", "courseType": "mapCourse",
     "termName": "2026秋", "classId": "C2", "kind": "mapCourse",
     "error": "图谱课 MapCourse 客户端"},
    {"courseId": 303, "courseName": "翻转课", "courseType": "spocCourse",
     "termName": "2026秋", "classId": "C3", "kind": "spocCourse",
     "linkUrl": "https://x", "note": SPOC_NOTE},
]}
WANT_AGENT_THROWS = {"courses": [
    {"courseId": 101, "courseName": "测试课", "courseType": "hikeAiCourse",
     "termName": "2026秋", "classId": "C1", "kind": "hikeAiCourse", "error": "上游 500"},
]}
WANT_MAP_OK = {"courses": [
    {"courseId": "202", "courseName": "图谱课", "courseType": "mapCourse",
     "termName": "2026秋", "classId": "C2", "kind": "mapCourse",
     "map": {"mapUid": "M1", "scMapUid": "S1", "mapName": "图谱",
             "mapCredit": None, "mapClassHour": None, "mapAttr": None}},
]}
WANT_NOT_FOUND = {"error": "not found"}

FAILED = []


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:300])
    if not cond:
        FAILED.append(name)


def main() -> int:
    p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, timeout=120)
    if p.returncode != 0:
        print("探针崩了：", p.stderr.decode("utf-8", "replace")[-1500:])
        return 3
    try:
        rows = json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("探针输出不是 JSON：", p.stdout.decode("utf-8", "replace")[-800:])
        return 3
    by = {r["scenario"]: r for r in rows}

    print("[0] 场景齐全", flush=True)
    check("0.1 七个场景都跑到了",
          sorted(by) == sorted(["three_kinds", "agent_throws", "map_ok", "diag_no_auth",
                               "v1models_needs_auth", "courses_throws", "unknown_path"]),
          "实际 %r" % (sorted(by),))

    print("[1] 三种课型", flush=True)
    r = by.get("three_kinds") or {}
    check("1.1 状态码 200", r.get("status") == 200, "实际 %r" % (r.get("status"),))
    body = json.loads(r.get("body") or "{}")
    check("1.2 响应体逐字符合期望", body == WANT_THREE,
          "实际 %s" % json.dumps(body, ensure_ascii=False)[:300])

    print("[2] agentOfCourse 抛 ⇒ 响亮失败", flush=True)
    r = by.get("agent_throws") or {}
    body = json.loads(r.get("body") or "{}")
    check("2.1 状态码 200", r.get("status") == 200, "实际 %r" % (r.get("status"),))
    check("2.2 响应体逐字符合期望（含 error、无 agent 键）", body == WANT_AGENT_THROWS,
          "实际 %s" % json.dumps(body, ensure_ascii=False)[:300])

    print("[3] mapInfo 成功", flush=True)
    r = by.get("map_ok") or {}
    body = json.loads(r.get("body") or "{}")
    check("3.1 状态码 200", r.get("status") == 200, "实际 %r" % (r.get("status"),))
    check("3.2 响应体逐字符合期望（缺的键是 null、无 error）", body == WANT_MAP_OK,
          "实际 %s" % json.dumps(body, ensure_ascii=False)[:300])

    print("[4] 鉴权（诊断端点不校验 / /v1/models 校验）", flush=True)
    check("4.1 /polymas/courses 不带 key 也 200",
          (by.get("diag_no_auth") or {}).get("status") == 200,
          "实际 %r" % ((by.get("diag_no_auth") or {}).get("status"),))
    check("4.2 /v1/models 不带 key 是 401（回归）",
          (by.get("v1models_needs_auth") or {}).get("status") == 401,
          "实际 %r" % ((by.get("v1models_needs_auth") or {}).get("status"),))

    print("[5] courses() 抛 ⇒ 不许静默返回空清单", flush=True)
    r = by.get("courses_throws") or {}
    check("5.1 抛出而不是返回 200 空列表", r.get("threw") is True,
          "实际 threw=%r status=%r body=%r" % (r.get("threw"), r.get("status"), (r.get("body") or "")[:120]))

    print("[6] 回归：未知路径 404", flush=True)
    r = by.get("unknown_path") or {}
    check("6.1 状态码 404", r.get("status") == 404, "实际 %r" % (r.get("status"),))
    check("6.2 响应体", json.loads(r.get("body") or "{}") == WANT_NOT_FOUND,
          "实际 %r" % ((r.get("body") or "")[:120],))

    print("", flush=True)
    if FAILED:
        print("❌ %d 条不过：%s" % (len(FAILED), ", ".join(FAILED)))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
