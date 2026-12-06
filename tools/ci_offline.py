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

#: ⭐⭐ **每条判据的中文名**（2026-12-06 用户要求：看结果时必须知道「这条跑的是什么」，
#:    不能只给一个文件名）。新增判据时**必须**在这里配名；没配 ⇒ 跑的时候响亮报出来
#:    （纪律③：不许静默）。
ZH = {
    # ── 提示词 / 工具协议层 ──
    "tools/test_plain_final.py": "最后一轮不给工具协议（纯文本收尾）",
    "tools/test_tool_example.py": "工具示例用假调用（不诱导模型照抄）",
    "tools/test_tool_proto_fence.py": "工具协议用代码块围栏包起来",
    "tools/test_plan_ask_hint.py": "「先规划再问」提示 + 工具参数长度上限",
    "tools/test_tool_scaffold.py": "工具脚手架开关（没有工具时怎么措辞）",
    "tools/test_desc_budget.py": "工具描述压缩预算",
    "tools/test_desc_trigger.py": "压缩后保底补回「什么时候该用」触发句",
    "tools/test_hist_tool.py": "历史里的工具结果逐条截断",
    "tools/test_param_enum.py": "工具参数的 enum 取值不许被压缩掉",
    "tools/test_tool_block_placement.py": "工具块位置 + 「你没有工具」措辞",
    "tools/test_tool_fence.py": "双轨协议（代码块围栏）",
    "tools/test_desc_compression.py": "约束感知压缩 + 协议前置",
    # ── 协议解析 / 修复 ──
    "tools/test_agent_protocol.py": "agent 协议层单测",
    "tools/test_agent_lane.py": "agent 泳道接管",
    "tools/test_agent_http.py": "agent 路径的 HTTP 层",
    "tools/test_soft_protocol.py": "软化协议措辞 + 宽松 JSON 兜底",
    "tools/test_proto_failure.py": "协议失败（工具调用没派发）不许静默",
    "tools/test_protocol_repair.py": "协议修复：漏转义 + 标签式调用",
    "tools/test_trunc_final.py": "截断的 final 修复 + 剥平台装饰",
    "tools/test_bracket_complete.py": "只补右括号（候选补齐）",
    "tools/test_bracket_e2e.py": "只补右括号开关（端到端）",
    # ── 上下文 / 思考链 / 流式 ──
    "tools/test_context_clip.py": "对话记录头尾保留裁剪",
    "tools/test_question_selfcontained.py": "发给上游的提问必须自包含（并发串台防线）",
    "tools/test_reasoning_gate.py": "思考链闸门（正负向对照）",
    "tools/test_stream_events.py": "上游非答复事件不许静默丢",
    "tools/test_stream_empty_guard.py": "流式空答复保护",
    "tools/test_heartbeat.py": "静默期心跳",
    "tools/test_client_gone.py": "客户端中途断开 ⇒ 不许记成功",
    "tools/test_compact_lite.py": "opencode 自动压缩请求走轻量路径",
    # ── 诊断端点 / 新鲜度 / 统计 ──
    "tools/test_fresh.py": "/health 的 code_fresh（源码比进程新 = 跑的是旧代码）",
    "tools/test_courses_endpoint.py": "/polymas/courses 诊断端点",
    "tools/test_state_isolation.py": "守卫：装置不许污染生产状态文件",
    "tools/test_live_guard.py": "守卫：真打上游必须显式放行",
    "tools/test_speed_merge.py": "状态文件并发写合并",
    "tools/test_speed_ranking.py": "auto 自适应选路",
    # ── 目录 / 选路 / 鉴权 / 熔断 ──
    "tools/test_catalog_routing.py": "自动探测课程/模型 + auto 路由",
    "tools/test_auto_tier.py": "两条泳道的档位分流",
    "tools/test_auto_course.py": "auto 的课程选择 / 超时分档 / 熔断判别",
    "tools/test_api_key_auth.py": "API key 鉴权",
    "tools/test_upstream_breaker.py": "上游熔断（正负向对照）",
    "tools/test_map_kimi.py": "图谱课「AI 学伴路」（kg-*）",
    "tools/test_map_path.py": "图谱课（mapCourse）路径回归",
    # ── 日志 / 留痕 / 查看器 ──
    "tools/test_log_format.py": "日志渲染格式",
    "tools/test_reqlog.py": "入站请求留痕 + agent 首选模型",
    "tools/test_trace_dump.py": "调试留证 + 实时查看器",
    "tools/test_sent_view.py": "入站正文视图真的打出 opencode 发了什么",
    "tools/test_watch_incoming.py": "「只看出站」视图真的只打出站",
    "tools/test_clean_time.py": "上游会话游标（cleanTime）",
    "tools/test_client_facts.py": "客户端事实抽取（cwd 等）",
    "tools/test_system_prompt.py": "系统提示词开关（需开发机备份对账）",
    "tools/test_quest_real_user.py": "提问带真实用户开关（需开发机备份对账）",
    # ── TS ↔ Python 逐字对拍（证明「TS 没丢协议知识」）──
    "tools/diff_ts_py.py": "对拍：协议解析层（TS vs Python）",
    "tools/test_ts_synth.py": "合成语料补 11 个修复器的盲区",
    "tools/diff_prompt_ts_py.py": "对拍：提示词装配（逐字）",
    "tools/test_prompt_synth.py": "提示词合成判据（真实语料覆盖不到的路径）",
    "tools/diff_upstream_ts_py.py": "对拍：上游请求构造",
    "tools/test_upstream_synth.py": "上游客户端合成判据",
    "tools/diff_frames_ts_py.py": "对拍：OpenAI 响应帧（逐字节）",
    "tools/diff_tokens_ts_py.py": "对拍：token 估算",
    "tools/diff_log_ts_py.py": "对拍：日志层",
    "tools/diff_reasoning_ts_py.py": "对拍：思考链闸门",
    "tools/diff_http_ts_py.py": "对拍：响应外壳（GET 路由 / 鉴权 / POST 早退）",
    "tools/diff_chat_ts_py.py": "对拍：非流式正文",
    "tools/diff_stream_ts_py.py": "对拍：流式正文（SSE 字节 / 499 / 502）",
    "tools/diff_speed_ts_py.py": "对拍：速度统计（分桶 / EMA / 落盘）",
    "tools/diff_catalog_ts_py.py": "对拍：课程目录 / 模型清单",
    "tools/diff_select_ts_py.py": "对拍：显式选路（model 字段拆分）",
    "tools/diff_runtime_ts_py.py": "对拍：Gateway 运行时（熔断 / 超时 / trace）",
    # ── 端到端 / 冒烟自检 ──
    "tools/test_smoke_tier.py": "自检：真上游冒烟的 fast 层能红、不假绿",
    "tools/test_ts_gateway_e2e.py": "端到端：真起 TS 网关（桩上游、端口 0）",
}


