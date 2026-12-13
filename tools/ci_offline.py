#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ci_offline.py —— CI 的**离线判据**运行器（push 门槛）。

⭐ 为什么单独写一个（而不是直接跑 tools/test_*.py）：
   · 判据清单要**硬编码**在这里（纪律①：期望值不引用被测对象的常量表）；
   · 每条判据要有**独立超时** + **失败原因要能看见**（纪律③：静默失败不许静默）；
   · 缺文件 / 超时 / 非零退出 **都算红**，不能因为「没跑起来」而变绿；
   · GitHub 上要有一条**中文的最终评测结果**（成功失败都写）。

⚠️ 2026-12-06 大瘦身：Python 网关（polymas_*.py）已删 ⇒ 42 条纯 Python 判据 +
   17 条 TS↔Python 对拍判据 + 13 个靠对拍的变异套件**一并退役**，清单从 70 条降到 11 条。
   ⇒ 现在每一条判据测的都是**生产在跑的那份代码**（src/*.ts）。
   ⚠️ 代价要知道：变异检出能力从 528 个变异掉到 **60 个**（7 个套件：bareargs 5 /
   family_prompt 8 / hist_oldproto 8 / kimi_hist 8 / native_proto 15 / smoke_tier 8 / ts_gateway 8）。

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

#: ⭐ **core**：push 必跑（全部是 TS 侧判据：提示词层 / 诊断端点 / 端到端 / 守卫）
CORE = [
    "tools/test_tag_proto.py",
    # ⭐ 生产真实片段（已脱敏）：含工具痕迹的答复**绝不许静默当正文**（2026-12-07 生产实证）
    "tools/test_prod_cases.py",
    # ⭐ 空闲 15 分钟清历史（按会话指纹计时；两层都清：不渲染历史 + 打 cleanTime）
    "tools/test_idle_reset.py",
    # ⭐ 裸参数块（外壳丢失）⇒ schema 签名反推工具名重建调用；重建不出来也**不许 502**
    #   （2026-12-07 15:13 生产事故：deepseek 因此完全不可用）
    "tools/test_bareargs.py",
    "tools/test_out_complete.py",
    "tools/test_response_dump.py",
    # ⭐ 各家原生工具信封的解析兜底（DSML / Kimi K3 XTML / GLM-5.x / Qwen3.8）
    "tools/test_native_proto.py",
    "tools/test_trace_proto.py",
    "tools/test_switches_matrix.py",
    "tools/test_env_guard.py",
    # ⭐ 协议「看模型下菜」：家族映射只认有官方依据的型号 + 按家族教原生信封
    "tools/test_family_prompt.py",
    # ⭐ 模型把四家协议混着写（<tool> + <argument key> + </parameter>/</invoke>/</function>）
    "tools/test_hybrid_tag.py",
    # ⭐ kimi 时把**历史**转成 Kimi K3 原生 XTML（官方 encoding_k3.py 文法；开关缺省关）
    "tools/test_kimi_native_hist.py",
    # ⭐ 答复不可用（拒派 / 缺必填参数）⇒ 上游重发一次（开关缺省关；纠正提示只发给上游）
    "tools/test_broken_retry.py",
    # ⭐ 上游思考缺省不截断（协议早已不逼 JSON；回滚开关 POLYMAS_MAX_REASONING_CHARS）
    "tools/test_reasoning_cap.py",
    # ⭐ 协议自我修复：官方 token 全角还原（总是做）+ 有证据的补收尾（开关缺省关）
    "tools/test_proto_repair.py",
    # ⭐ 有工具调用时块外正文不许丢（2026-12-07「出了结论却还在跑」的根因：content=null 把结论吞了）
    "tools/test_calls_keep_text.py",
    # ⭐ 网关账目不许进客户端对话流（2026-12-06 用户要求：会污染 agent 上下文）
    "tools/test_no_gateway_prose.py",
    "tools/test_desc_trigger.py",
    "tools/test_hist_tool.py",
    # ⭐ 入站清洗：旧协议外壳吞掉、绝不误伤普通 JSON（2026-12-06 用户要求）
    "tools/test_hist_oldproto.py",
    "tools/test_fresh.py",
    "tools/test_courses_endpoint.py",
    # ⭐ 真上游 fast 层的判据自检（本地桩，**不打上游、不碰 8402、不读凭证**）
    "tools/test_smoke_tier.py",
    # ⭐ full 层专用路径（trace 里的 <tool> 标签识别）自检 —— 2026-12-06 崩过一次
    "tools/test_smoke_trace.py",
    # ⭐ 网关启动重试自检（2026-12-06 用户拍板加；判据语义改动，必须钉住）
    "tools/test_smoke_gw_retry.py",
    # ⭐ TS 最小可起网关的端到端判据（真 HTTP 入口 + 注入桩上游，端口 0）
    "tools/test_ts_gateway_e2e.py",
    # ⭐ 静态闸门：源码里不许有未声明的标识符（TS2304）—— 2026-12-07 生产事故的根因类别
    "tools/check_undeclared.py",
    # ⭐ 静态闸门：「看模型下菜」必须查表，不许在调用方写 family 字面量（2026-12-07）
    "tools/check_family_dispatch.py",
    # ⭐ 守卫：真打上游必须显式放行
    "tools/test_live_guard.py",
    # ⭐ DSML 信封概率变体（2026-12-08 实证：217 条里只有 25 条写 </invoke>）
    #   —— 缺 </invoke>/缺 </calls>/漏竖线/丢 invoke 行，三条件式收口，多候选必须拒派
    "tools/test_outer_close.py",
    # ⭐⭐ 上游退化输出：无限的 DSML 闭合标签（2026-12-13 生产事故）
    #   —— 成片无名闭合标签必须塌陷（出口 + 入站历史两层）+ 熔断，合法块一个字不许动
    "tools/test_stray_closers.py",
    # ⭐ 并发分析器的已知答案自检（Fisher 下界曾算错，差点用假结论解释实测数据）
    "tools/test_analyze_concurrency.py",
    # ⭐ env 读取点清单不漂移（波次 1 的地基：69 个 POLYMAS_* 收表前先钉住面）
    "tools/test_env_inventory.py",
    # ℹ️ 变异测试（tools/mut_*.py）**不在本清单里**，它们在 tests.yml 的独立
    #    `mutation` job 里跑（每个套件 step 仍 continue-on-error，只为跑完 7 个套件都能
    #    出汇总；**由末尾 Summarize 一步统一裁定**：任一套件的日志里没有
    #    「结果: PASS」⇒ 该步 exit 1 ⇒ workflow 红。⇒ 绿勾 == 通过。）
    #    ⚠️ 2026-12-12 实测：7 个套件 / 60 个变异（数字来自 tools/fixtures/*_spec.json）。
]

#: ⭐ **full** = core + 其余离线判据（每晚 / 手动）
EXTRA = [
    "tools/test_sent_view.py",
    "tools/test_watch_incoming.py",
]

#: ⚠️ **本地专属**（CI 里跑不了，缺本机产物）：
#:   2026-12-06 起**没有**了 —— 原来那两条（test_system_prompt / test_quest_real_user）
#:   是拿 `~/polymas_*.py.bak-*` 对账「补丁前的现状」的，Python 网关删了就没得对了。
LOCAL_ONLY: list[str] = []

#: ⭐⭐ **每条判据的中文名**（2026-12-06 用户要求：看结果时必须知道「这条跑的是什么」，
#:    不能只给一个文件名）。新增判据时**必须**在这里配名；没配 ⇒ 跑的时候响亮报出来
#:    （纪律③：不许静默）。
ZH = {
    # ── 提示词 / 工具协议层 ──
    "tools/test_tag_proto.py": "工具协议 v2：<tool> 标签 + 自由文本参数（单参/多参/类型转换/未闭合拦截/不吃正文）",
    "tools/test_prod_cases.py": "生产真实片段（23 条，原文）：含工具痕迹的答复绝不许静默当正文（派得出调用 或 proto_broken=1）；正文里只是「提到」标签的必须原样返回；deepseek 半 DSML 必须被兜底抓住",
    "tools/test_idle_reset.py": "空闲清历史：开关解析、会话指纹（课程+模型+首条 user）、首次不清/到阈值才清、清历史那轮真的不渲染对话记录",
    "tools/test_no_gateway_prose.py": "网关账目不进对话流：协议失败/空答复/上游异常都不许往正文写说明，失败走错误帧",
    "tools/test_native_proto.py": "各家原生工具信封：DeepSeek DSML / Kimi K3 XTML / GLM-5.x arg_key / Qwen3.8 function（认得出就派发，认不出绝不误伤正文）",
    "tools/test_bareargs.py": "裸参数块（外壳丢了）⇒ 用 schema 签名反推工具名重建调用；重建不出来也不许 502（降级留痕 + 剥残片）",
    "tools/test_out_complete.py": "上游只发 out_complete（不发增量 ANSWER）时，流式侧不许丢内容（kimi 实证：明明有工具调用却报空答复 502）",
    "tools/test_response_dump.py": "响应体按需转储：缺省关一行不写 / 开的字段可对账 / 非法 UTF-8 留硬信号 / 转储失败必须喊话",
    "tools/test_family_prompt.py": "协议看模型下菜：家族映射只认有官方依据的型号（qwen3.7/豆包/GLM-4.5/K2 必须退回 <tool>）+ 按家族教原生信封",
    "tools/test_hybrid_tag.py": "模型混写协议也能救回：<tool> + <argument key> + </parameter>/</invoke>/</function>/</tool_call> 必须派发且参数完整；真截断/参数没收尾/跨块吞必须拒派",
    "tools/test_kimi_native_hist.py": "kimi 历史转原生 XTML：逐字对官方 encoding_k3.py 文法（开/闭标签、属性转义、think/response/tools、参数类型与原始字面量、json 兜底、工具结果重排与名字对齐）+ 解析器 round-trip + 开关关时 legacy 逐字不变 + 坏块不吞并",
    "tools/test_broken_retry.py": "答复不可用 ⇒ 把**同一个请求**原样重发一次（先修、修不好才重发；不许追加任何纠正文字）：派发前判必填参数缺键/空值、触发条件、开关缺省 off、耗时上限缺省 300000",
    "tools/test_reasoning_cap.py": "上游思考缺省不截断：6 万字原样送达（流式闸门 + 非流式清洗）、草稿块仍被挖掉、显式 cap 与 POLYMAS_MAX_REASONING_CHARS 回滚开关仍生效",
    "tools/test_proto_repair.py": "协议自我修复：官方 token 全角还原（总是做）+ 只补有证据的收尾（只缺块收尾 / 末尾参数值是完整 JSON / 开标签缺 >）+ 内容可能截断的不修 + 两条真实生产答复",
    "tools/test_calls_keep_text.py": "有工具调用时块外正文不许丢：正文+tool_calls 并存（tag/原生信封路径都进 diag.answer_text）+ 纯正文/坏块不受影响",
    "tools/test_desc_trigger.py": "压缩后保底补回「什么时候该用」触发句",
    "tools/test_hist_tool.py": "历史里的工具结果逐条截断",
    "tools/test_hist_oldproto.py": "入站旧协议外壳被吞掉，且绝不误伤普通 JSON（裸 JSON / ```json 围栏原样）",
    # ── 诊断端点 / 新鲜度 ──
    "tools/test_fresh.py": "/health 的 code_fresh（源码比进程新 = 跑的是旧代码）",
    "tools/test_courses_endpoint.py": "/polymas/courses 诊断端点",
    # ── 守卫 ──
    "tools/test_live_guard.py": "守卫：真打上游必须显式放行",
    # ── 日志查看器 ──
    "tools/test_sent_view.py": "入站正文视图真的打出 opencode 发了什么",
    "tools/test_watch_incoming.py": "「只看出站」视图真的只打出站",
    # ── 端到端 / 冒烟自检 ──
    "tools/test_smoke_tier.py": "自检：真上游冒烟的 fast 层能红、不假绿",
    "tools/test_smoke_trace.py": "自检：冒烟能从 trace 认出 <tool> 标签调用（full 层专用路径，防崩）",
    "tools/test_smoke_gw_retry.py": "自检：网关启动重试只对瞬时网络错重试、每次都留痕",
    "tools/test_ts_gateway_e2e.py": "端到端：真起 TS 网关（桩上游、端口 0）",
    "tools/check_undeclared.py": "静态闸门：源码里不许有未声明的标识符（TS2304，deno check）——node 直跑 .ts 不做类型检查，这类错只会在运行时炸",
    "tools/test_switches_matrix.py": "开关覆盖与生效审计：switches.ts 里每个开关必须被判据提到 + 提示词层开关 on/off 输出必须不同",
    "tools/test_env_guard.py": "启动期 env 校验：值含行内注释/非数字 ⇒ 启动即失败（不许拖到请求期 500），好值不误杀",
    "tools/test_trace_proto.py": "真实语料回归（298 条生产答复）：有调用意图不许静默 / 正文不许残留残片 / 派发时不许丢正文 / 派发率下限",
    "tools/check_family_dispatch.py": "静态闸门：「看模型下菜」必须查表 —— src/prompt 与 src/server 里除 family.ts 外不许出现 family 字面量比较（旧实现写死 kimi ⇒ 只做了一半）",
    # ── 解析兼容面 ──
    "tools/test_stray_closers.py": "上游退化输出（无限的 DSML 闭合标签）⇒ 成片无名闭合标签塌陷 + 熔断：出口侧不进正文、入站历史不回流、合法调用块一个字不许动",
    "tools/test_outer_close.py": "DSML 信封概率变体：缺 </invoke> 靠 </calls> 收口 / 缺 </calls> 靠参数收尾 / 漏一侧竖线 / 丢 <invoke> 行按参数键反推（多候选必须拒派）；两侧都无竖线的 <DSML calls> 不算标签",
    # ── 分析工具自检 ──
    "tools/test_analyze_concurrency.py": "并发分析器已知答案自检：Fisher 精确检验下界 / Wilson 置信区间（分析器自己会错 ⇒ 必须有对照答案）",
    # ── 配置面 ──
    "tools/test_env_inventory.py": "env 读取点清单：与源码不漂移 + 变量数 69 + 没有白名单外的死变量 + 每处引用都有明确读法",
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
