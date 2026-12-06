#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_smoke_trace.py —— 自检：ci_smoke.trace_tool_calls 认得协议 v2 的 <tool> 标签。

⭐⭐ 为什么要有这个（2026-12-06 真实事故）：
   full 层跑完 A1–A9 全绿，却崩在**判据脚本自己**身上：
   trace_tool_calls 里写的是 rest[:cm.index()]，而 Python 的 re.Match 没有 .index
   ⇒ AttributeError ⇒ 整轮 full 白烧（几十条删不掉的上游会话）。
   fast 层不走这条路径 ⇒ push 门槛一路绿，问题只在最贵的那一层第一次暴露。

   ⇒ 凡是「只有 full 才走」的代码路径，必须有一条**离线**判据（不打上游）。

⭐ 纪律：
   · 期望值全部硬编码在本文件（纪律①：不引用被测对象的常量表）；
   · 不打上游、不碰 8402、不读凭证；ci_smoke 导入时会改写 4 个 env
     （speed / log / reqlog / trace）⇒ 先把 CI_SMOKE_OUT 指到临时目录再导入
     （纪律②：离线自检必须隔离设备会写的每一个文件）；
   · 崩了要 exit 3 + 明确标记（纪律③：不许把崩溃静默成通过）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CI_SMOKE = os.path.join(REPO, "tools", "ci_smoke.py")

# ── ⭐ 硬编码期望（纪律①：不引用被测对象的常量表）──
WANT_NAMES = ["read", "shell"]
WANT_NAMES_ALL = ["read", "grep", "shell"]
WANT_READ_ARGS = {"path": "README.md"}
WANT_SHELL_ARGS = {"command": "ls -la"}
#: 只认这条时间线之后的记录；OLD_TS 在它之前
SINCE = 1000.0
OLD_TS = 900.0
NEW_TS = 2000.0
#: ci_smoke 导入时会改写的 4 个 env（必须全部落在临时目录里）
ISOLATED_KEYS = ("POLYMAS_SPEED_FILE", "POLYMAS_LOG_FILE",
                 "POLYMAS_REQLOG_FILE", "POLYMAS_TRACE_DIR")

NL = chr(10)


def rec(kind: str, ts: float, text: str) -> str:
    return json.dumps({"kind": kind, "ts": ts, "text": text}, ensure_ascii=False)


#: 合成 trace（每条都对应一条期望，全部硬编码）
TRACE_LINES = [
    # ① 真调用：行首开标签 + <arg> 参数
    rec("answer", NEW_TS, NL.join([
        "先读一下文件。",
        '<tool name="read">',
        '<arg name="path">README.md</arg>',
        "</tool>",
    ])),
    # ② 正文里「提到」标签（不在行首），后面还跟着一个闭合标签
    #    ⇒ 开标签必须在行首，否则整段正文会被当成一次调用
    rec("answer", NEW_TS, NL.join([
        '正文里提到 <tool name="write"> 这种写法不算调用。',
        "后面还有一行普通正文。",
        "</tool>",
    ])),
    # ③ 没闭合 ⇒ 不许崩，也不许算
    rec("answer", NEW_TS, NL.join(['<tool name="edit">', "这里没有闭合标签"])),
    # ④ 思考记录里的工具块 ⇒ 只看 answer，不许算
    rec("reasoning", NEW_TS, NL.join(['<tool name="todowrite">', "</tool>"])),
    # ⑤ 时间线之前 ⇒ 不许算
    rec("answer", OLD_TS, NL.join(['<tool name="grep">', "</tool>"])),
    # ⑥ 第二个真调用：name 用单引号
    rec("answer", NEW_TS, NL.join([
        "<tool name='shell'>",
        '<arg name="command">ls -la</arg>',
        "</tool>",
    ])),
    "这不是 JSON",   # 脏行
    "",              # 空行
]


def load_ci_smoke():
    spec = importlib.util.spec_from_file_location("ci_smoke_under_test", CI_SMOKE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    fails = []

    def check(ok, label, detail=""):
        print("  %s %s%s" % ("✅" if ok else "❌", label,
                             ("  —— " + detail) if detail else ""), flush=True)
        if not ok:
            fails.append(label)

    tmp = tempfile.mkdtemp(prefix="smoke-trace-")
    saved = {k: os.environ.get(k) for k in ISOLATED_KEYS}
    saved_out = os.environ.get("CI_SMOKE_OUT")
    try:
        # ⭐ 先隔离再导入：ci_smoke 在模块级就会改写那 4 个 env
        os.environ["CI_SMOKE_OUT"] = tmp
        os.environ.pop("POLYMAS_LIVE", None)   # 不放行真上游
        mod = load_ci_smoke()

        for k in ISOLATED_KEYS:
            v = os.environ.get(k, "")
            check(v.startswith(tmp), "%s 落在临时目录（不碰生产文件）" % k,
                  "实际 %r" % (v,))

        tdir = os.environ["POLYMAS_TRACE_DIR"]
        with open(os.path.join(tdir, "upstream.jsonl"), "w", encoding="utf-8") as f:
            f.write(NL.join(TRACE_LINES) + NL)

        calls = mod.trace_tool_calls(SINCE)
        names = [c[0] for c in calls]
        check(names == WANT_NAMES, "工具名序列 == %s" % (WANT_NAMES,),
              "实际 %r" % (names,))

        args_by_name = {c[0]: json.loads(c[1]) for c in calls}
        check(args_by_name.get("read") == WANT_READ_ARGS,
              "read 的参数 == %s" % (WANT_READ_ARGS,),
              "实际 %r" % (args_by_name.get("read"),))
        check(args_by_name.get("shell") == WANT_SHELL_ARGS,
              "shell 的参数 == %s" % (WANT_SHELL_ARGS,),
              "实际 %r" % (args_by_name.get("shell"),))

        all_names = [c[0] for c in mod.trace_tool_calls(0.0)]
        check(all_names == WANT_NAMES_ALL, "since=0 时工具名序列 == %s" % (WANT_NAMES_ALL,),
              "实际 %r" % (all_names,))
        check("write" not in all_names, "正文里提到的标签不算调用（开标签必须在行首）")
        check("todowrite" not in all_names, "思考记录里的工具块不算（只看 answer）")
        check("edit" not in all_names, "没闭合的工具块不算，且不许崩")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if saved_out is None:
            os.environ.pop("CI_SMOKE_OUT", None)
        else:
            os.environ["CI_SMOKE_OUT"] = saved_out

    print()
    if fails:
        print("❌ 自检失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ trace 工具调用识别自检通过（full 层专用路径，能绿也能红）")
    return 0


if __name__ == "__main__":
    # ⭐ 崩了要能被变异器认出来（退出码 3 + 明确标记行）⇒ 不许把「崩溃」当成「判据红了」
    try:
        _rc = main()
    except Exception as _e:  # noqa: BLE001
        print("💥 自检崩了：%s: %s" % (type(_e).__name__, str(_e)[:300]))
        sys.exit(3)
    sys.exit(_rc)