def zh_of(rel: str) -> str:
    return ZH.get(rel, "⚠️ 未配中文名（必须在 tools/ci_offline.py 的 ZH 里补上）")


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
        print("SKIP       %s —— %s（本地专属：缺开发机产物）" % (zh_of(t), t), flush=True)

    rows = []
    unnamed = [t for t in tests + skipped if t not in ZH]
    for rel in tests:
        row = run_one(rel, args.timeout)
        rows.append(row)
        print(("%s %6.1fs  %s  [%s]" % ("OK  " if row["ok"] else "FAIL", row["sec"],
                                       zh_of(rel), rel)), flush=True)
        if row["why"]:
            print("     " + row["why"].replace(chr(10), " ")[-600:], flush=True)

    bad = [r for r in rows if not r["ok"]]
    if skipped:
        print("跳过 %d 条本地专属判据：%s" % (len(skipped), ", ".join(skipped)))
    if unnamed:
        # ⛔ 纪律③：没配中文名不许静默 —— 判据清单与 ZH 表不同步就明说
        print("⚠️ 有 %d 条判据没配中文名：%s" % (len(unnamed), ", ".join(unnamed)))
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
        md += ["", "| 这条判据跑的是什么 | 文件 | 结果 | 秒 |", "|---|---|---|---|"]
        for r in rows:
            md.append("| %s | `%s` | %s | %.1f |" % (zh_of(r["test"]), r["test"],
                                                     "✅" if r["ok"] else "❌", r["sec"]))
        for t in skipped:
            md.append("| %s | `%s` | ⏭️ 本地专属（CI 跳过） | - |" % (zh_of(t), t))
        if unnamed:
            md.append("")
            md.append("⚠️ **没配中文名的判据**（必须在 `tools/ci_offline.py` 的 `ZH` 里补）：%s"
                      % "、".join(unnamed))
        with open(summary, "a", encoding="utf-8") as f:
            f.write(chr(10).join(md) + chr(10))

    if bad:
        for r in bad:
            print("  FAIL " + r["test"])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
