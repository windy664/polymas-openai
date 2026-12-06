#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ci_offline.py —— CI 的**离线判据**运行器（push 门槛）。

⭐ 为什么单独写一个（而不是直接跑 tools/test_*.py）：
   · 判据清单要**硬编码**在这里（纪律①：期望值不引用被测对象的常量表）；
   · 每条判据要有**独立超时** + **失败原因要能看见**（纪律③：静默失败不许静默）；
   · 缺文件 / 超时 / 非零退出 **都算红**，不能因为「没跑起来」而变绿；
   · GitHub 上要有一条**中文的最终评测结果**（成功失败都写）。

用法：
    python3 -u tools/ci_offline.py --list core     # push 门槛（快）
    python3 -u tools/ci_offline.py --list full     # 全集（每晚 / 手动）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: ⭐ **core**：协议 / 判据本身 / 本轮改动直接相关的（push 必跑）
CORE = [
    "tools/test_plain_final.py",
    "tools/test_tool_example.py",
    "tools/test_tool_proto_fence.py",
    "tools/test_plan_ask_hint.py",
    "tools/test_tool_scaffold.py",
    "tools/test_desc_budget.py",
    "tools/test_desc_trigger.py",
    "tools/test_hist_tool.py",
    "tools/test_fresh.py",
    "tools/test_courses_endpoint.py",
    "tools/test_agent_protocol.py",
    "tools/test_agent_lane.py",
    "tools/test_agent_http.py",
    "tools/test_soft_protocol.py",
    "tools/test_proto_failure.py",
    "tools/test_protocol_repair.py",
    # ── TS 重构的差分判据（阶段 1/2/3）──
    # ⚠️ 这些需要 Node（ci.yml 里 setup-node）；TS 侧缺席时它们退出码 3
    #    ⇒ ci_offline 按 returncode==0 判 ⇒ 缺席即 FAIL（**不许当绿**）
    "tools/diff_ts_py.py",
    "tools/test_ts_synth.py",
    "tools/diff_prompt_ts_py.py",
    "tools/test_prompt_synth.py",
    "tools/diff_upstream_ts_py.py",
    "tools/test_upstream_synth.py",
    # ── 阶段 4a：响应帧 / token / 日志层（对拍 + 独立硬编码期望）──
    "tools/diff_frames_ts_py.py",
    "tools/diff_tokens_ts_py.py",
    "tools/diff_log_ts_py.py",
    # ── 阶段 4b：思考链闸门（流式路径的地基）──
    "tools/diff_reasoning_ts_py.py",
    # ── 阶段 4b-2：响应外壳 / 鉴权 / GET 路由 / POST 早退 ──
    "tools/diff_http_ts_py.py",
    # ── 阶段 4b-3：非流式正文（控制流 + 游池选路 + 日志字段 + trace）──
    "tools/diff_chat_ts_py.py",
    # ── 阶段 4b-4：流式正文（SSE 字节 + flush 次数 + 时钟消耗顺序 + 499/502）──
    "tools/diff_stream_ts_py.py",
    # ── 阶段 5a：速度统计（分桶 / EMA / 合并 / 选路 / 落盘格式）──
    "tools/diff_speed_ts_py.py",
    # ── 阶段 5b：课程目录 / 模型清单（GB2312 拼音 / 剥学期 / 稳定键 / 别名 / 档位）──
    "tools/diff_catalog_ts_py.py",
    # ── 阶段 5c：显式选路（model 字段拆分 / 课程匹配 / target 构造 / 探测装配）──
    "tools/diff_select_ts_py.py",
    # ── 阶段 5d-1：Gateway 运行时层（熔断 / 超时分档 / cleanTime / 流事件 / trace）──
    "tools/diff_runtime_ts_py.py",
    # ⭐ 真上游 fast 层的判据自检（本地桩，**不打上游、不碰 8402、不读凭证**）
    "tools/test_smoke_tier.py",
    # ⭐ TS 最小可起网关的端到端判据（真 HTTP 入口 + 注入桩上游，端口 0）
    "tools/test_ts_gateway_e2e.py",
    # ℹ️ 变异测试（tools/mut_*.py）**不在本清单里**，它们在 ci.yml 的独立
    #    `mutation` job 里跑（每个套件 continue-on-error ⇒ 当前不阻塞合并）。
    #    理由：runner 是一次性的，「临时改坏 src/*.ts 再还原」不会留残留；
    #    而 2026-12-06 抽 prepareChat 时 mut_chat 有 7 条锚点静默失效、
    #    **对拍全绿也看不出来** ⇒ 「判据能红」必须有持续保护。
    "tools/test_param_enum.py",
    "tools/test_tool_block_placement.py",
    "tools/test_tool_fence.py",
    "tools/test_trunc_final.py",
    "tools/test_stream_events.py",
    "tools/test_stream_empty_guard.py",
    "tools/test_bracket_complete.py",
    "tools/test_question_selfcontained.py",
    "tools/test_reasoning_gate.py",
    "tools/test_context_clip.py",
    "tools/test_catalog_routing.py",
    "tools/test_log_format.py",
    "tools/test_state_isolation.py",
    "tools/test_live_guard.py",
]

