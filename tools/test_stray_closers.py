#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_stray_closers.py —— 上游「无限 `</｜DSML｜>`」的塌陷与熔断判据（2026-12-13）。

⭐ 事故（用户报）：上游吐无限的 `</｜DSML｜>` —— 成片无名闭合标签。
   修之前实测（18000 个标签 = 2000 个连写）：
     · 解析层 parseAgentReplySafe 判 kind=text、val 长度 **18000** ⇒ 整坨当**正文**下发；
     · 入站清洗 stripNativeEnvelopes 返回 n=0、原样放行 ⇒ 客户端存历史 ⇒ 下一轮喂回上游
       ⇒ **自我强化**（越滚越大）。
   根因：旧逻辑只认「块 / 信封 span」，而通篇只有闭合标签时一个 span 都不产生。

⭐ 判据纪律①：期望值**全部硬编码**在本文件（不引用 degeneration.ts 的任何常量）。
⭐ 判据纪律⑧：改坏被测对象 ⇒ 本文件必须变红（tools/mut_stray_closers.py 有对照说明）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_stray_closers_probe.mjs")

# ── ⭐ 硬编码期望（纪律①）：label → (count, out_len, n, unchanged) ──
#   count = 数到多少个孤立闭合标签；out_len = 塌陷后长度；n = 被删掉几个；unchanged = 一个字节没动
WANT_CASES: dict[str, tuple[int, int, int, bool]] = {
    # ★ 事故形状：整片删干净（adversarial：不许"保留一部分"）
    "2000 个连写闭合标签": (2000, 0, 2000, False),
    "3 个连写闭合标签": (3, 0, 3, False),
    # ★ 阈值以下：**一个字节都不许动**（合法答复里零星缩写收口是这个形状）
    "2 个连写闭合标签（不到阈值）": (2, 18, 0, True),
    # ★ 正文里提到一次：不许误伤
    "正文里提到一次": (1, 21, 0, True),
    "空白隔开的 10 个": (10, 1, 10, False),
    "半角竖线 4 个": (4, 0, 4, False),
    # 上游会漏写一侧竖线（2026-12-08 实证）⇒ 这些变体也要认
    "漏写左竖线 3 个": (3, 0, 3, False),
    "两侧都没竖线 4 个": (4, 0, 4, False),
    # ★★ 回归护栏：合法调用块（有名标签 + 缩写收口）**绝不许**被塌陷
    "合法调用块（有名标签）": (1, 122, 0, True),
    "合法调用块 + 三段缩写收口": (3, 248, 0, True),
}

# 熔断阈值：缺省必须是 512；显式传 4 就必须在 4 停
WANT_TRIP_DEFAULT = 512
WANT_TRIP_CUSTOM = 4

# 入站清洗（历史毒饵）
WANT_STRIP_BIG_N = 2000
WANT_STRIP_BIG_LEN = 0
WANT_STRIP_PROSE_N = 0
WANT_STRIP_PROSE_UNCHANGED = True
# 合法调用块本来就要被剥（blocks + spans 各一）⇒ 2，不许因为这次改动变成 0 或 3
WANT_STRIP_LEGIT_N = 2

# 出口侧接线顺序（先塌陷、再解析）
WANT_PARSE_KIND = "text"
WANT_PARSE_LEN_AFTER = 0
# ⚠️ 对照：不塌陷时解析层会把整坨当正文（18000 = 2000 × 9）—— 这就是修之前的病
WANT_PARSE_LEN_BEFORE = 18000

fails: list[str] = []
checks: list[int] = [0]


def check(ok: bool, label: str, detail: str = "") -> None:
    checks[0] += 1
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, text=True)
    if proc.returncode != 0:
        print("❌ 探针跑挂了：", proc.stderr[-2000:])
        return 1
    got = json.loads(proc.stdout)

    rows = got.get("cases") or []
    check(len(rows) == len(WANT_CASES), "用例数一致（%d）" % len(WANT_CASES), "实际 %d" % len(rows))
    for r in rows:
        label = r.get("label")
        want = WANT_CASES.get(label)
        if want is None:
            check(False, str(label), "期望表里没有这条")
            continue
        w_count, w_out, w_n, w_same = want
        check(r.get("count") == w_count, label + " count", "期望 %d 实际 %r" % (w_count, r.get("count")))
        check(r.get("out_len") == w_out, label + " out_len", "期望 %d 实际 %r" % (w_out, r.get("out_len")))
        check(r.get("n") == w_n, label + " 删除个数", "期望 %d 实际 %r" % (w_n, r.get("n")))
        check(r.get("unchanged") is w_same, label + " unchanged",
              "期望 %r 实际 %r" % (w_same, r.get("unchanged")))

    td = got.get("trip_default") or {}
    check(td.get("at") == WANT_TRIP_DEFAULT, "熔断缺省阈值 == %d" % WANT_TRIP_DEFAULT,
          "实际在第 %r 个停" % (td.get("at"),))
    tc = got.get("trip_custom_4") or {}
    check(tc.get("at") == WANT_TRIP_CUSTOM, "熔断显式阈值 4 生效",
          "实际在第 %r 个停" % (tc.get("at"),))

    sb = got.get("strip_big") or {}
    check(sb.get("n") == WANT_STRIP_BIG_N, "入站清洗：2000 个标签全删（n=%d）" % WANT_STRIP_BIG_N,
          "实际 n=%r" % (sb.get("n"),))
    check(sb.get("out_len") == WANT_STRIP_BIG_LEN, "入站清洗：塌陷后正文长度为 0",
          "实际 %r" % (sb.get("out_len"),))
    check(sb.get("has_dsml") is False, "入站清洗：正文里再无 DSML 痕迹")
    sp = got.get("strip_prose") or {}
    check(sp.get("n") == WANT_STRIP_PROSE_N, "入站清洗：正文里提一次不动（n=0）",
          "实际 n=%r" % (sp.get("n"),))
    check(sp.get("unchanged") is WANT_STRIP_PROSE_UNCHANGED, "入站清洗：正文一个字都没改")
    sl = got.get("strip_legit_block") or {}
    check(sl.get("n") == WANT_STRIP_LEGIT_N, "入站清洗：合法调用块照旧被剥（n=%d）" % WANT_STRIP_LEGIT_N,
          "实际 n=%r" % (sl.get("n"),))

    pa = got.get("parse_big_after_collapse") or {}
    check(pa.get("kind") == WANT_PARSE_KIND, "出口侧：塌陷后解析判 text", "实际 %r" % (pa.get("kind"),))
    check(pa.get("val_len") == WANT_PARSE_LEN_AFTER, "出口侧：塌陷后正文长度为 0（不回给客户端）",
          "实际 %r" % (pa.get("val_len"),))
    pb = got.get("parse_big_without_collapse") or {}
    check(pb.get("val_len") == WANT_PARSE_LEN_BEFORE,
          "对照组（不塌陷）= 修复前的病：整坨当正文（%d）" % WANT_PARSE_LEN_BEFORE,
          "实际 %r" % (pb.get("val_len"),))

    print()
    if fails:
        print("❌ %d 项失败" % len(fails))
        return 1
    print("✅ 全部通过（%d 项）" % checks[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
