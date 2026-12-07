#!/usr/bin/env python3
# tools/test_idle_reset.py —— 空闲清历史（2026-12-07 用户拍板）
#
#   · 开关 POLYMAS_IDLE_RESET_MINUTES：缺省/0/非法值 = 关；" 15 " = 15。
#   · 会话指纹 = 课程 + 模型 + 首条 user 文本的哈希（同输入同指纹；换任一维就变）。
#   · 判定：首次不清；gap < 阈值不清；gap >= 阈值清；每次都更新 lastSeen。
#   · 清历史那一轮真的不渲染对话记录（agent + plain 两条路都要验）。
#
# ⚠️ 期望值独立硬编码（纪律①）：全部写在本文件里，不从被测模块取。
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PROBE = REPO / "tools" / "ts_idle_probe.mjs"

WANT_MINUTES = {
    "empty": 0, "on15": 15, "zero": 0, "bad": 0, "neg": 0,
    "spaced": 15, "float": 0, "emptyStr": 0,
}
WANT_KEY = {
    "same": True, "diffFirst": True, "diffCourse": True, "diffModel": True,
    "len": 16, "hex": True,
}
WANT_DECIDE = {
    "off": {"reset": False, "gapSec": None, "firstSeen": False},
    "first": {"reset": False, "gapSec": None, "firstSeen": True},
    "gap10": {"reset": False, "gapSec": 10, "firstSeen": False},
    "gap899": {"reset": False, "gapSec": 899, "firstSeen": False},
    "gap900": {"reset": True, "gapSec": 900, "firstSeen": False},
    "otherKey": {"reset": False, "gapSec": None, "firstSeen": True},
}
WANT_BUILD = {
    "with_has_dialog": True,
    "with_has_hist_marker": True,
    "no_has_dialog": False,
    "no_has_hist_marker": False,
    "no_has_quest": True,
    "no_has_tools": True,
    "plain_with_has_dialog": True,
    "plain_no_has_dialog": False,
    "plain_no_has_quest": True,
}

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", str(PROBE)], capture_output=True, cwd=REPO, timeout=180)
    if proc.returncode != 0:
        check(False, "探针跑通", "stderr=%r" % (proc.stderr.decode("utf-8", "replace")[-400:],))
        print("❌ 空闲清历史判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    got = json.loads(proc.stdout.decode("utf-8"))

    print("[I1] 开关解析（缺省关；写错不许乱清历史）", flush=True)
    for k, want in WANT_MINUTES.items():
        check(got["minutes"].get(k) == want, "minutes[%s] == %r" % (k, want), "实际 %r" % got["minutes"].get(k))

    print("[I2] 会话指纹（课程 + 模型 + 首条 user）", flush=True)
    for k, want in WANT_KEY.items():
        check(got["key"].get(k) == want, "key.%s == %r" % (k, want), "实际 %r" % got["key"].get(k))

    print("[I3] 判定（首次不清 / 未到阈值不清 / 到阈值清 / 每次更新 lastSeen）", flush=True)
    for k, want in WANT_DECIDE.items():
        check(got["decide"].get(k) == want, "decide.%s == %r" % (k, want), "实际 %r" % got["decide"].get(k))

    print("[I4] 清历史那一轮真的不渲染对话记录", flush=True)
    for k, want in WANT_BUILD.items():
        check(got["build"].get(k) == want, "build.%s == %r" % (k, want), "实际 %r" % got["build"].get(k))

    print()
    if fails:
        print("❌ 空闲清历史判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 空闲清历史判据全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
