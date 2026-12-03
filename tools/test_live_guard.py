#!/usr/bin/env python3
"""tools/test_live_guard.py —— 「真打上游要显式放行」这���闸门的离线自检。

⭐⭐ **为什么要有这个**（2026-12-02 用户明确要求）：
   「不要做真实任务啊！我们生产在跑，生产就是真实人物。」
   ⇒ 每个打上游的请求都会在账号里留一条**删不掉**的会话（课代表侧无删除 API）。

⭐ **判据**：
   · 默认**必须拦住**（退出码 3）；
   · 显式 `POLYMAS_LIVE=1` 才放行；
   · 闸门**不许**自己发请求（它只判断，不联网）⇒ 本自检**离线**。
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


def main() -> int:
    print("=" * 66)
    print("polymas-openai 真打上游闸门 自检（离线）")
    print("=" * 66)
    import live_guard

    os.environ.pop("POLYMAS_LIVE", None)
    check(not live_guard.live_allowed(), "默认**不放行**")
    try:
        live_guard.require_live("http://127.0.0.1:8402/v1/chat/completions", "自检")
        check(False, "默认会拦住（应抛 SystemExit）", "没拦住！")
    except SystemExit as e:
        check(e.code == 3, "拦住时退出码 = 3（与『跑挂了』区分）", str(e.code))

    os.environ["POLYMAS_LIVE"] = "1"
    check(live_guard.live_allowed(), "POLYMAS_LIVE=1 ⇒ 放行")
    try:
        live_guard.require_live("http://127.0.0.1:8402/v1/chat/completions", "自检")
        check(True, "放行后不拦")
    except SystemExit:
        check(False, "放行后不拦", "被拦了！")
    os.environ.pop("POLYMAS_LIVE", None)

    # ⭐ 装了闸的工具清单（防止以后新增工具忘了装）
    import glob
    hit = []
    for f in sorted(glob.glob(os.path.join(REPO, "tools", "*.py"))):
        name = os.path.basename(f)
        if name.startswith(("bench_", "probe_", "ab_", "artifact_", "check_fidelity")):
            with open(f, encoding="utf-8") as fp:
                if "live_guard" in fp.read():
                    hit.append(name)
    check(len(hit) >= 10, "会打上游的工具都装了闸", f"{len(hit)} 个: {hit}")

    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
