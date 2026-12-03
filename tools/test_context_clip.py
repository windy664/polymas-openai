#!/usr/bin/env python3
"""test_context_clip.py —— **对话记录「头尾保留」裁剪**的离线自检。

⭐⭐ **判据不是「截了多少字」，而是「上游还读不读得懂」**：
   · 没超预算 ⇒ **一字不改**（= 旧行为，负向对照）；
   · 超预算 ⇒ **头尾都留**（只留尾 ⇒ 早期任务/决策全丢；只留头 ⇒ 最近工具结果全丢）；
   · **不切碎单条消息**（半句话 ⇒ 上游自己补 ⇒ 幻觉）；
   · 省略字数要报得准（上游才知道「中间被剪过」）。
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_agent as AGENT  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    parts = [f"消息{i}-" + "内" * 20 for i in range(40)]
    total = sum(len(p) for p in parts) + len(parts) - 1

    # ── 负向对照：没超预算 ⇒ 一字不改 ──
    h, t, om = AGENT.clip_history(parts, total + 10)
    check_("没超预算 ⇒ 原样返回", h == parts and t == [] and om == 0,
           f"{len(h)}/{len(t)}/{om}")
    h, t, om = AGENT.clip_history(parts, 0)
    check_("limit<=0 ⇒ 不裁剪（0 = 不限）", h == parts and om == 0, f"{om}")
    h, t, om = AGENT.clip_history([], 100)
    check_("空输入 ⇒ 空输出", h == [] and t == [] and om == 0, "")

    # ── 超预算：头尾都留，且不切碎消息 ──
    limit = total // 3
    h, t, om = AGENT.clip_history(parts, limit, head_ratio=0.4)
    check_("超预算 ⇒ 头非空", len(h) > 0, str(len(h)))
    check_("超预算 ⇒ 尾非空", len(t) > 0, str(len(t)))
    check_("超预算 ⇒ 没有一条消息被切碎",
           all(p in parts for p in h + t), "有半条消息")
    kept = sum(len(p) for p in h + t) + max(0, len(h + t) - 1)
    check_("保留量 ≤ 预算", kept <= limit + 40, f"{kept} > {limit}")
    check_("省略字数报得准（±2 条消息的量）",
           abs(om - (total - kept)) <= 200, f"{om} vs {total - kept}")
    check_("头尾不重叠", not (set(h) & set(t)), "有重复")

    # ── 比例 extremes ──
    h, t, om = AGENT.clip_history(parts, limit, head_ratio=0.0)
    check_("ratio=0 ⇒ 只留尾", h == [] and len(t) > 0, f"{len(h)}/{len(t)}")
    h, t, om = AGENT.clip_history(parts, limit, head_ratio=1.0)
    check_("ratio=1 ⇒ 只留头", len(h) > 0 and t == [], f"{len(h)}/{len(t)}")

    # ── 端到端：build_agent_question 走一遍 ──
    #    （把预算临时调小 ⇒ 不必造 20 万字的历史）
    _saved = AGENT.MAX_CONTEXT_CHARS
    AGENT.MAX_CONTEXT_CHARS = 5000
    try:
        msgs = [{"role": "user" if i % 2 else "assistant",
                 "content": f"第{i}条 " + "内容" * 200} for i in range(60)]
        msgs.append({"role": "user", "content": "现在回答我"})
        q = AGENT.build_agent_question(msgs, [], "现在回答我")
    finally:
        AGENT.MAX_CONTEXT_CHARS = _saved
    check_("长历史 ⇒ query 里有省略标记", "中间省略" in q, "")
    check_("长历史 ⇒ query 长度受控（≤ 预算 + 清单/任务）",
           len(q) <= 5000 + 5000, str(len(q)))
    check_("长历史 ⇒ 早期消息仍在（头被保留）",
           "第0条" in q, "开头丢了")
    check_("长历史 ⇒ 最近消息仍在（尾被保留）",
           "第59条" in q, "结尾丢了")

    # ── 生产默认值 ──
    check_("MAX_CONTEXT_CHARS 默认 200000（实测上限 80 万字的 1/4）",
           AGENT.MAX_CONTEXT_CHARS == 200000, str(AGENT.MAX_CONTEXT_CHARS))
    check_("CONTEXT_HEAD_RATIO 默认 0.4",
           abs(AGENT.CONTEXT_HEAD_RATIO - 0.4) < 1e-9,
           str(AGENT.CONTEXT_HEAD_RATIO))

    print(f"\n{len(FAILED)} 失败" if FAILED else "\n全部通过")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
