#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_outer_close.py —— 「上游不写 </invoke>、只用外层 </calls> 收口」的判据。

背景（2026-12-08 生产实证）：deepseek-v4.1-flash 的块是
    <｜DSML｜ calls><｜DSML｜ invoke name="bash"><｜DSML｜ parameter …>…</｜DSML｜ parameter></｜DSML｜ calls>
—— **没有 </invoke>**。旧解析只认 </invoke> ⇒ 判 native_truncated ⇒ 502 ⇒ 客户端 50113。
trace 实测 216 条 DSML 答复里只有 25 条写了 </invoke>。

⭐ 判据纪律①：期望值全部硬编码在本文件，不引用被测模块的常量。
⭐ 判据纪律⑧：改坏被测对象 ⇒ 本文件必须变红（见 tools/mutate_outer_close.sh 的说明）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_outer_close_probe.mjs")

# ── ⭐ 硬编码期望（label, repair）→ dict ──
#   kind/n/names/args 是「派发结果」；broken/truncated/shape 是「拒派理由」；
#   outer_closed 是「容忍了缺 </invoke>」的留痕。
WANT: dict[tuple[str, bool], dict] = {
    # ① 生产形状：必须派发，且参数完整
    ("缺 </invoke> 的完整块", False): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo hi"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
    ("缺 </invoke> 的完整块", True): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo hi"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
    # ② 老形状：行为必须一模一样（不许因为这次修复改变已能跑的路径）
    ("写了 </invoke> 的完整块", False): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo hi"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": None, "tail_truncated": None,
    },
    ("写了 </invoke> 的完整块", True): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo hi"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": None, "tail_truncated": None,
    },
    # ③ 真截断：必须拒派，形状 native_truncated
    ("外层没闭合（真截断）", False): {
        "kind": "text", "n": 0, "names": [], "args": [], "broken": 1, "truncated": 1,
        "shape": "native_truncated", "outer_closed": None, "tail_truncated": None,
    },
    ("外层没闭合（真截断）", True): {
        "kind": "text", "n": 0, "names": [], "args": [], "broken": 1, "truncated": 1,
        "shape": "native_truncated", "outer_closed": None, "tail_truncated": None,
    },
    # ④ 值可能被切在半路 ⇒ 不许当完整块派发
    ("外层闭合但参数未收尾", False): {
        "kind": "text", "n": 0, "names": [], "args": [], "broken": 1, "truncated": 1,
        "shape": "native_truncated", "outer_closed": None, "tail_truncated": None,
    },
    ("外层闭合但参数未收尾", True): {
        "kind": "text", "n": 0, "names": [], "args": [], "broken": 1, "truncated": 1,
        "shape": "native_truncated", "outer_closed": None, "tail_truncated": None,
    },
    # ⑤ 前一块的 </calls> 不许给后一块背书 ⇒ 只派发第一块，第二块被剥掉且必须留痕
    ("前一块闭合、本块未闭合", False): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo one"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": None, "tail_truncated": 1,
    },
    ("前一块闭合、本块未闭合", True): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "echo one"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": None, "tail_truncated": 1,
    },
    # ⑥ 正文与调用并存
    ("块前有正文", False): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "ls"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
    ("块前有正文", True): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "ls"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
    # ⑦ 半角分隔符
    ("半角分隔符缺 </invoke>", False): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "ls"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
    ("半角分隔符缺 </invoke>", True): {
        "kind": "calls", "n": 1, "names": ["bash"],
        "args": [{"command": "ls"}], "broken": 0, "truncated": 0,
        "shape": None, "outer_closed": ["1"], "tail_truncated": None,
    },
}

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", PROBE], cwd=REPO, capture_output=True, text=True)
    if proc.returncode != 0:
        print("❌ 探针跑挂了：", proc.stderr[-2000:])
        return 1
    rows = json.loads(proc.stdout)
    check(len(rows) == len(WANT), "用例数一致（%d）" % len(WANT), "实际 %d" % len(rows))

    got = {(r["label"], r["repair"]): r for r in rows}
    for (label, repair), want in WANT.items():
        r = got.get((label, repair))
        if r is None:
            check(False, label + " / repair=%s" % repair, "探针没有这条")
            continue
        tag = label + " / repair=%s" % repair
        for key in ("kind", "n", "names", "broken", "truncated", "shape"):
            check(r.get(key) == want[key], tag + " " + key, "期望 %r 实际 %r" % (want[key], r.get(key)))
        if want["kind"] == "calls":
            check(r.get("args") == want["args"], tag + " args",
                  "期望 %r 实际 %r" % (want["args"], r.get("args")))
        check(r.get("outer_closed") == want["outer_closed"], tag + " outer_closed",
              "期望 %r 实际 %r" % (want["outer_closed"], r.get("outer_closed")))
        check(r.get("tail_truncated") == want["tail_truncated"], tag + " tail_truncated",
              "期望 %r 实际 %r" % (want["tail_truncated"], r.get("tail_truncated")))

    print()
    if fails:
        print("❌ %d 项失败" % len(fails))
        return 1
    print("✅ 全部通过（%d 项）" % (len(rows) * 8))
    return 0


if __name__ == "__main__":
    sys.exit(main())