#: ⭐ **full** = core + 其余离线判据（每晚 / 手动）
EXTRA = [
    "tools/test_auto_tier.py",
    "tools/test_auto_course.py",
    "tools/test_api_key_auth.py",
    "tools/test_speed_merge.py",
    "tools/test_desc_compression.py",
    "tools/test_map_kimi.py",
    "tools/test_map_path.py",
    "tools/test_upstream_breaker.py",
    "tools/test_heartbeat.py",
    "tools/test_client_facts.py",
    "tools/test_client_gone.py",
    "tools/test_sent_view.py",
    "tools/test_clean_time.py",
    "tools/test_trace_dump.py",
    "tools/test_watch_incoming.py",
    "tools/test_reqlog.py",
    "tools/test_compact_lite.py",
    "tools/test_bracket_e2e.py",
    "tools/test_speed_ranking.py",
]

#: ⚠️ **本地专属**（CI 里跑不了，缺本机产物）：
#:   test_system_prompt / test_quest_real_user 要拿 `~/polymas_*.bak-*` 对账
#:   「补丁前的现状」⇒ 那些备份只在开发机上 ⇒ 在 runner 上必然红。
#:   ⇒ CI **跳过**，但**打印出来 + 写进报告**（纪律③：不能静默地少跑一条）。
LOCAL_ONLY = [
    "tools/test_system_prompt.py",
    "tools/test_quest_real_user.py",
]


def run_one(rel: str, timeout: int) -> dict:
    path = os.path.join(REPO, rel)
    row = {"test": rel, "ok": False, "sec": 0.0, "why": ""}
    if not os.path.exists(path):
        row["why"] = "文件不存在（判据清单与仓库不同步）"
        return row
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    t0 = time.time()
    try:
        r = subprocess.run([sys.executable, "-u", rel], cwd=REPO, env=env,
                           capture_output=True, text=True, timeout=timeout)
        row["ok"] = (r.returncode == 0)
        row["why"] = ("" if row["ok"] else
                      ("exit=%d " % r.returncode) + (r.stdout[-800:] + r.stderr[-800:]))
    except subprocess.TimeoutExpired:
        row["why"] = "超时 %ds" % timeout
    row["sec"] = round(time.time() - t0, 1)
    return row


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", default="core", choices=["core", "full"])
    ap.add_argument("--timeout", type=int, default=180)
    args = ap.parse_args()

    tests = list(CORE) + (EXTRA if args.list == "full" else [])
    skipped = list(LOCAL_ONLY)
    tests = [t for t in tests if t not in LOCAL_ONLY]
    for t in skipped:
        print("SKIP       %s（本地专属：缺开发机产物）" % t, flush=True)

    rows = []
    for rel in tests:
        row = run_one(rel, args.timeout)
        rows.append(row)
        print(("%s %6.1fs %s" % ("OK  " if row["ok"] else "FAIL", row["sec"], rel)),
              flush=True)
        if row["why"]:
            print("     " + row["why"].replace(chr(10), " ")[-600:], flush=True)

    bad = [r for r in rows if not r["ok"]]
    if skipped:
        print("跳过 %d 条本地专属判据：%s" % (len(skipped), ", ".join(skipped)))
    print()
    print("=== 离线判据 %s：通过 %d / %d ===" % (args.list, len(rows) - len(bad), len(rows)))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        md = ["## 最终评测结果（中文）", "",
              "**结论：%s**" % ("✅ 通过" if not bad else "❌ 未通过"), "",
              "- 离线判据（%s）：**%d / %d** 通过"
              % (args.list, len(rows) - len(bad), len(rows))]
        if bad:
            md.append("- 未通过：%s" % "、".join(r["test"] for r in bad))
        if skipped:
            md.append("- 跳过（本地专属，缺开发机产物）：%s" % "、".join(skipped))
        md += ["", "| 判据 | 结果 | 秒 |", "|---|---|---|"]
        for r in rows:
            md.append("| `%s` | %s | %.1f |" % (r["test"],
                                              "✅" if r["ok"] else "❌", r["sec"]))
        for t in skipped:
            md.append("| `%s` | ⏭️ 本地专属（CI 跳过） | - |" % t)
        with open(summary, "a", encoding="utf-8") as f:
            f.write(chr(10).join(md) + chr(10))

    if bad:
        for r in bad:
            print("  FAIL " + r["test"])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
