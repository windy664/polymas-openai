#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_broken_retry.py —— 「答复不可用 ⇒ 上游重发一次」的纯函数判据（2026-12-07）。

⭐ 验三件事（都不打上游、不碰生产）：
   ① usable.ts：派发前判「必填参数缺键 / 值为空」，口径只按实证；
   ② retry.ts：触发条件（拒派 / 缺必填参数）与纠正提示（只发给上游）；
   ③ switches.ts：POLYMAS_BROKEN_RETRY 缺省 off、ab 交替、耗时上限缺省 300000。
⭐ 判据纪律①：期望值**全部硬编码在本文件**，不引用被测模块的任何常量。
⭐ 判据纪律⑧：写完必须做变异测试（改坏被测对象 ⇒ 本判据必须红）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_retry_probe.mjs")

# ── ⭐ 硬编码期望 ──
WANT_UNUSABLE = {
    "read 全可用": [],
    "write 全可用": [],
    "write 缺 content": [{"idx": 0, "name": "write", "missing": ["content"], "empty": []}],
    "write path 空串": [{"idx": 0, "name": "write", "missing": [], "empty": ["path"]}],
    "write path 全空格": [{"idx": 0, "name": "write", "missing": [], "empty": ["path"]}],
    "write path null": [{"idx": 0, "name": "write", "missing": [], "empty": ["path"]}],
    "参数 JSON 坏": [],
    "工具没声明": [],
    "工具无 required": [],
    "混合：第 2 个坏": [{"idx": 1, "name": "write", "missing": ["content"], "empty": []}],
    "参数是数组": [],
}
WANT_TRIGGER = {
    "拒派 truncated_tag": {"reason": "refused:truncated_tag",
                           "detail": "工具调用块没写完整（truncated_tag）"},
    "拒派 arg_ambiguous": {"reason": "refused:arg_ambiguous",
                           "detail": "工具调用块没写完整（arg_ambiguous）"},
    "拒派但没 shape": {"reason": "refused:unknown", "detail": "工具调用块没写完整（unknown）"},
    "正常正文": None,
    "diag 为 null": None,
    "调用全可用": None,
    "调用缺必填": {"reason": "missing_required:write",
                   "detail": "write 的必填参数 content 缺失"},
    "坏 diag + 缺必填调用": {"reason": "missing_required:write",
                             "detail": "write 的必填参数 content 缺失"},
    # ⭐ 2026-12-07 生产实证：kimi 长上下文被上游静默关流（14 条精确 180s、零事件零首字节、
    #    proto_broken=0）⇒「上游一个字节都没给」必须触发原样重发；但正常正文不许误触发。
    "上游零内容": {"reason": "upstream_empty", "detail": "上游这一轮没给任何内容"},
    "零内容 + 缺 diag": {"reason": "upstream_empty", "detail": "上游这一轮没给任何内容"},
    "零内容 + 坏 diag 拒派优先": {"reason": "refused:truncated_tag",
                                  "detail": "工具调用块没写完整（truncated_tag）"},
    "非空正文不误触发": None,
}
WANT_RETRY_OK = {
    "重发拿到非空正文": 1,
    "重发仍空正文": 0,
    "重发拿到可用调用": 1,
    "重发调用缺必填": 0,
    # ⭐ 2026-12-07 用户要求：协议仍坏 ⇒ 有正文也**不算**救回（那正是「只发文本没有工具调用」）
    "重发拿到正文但协议仍坏": 0,
    "重发协议坏且正文空": 0,
}
WANT_ALLOWED = {
    "on 快": True,
    "a 快": True,
    "b 快": False,
    "off 快": False,
    "on 超时": False,
    "on 超时但不限": True,
    "on 恰好等于上限": True,
}
WANT_MODE = {
    "缺省": "off", "on": "on", "1": "on", "true": "on", "yes": "on",
    "ON 大写": "on", "ab": "ab", "off": "off", "空串": "off", "乱写": "off",
}
WANT_CAP = {"缺省": 300000, "0": 0, "60000": 60000, "非法值": 300000}
WANT_ARMS = ["a", "b", "a", "b"]
WANT_ARM_ON = "on"
WANT_ARM_OFF = "off"
# ⛔ 2026-12-07 用户明确纠正：重发 = 原样再发一次，**不许**再出现「往 question 追加纠正提示」
WANT_NO_APPEND_FN = False
# 真解析器 → 触发
WANT_PARSED = {
    "参数没收尾": {"kind": "text", "n_calls": 0, "diag_broken": True,
                   "diag_shape": "arg_unclosed", "reason": "refused:arg_unclosed"},
    "块没收尾": {"kind": "text", "n_calls": 0, "diag_broken": True,
                 "diag_shape": "truncated_tag", "reason": "refused:truncated_tag"},
    "缺必填参数": {"kind": "calls", "n_calls": 1, "diag_broken": False,
                   "diag_shape": None, "reason": "missing_required:write"},
    "正常调用": {"kind": "calls", "n_calls": 1, "diag_broken": False,
                 "diag_shape": None, "reason": None},
    "正常正文": {"kind": "text", "n_calls": 0, "diag_broken": False,
                 "diag_shape": None, "reason": None},
    # ⭐ 上游静默关流：空串走真解析器也是「正文为空且非拒派」⇒ 必须触发原样重发
    "上游零字节": {"kind": "text", "n_calls": 0, "diag_broken": False,
                   "diag_shape": None, "reason": "upstream_empty"},
}

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def trig_reason(t):
    return None if t is None else t.get("reason")


