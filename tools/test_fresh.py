#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_fresh.py —— src/fresh.ts（/health 的 code_fresh）的离线判据。

⭐ 依据：2026-12-06 盘点发现 `/health` 对外暴露 `code_fresh`，而 main.ts 的 freshness()
   恒返回 `fresh: null` ⇒ 「看起来有、实际没有」。本判据锁住真实现的行为。

⚠️ 期望值全部硬编码在本文件（纪律①）；判据必须做变异测试（纪律⑧）。
⚠️ 零副作用（纪律②）：探针只在临时目录里造 .ts 文件，不碰生产、不碰仓库。
⚠️ 跑法：`TZ=UTC`（探针用本地时区格式化 iso；固定 UTC 才能硬编码期望串）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_fresh_probe.mjs")

# ── 硬编码期望（纪律①）：epoch 秒 → UTC 串（探针跑在 TZ=UTC 下）──
#   950s  = 1970-01-01 00:15:50 ；1000s = 00:16:40 ；1200s = 00:20:00
ISO_950 = "1970-01-01 00:15:50"
ISO_1000 = "1970-01-01 00:16:40"
ISO_1200 = "1970-01-01 00:20:00"
ISO_900 = "1970-01-01 00:15:00"

WANT = {
    # 全部比进程旧（start=1000）⇒ 新鲜
    "all_older": {
        "fresh": True, "stale_files": [],
        "started_at": 1000.0, "started_at_iso": ISO_1000,
        "source_newest": 950.0, "source_newest_iso": ISO_950,
        "source_newest_files": ["sub/b.ts"],
    },
    # 有文件比进程新（1200 > 1000 + 1）⇒ 跑的是旧代码
    "one_newer": {
        "fresh": False, "stale_files": ["c.ts"],
        "source_newest": 1200.0, "source_newest_iso": ISO_1200,
    },
    # 边界：只新 0.5s（< 容忍 1.0s）⇒ 不算 stale（防「同一秒内写文件」误报）
    "within_tolerance": {"fresh": True, "stale_files": [], "source_newest": 1000.5},
    # 刚超容忍：新 1.5s ⇒ stale
    "just_over_tolerance": {"fresh": False, "stale_files": ["e.ts"]},
    # 拿不到启动时刻 ⇒ fresh 必须是 null（**不许假装新鲜**）
    "no_start_time": {
        "fresh": None, "stale_files": [],
        "started_at": 0.0, "started_at_iso": "",
    },
    # 目录里没有 .ts
    "empty_dir": {
        "fresh": True, "stale_files": [],
        "source_newest": 0.0, "source_newest_iso": "", "source_newest_files": [],
    },
    # 非 .ts（note.md，mtime 5000）不算；子目录里的 .ts 要算
    "only_ts_recursive": {
        "fresh": True, "stale_files": [],
        "source_newest": 900.0, "source_newest_iso": ISO_900,
        "source_newest_files": ["sub/deep/x.ts"],
    },
    # mtime 拿不到（stat 失败）⇒ 跳过，不算 stale
    "mtime_missing": {
        "fresh": True, "stale_files": [],
        "source_newest": 900.0, "source_newest_files": ["a.ts"],
    },
}

FAILED = []


def check(name, cond, detail=""):
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:220])
    if not cond:
        FAILED.append(name)


def same(got, want):
    if isinstance(want, float) and isinstance(got, (int, float)) and not isinstance(got, bool):
        return abs(float(got) - want) < 1e-6
    return got == want


def main() -> int:
    env = dict(os.environ)
    env["TZ"] = "UTC"
    p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, env=env, timeout=120)
    if p.returncode != 0:
        print("探针崩了：", p.stderr.decode("utf-8", "replace")[-1200:])
        return 3
    try:
        rows = json.loads(p.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("探针输出不是 JSON：", p.stdout.decode("utf-8", "replace")[-800:])
        return 3

    by_name = {r["scenario"]: r for r in rows}
    print("[1] 场景覆盖", flush=True)
    check("1.0 八个场景都跑到了",
          sorted(by_name) == sorted(WANT),
          "实际 %r" % (sorted(by_name),))

    for name, want in WANT.items():
        got = by_name.get(name) or {}
        print("[2] %s" % name, flush=True)
        for k, v in want.items():
            check("%s.%s" % (name, k), same(got.get(k), v),
                  "期望 %r 实际 %r" % (v, got.get(k)))

    print("", flush=True)
    if FAILED:
        print("❌ %d 条不过：%s" % (len(FAILED), ", ".join(FAILED)))
        return 1
    print("✅ 全部通过（%d 条断言）" % sum(len(v) for v in WANT.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
