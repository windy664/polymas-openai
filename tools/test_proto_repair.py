#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_proto_repair.py —— 协议自我修复判据（2026-12-07 用户要求）。

⭐ 三类修复都只修「有证据」的形状问题：
   A 官方 token 全角还原（总是做）；B1 只缺块收尾；B2 末尾参数值是完整 JSON；B3 开标签缺 >。
   C 内容可能真被截断 ⇒ 不修（交给上游重发）。
⭐ 判据纪律①：期望值全部硬编码；纪律⑧：写完必须做变异测试。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_repair_probe.mjs")

# ── ⭐ 硬编码期望 ──
WANT_NORMALIZE = {
    "正文全角不动": {"n": 0, "text": "这是正文里的全角｜符号，不该动"},
    "<｜ 还原": {"n": 2, "text": "<|close|>argument"},
    "｜> 还原": {"n": 1, "text": "<|open|>x|>"},
    "孤立全角不动": {"n": 0, "text": "a｜b"},
}
WANT_TRAILING = {
    "B1 只缺块收尾": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 1, "changed": True},
    "B2 末尾参数值是完整 JSON": {"fixedTags": 0, "closedArgs": 1, "closedBlocks": 1, "changed": True},
    "B2 值不是 JSON": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "B3 开标签缺 >": {"fixedTags": 1, "closedArgs": 1, "closedBlocks": 1, "changed": True},
    "中间参数没收尾": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "中间参数值是 JSON 但后面还有参数": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "收尾后还有正文": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "块已收尾": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "没有块": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
    "没有参数": {"fixedTags": 0, "closedArgs": 0, "closedBlocks": 0, "changed": False},
}
WANT_PARSED = {
    "B1 只缺块收尾": {"off_broken": True, "off_shape": "truncated_tag",
                      "on_kind": "calls", "on_n": 1, "on_names": ["read"],
                      "on_repaired": {"tags": 0, "args": 0, "blocks": 1}},
    "B2 末尾参数值是完整 JSON": {"off_broken": True, "off_shape": "truncated_tag",
                                 "on_kind": "calls", "on_n": 1, "on_names": ["todowrite"],
                                 "on_repaired": {"tags": 0, "args": 1, "blocks": 1}},
    "B2 值不是 JSON": {"off_broken": True, "off_shape": "truncated_tag",
                       "on_kind": "text", "on_n": 0, "on_names": [], "on_repaired": None},
    "B3 开标签缺 >": {"off_broken": True, "off_shape": "truncated_tag",
                      "on_kind": "calls", "on_n": 1, "on_names": ["todowrite"],
                      "on_repaired": {"tags": 1, "args": 1, "blocks": 1}},
    "中间参数没收尾": {"off_broken": True, "off_shape": "truncated_tag",
                       "on_kind": "text", "on_n": 0, "on_names": [], "on_repaired": None},
    "中间参数值是 JSON 但后面还有参数": {"off_broken": True, "off_shape": "truncated_tag",
                                        "on_kind": "text", "on_n": 0, "on_names": [],
                                        "on_repaired": None},
    "收尾后还有正文": {"off_broken": True, "off_shape": "truncated_tag",
                       "on_kind": "text", "on_n": 0, "on_names": [], "on_repaired": None},
    "正常调用": {"off_broken": False, "off_shape": None,
                 "on_kind": "calls", "on_n": 1, "on_names": ["read"], "on_repaired": None},
}
WANT_REAL = {
    "真实 kimi 全角收尾": {"off_kind": "calls", "off_n": 1, "off_names": ["shell"],
                           "on_kind": "calls", "on_n": 1, "on_names": ["shell"],
                           "normalized_gt0": True, "on_repaired": None},
    "真实 todowrite 缺 >": {"off_kind": "text", "off_n": 0, "off_names": [],
                            "on_kind": "calls", "on_n": 1, "on_names": ["todowrite"],
                            "normalized_gt0": False,
                            "on_repaired": {"tags": 1, "args": 1, "blocks": 1}},
}

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, timeout=120)
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        print("💥 探针没跑完（退出码 %s）：\n%s" % (proc.returncode, err[-1200:]))
        return 3
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("💥 探针输出不是 JSON：\n%s" % out[-1200:])
        return 3

    print("[1] A 类：官方 token 全角还原（总是做，不受开关影响）", flush=True)
    for row in r.get("normalize") or []:
        want = WANT_NORMALIZE.get(row["label"])
        got = {"n": row["n"], "text": row["text"]}
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    print("[2] B 类：只补有证据的收尾", flush=True)
    for row in r.get("trailing") or []:
        want = WANT_TRAILING.get(row["label"])
        got = {
            "fixedTags": row["fixedTags"], "closedArgs": row["closedArgs"],
            "closedBlocks": row["closedBlocks"], "changed": row["changed"],
        }
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    print("[3] 真解析器：开关 off 不修、on 才修", flush=True)
    for row in r.get("parsed") or []:
        want = WANT_PARSED.get(row["label"])
        if want is None:
            check(False, "未知用例 %r" % (row["label"],))
            continue
        off, on = row["off"], row["on"]
        got = {
            "off_broken": off["broken"], "off_shape": off["shape"],
            "on_kind": on["kind"], "on_n": on["n"], "on_names": on["names"],
            "on_repaired": on["repaired"],
        }
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    print("[4] 真实生产答复（fixture）", flush=True)
    for row in r.get("real") or []:
        want = WANT_REAL.get(row["label"])
        if want is None:
            check(False, "未知用例 %r" % (row["label"],))
            continue
        off, on = row["off"], row["on"]
        got = {
            "off_kind": off["kind"], "off_n": off["n"], "off_names": off["names"],
            "on_kind": on["kind"], "on_n": on["n"], "on_names": on["names"],
            "normalized_gt0": bool(on["normalized"]), "on_repaired": on["repaired"],
        }
        check(got == want, "「%s」→ %r" % (row["label"], want), "实际 %r" % (got,))

    # [开关] POLYMAS_PROTO_REPAIR 的三态（off/on/ab）—— 值语义必须稳定
    print("[开关] POLYMAS_PROTO_REPAIR 模式解析", flush=True)
    want_modes = {"": "off", "on": "on", "ab": "ab", "1": "on", "junk": "off"}
    got_modes = r.get("modes") or {}
    for k, want in want_modes.items():
        check(got_modes.get(k) == want,
              "POLYMAS_PROTO_REPAIR=%r ⇒ %r" % (k, want),
              "实际 %r" % (got_modes.get(k),))

    print()
    if fails:
        print("❌ 自我修复判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 自我修复判据通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