def main() -> int:
    proc = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, timeout=120)
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        print("💥 探针没跑完（退出码 %s）：\n%s" % (proc.returncode, err[-1500:]))
        return 3
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("💥 探针输出不是 JSON：\n%s" % out[-1500:])
        return 3

    print("[1] unusableCalls（派发前判可用性）", flush=True)
    for row in r.get("unusable") or []:
        want = WANT_UNUSABLE.get(row["label"])
        check(row["got"] == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))

    print("[2] retryTriggerOf（触发条件）", flush=True)
    for row in r.get("trigger") or []:
        want = WANT_TRIGGER.get(row["label"])
        check(row["got"] == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))

    print("[3] ⛔ 不许再有「往 question 追加纠正提示」的函数", flush=True)
    na = r.get("no_append") or {}
    check(na.get("has_build_retry_question") is WANT_NO_APPEND_FN,
          "retry.ts 不再导出 buildRetryQuestion（重发必须原样）",
          "实际 %r" % (na.get("has_build_retry_question"),))

    print("[4] retryAllowed（臂 + 耗时上限）", flush=True)
    for row in r.get("allowed") or []:
        want = WANT_ALLOWED.get(row["label"])
        check(row["got"] is want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))

    print("[5] 开关（缺省必须 off ⇒ 生产行为不变）", flush=True)
    for row in r.get("mode") or []:
        want = WANT_MODE.get(row["label"])
        check(row["got"] == want, "mode「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))
    for row in r.get("cap") or []:
        want = WANT_CAP.get(row["label"])
        check(row["got"] == want, "cap「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))
    check(r.get("arms") == WANT_ARMS, "ab 逐请求交替 → %r" % (WANT_ARMS,), "实际 %r" % (r.get("arms"),))
    check(r.get("armOn") == WANT_ARM_ON, "on → 恒 %r" % WANT_ARM_ON, "实际 %r" % (r.get("armOn"),))
    check(r.get("armOff") == WANT_ARM_OFF, "off → 恒 %r" % WANT_ARM_OFF, "实际 %r" % (r.get("armOff"),))

    print("[6] 真解析器 → 触发判定（不打上游）", flush=True)
    for row in r.get("parsed") or []:
        want = WANT_PARSED.get(row["label"])
        if want is None:
            check(False, "未知用例 %r" % (row["label"],))
            continue
        got = {"kind": row["kind"], "n_calls": row["n_calls"],
               "diag_broken": row["diag_broken"], "diag_shape": row["diag_shape"],
               "reason": trig_reason(row["trigger"])}
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    print("[7] retryOkFor（重发后可用：可用调用算救回；协议仍坏时正文不算）", flush=True)
    for row in r.get("retry_ok") or []:
        want = WANT_RETRY_OK.get(row["label"])
        check(row["got"] == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (row["got"],))

    print()
    if fails:
        print("❌ 重试判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 重试判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
