#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_hybrid_tag.py —— 「模型把四家协议混着写」的离线判据（2026-12-07）。

⭐ 起因（生产实证，不是猜）：kimi-k3.1-pro 在长会话里把协议混着写 ——
   开 <tool name="…">（我们教的）+ 参数用 <argument key="…">（XTML 味）+ 收尾用
   </parameter> / </invoke> / </function> / </tool_call>（还带零宽字符）。
   旧解析器只认 </tool> 与 </arg…> ⇒ 整块判 truncated_tag 剥掉 ⇒ 客户端拿不到调用
   ⇒ 用户看到「写着写着不执行了，但它明明有行动趋势」。
⭐ 判据打在**用户可见结果**上（纪律⑥）：必须派发的那几条要真的派出调用、参数完整、
   正文里不许漏出信封残片；真截断的那两条必须**拒派**（半截命令不许执行）。
⚠️ 期望值全部硬编码在本文件（纪律①）；fixture 是生产原文（tools/fixtures/hybrid_tag/）。

跑法：python3 tools/test_hybrid_tag.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_hybrid_probe.mjs")

# ── 硬编码期望（纪律①）──
#: 必须派发：文件名 → (工具名序列, 每个调用的参数断言)
WANT_CALLS = {
    # 回归：标准 <tool>/<arg>/</tool> 必须仍然通
    "wellformed_probe.txt": (
        ["probe_tool"],
        [{"message": "hello"}],
    ),
    "wellformed_multi_arg.txt": (
        ["shell"],
        [{"background": True, "command_has": "date '+now: %F %T'"}],
    ),
    # ⭐ 混合形状：<argument key> + </parameter> + </invoke>
    "argkey_parameter_invoke.txt": (
        ["shell"],
        [{"command_has": "COLAB=/home/user/.local/bin/colab",
          "command_tail": "date '+end: %F %T'"}],
    ),
    "argkey_parameter_invoke_long.txt": (
        ["shell"],
        [{"command_has": "INCIDENTS.log"}],
    ),
    # ⭐ <arg name> + </parameter> + </function> + </tool_call>（零宽）
    "write_parameter_function_toolcall.txt": (
        ["write"],
        [{"path": "/tmp/colab_art2/sync_ckpt.py", "content_has": "SYNC_EXIT"}],
    ),
    "two_writes_zwsp_toolcall.txt": (
        ["write", "write"],
        [{"path": "/tmp/colab_art2/riserow.py"},
         {"path": "/tmp/colab_art2/kwatch2.sh"}],
    ),
    "two_writes_zwsp_toolcall_b.txt": (
        ["write", "write"],
        [{"path": "/tmp/colab_art2/riserow.py"},
         {"path": "/tmp/colab_art2/kwatch2.sh"}],
    ),
    # ⭐ 2026-12-07 08:45:01 生产实证：参数**开标签**写成 <parameter name="k">（Qwen 味）
    "parameter_open_tags.txt": (
        ["write"],
        [{"path": "/tmp/colab_art2/stage2.sh",
          "content_has": "D=/tmp/colab_art2"}],
    ),
    # ⭐ 4 个块，块间夹平台「（AI生成）」装饰
    "four_blocks_with_decoration.txt": (
        ["shell", "shell", "shell", "execute"],
        # ⭐ 每块用**它独有**的片段（已核过唯一性）⇒ 块串线/漏块都会红
        [{"command_has": "COLAB=/home/user/.local/bin/colab"},
         {"command_has": "GATE_PATH_IN_UPLOAD_LOCK"},
         {"command_has": "RACE5_TRY_COUNT"},
         {"code_has": "search({"}],
    ),
}

#: 必须拒派（真截断 / 开标签写坏 / 参数没收尾）：文件名 → 说明
WANT_REFUSE = {
    "must_refuse_unclosed_arg.txt": "最后一个参数完全没有收尾（块也没收尾）",
    "must_refuse_broken_arg_open.txt": "参数开标签缺 > （<argument key=… type=…[{…）",
    # ⭐ 下面两条是**合成负向**用例（形状取自生产实证）：专测「参数没收尾 ⇒ 不许派发」
    "must_refuse_arg_unclosed_block_closed.txt": "块有 </tool> 收尾，但最后一个参数没收尾",
    "must_refuse_arg_unclosed_foreign_close.txt": "块用 </invoke> 收尾，但参数没收尾",
    "must_refuse_first_block_truncated_second_ok.txt": "第一个块断了、第二个块完整 ⇒ 不许跨块吞",
    # ⭐ 开标签认 <parameter> 之后，收尾仍必须存在（半截参数不许执行）
    "must_refuse_parameter_unclosed.txt": "参数开标签是 <parameter>，但最后一个参数没有 </parameter> 收尾",
}

#: 必须拒派（工具不在白名单）且**正文不许漏残片**
WANT_BLOCKED = {
    "must_block_unknown_tool_foreign_close.txt": "白名单外的工具 + 外来收尾标签",
}

#: 客户端实际拿到的正文里**不许**漏出的残片
FORBIDDEN_LEAK = ["<tool", "tool_call", "</parameter>", "</invoke>", "</function>", "</argument>"]

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  OK   " if cond else "  FAIL ") + name)
    if detail:
        print("         " + detail[:220])
    if not cond:
        FAILED.append(name)


p = subprocess.run(["node", PROBE], capture_output=True, cwd=REPO, timeout=120)
if p.returncode != 0:
    print("探针崩了：", p.stderr.decode("utf-8", "replace")[-800:])
    sys.exit(3)
r = json.loads(p.stdout.decode("utf-8", "replace"))

print("[1] 必须派发的：真的派出调用、参数完整")
for fn, (want_names, want_args) in WANT_CALLS.items():
    got = r.get(fn) or {}
    calls = got.get("calls") or []
    check("1.1 %s 判成 calls" % fn, got.get("kind") == "calls",
          "kind=%r proto_shape=%r" % (got.get("kind"), (got.get("diag") or {}).get("proto_shape")))
    check("1.2 %s 工具名序列 = %r" % (fn, want_names),
          [c.get("name") for c in calls] == want_names,
          "实际 %r" % ([c.get("name") for c in calls],))
    for i, want in enumerate(want_args):
        if i >= len(calls):
            check("1.3 %s 第 %d 个调用的参数" % (fn, i + 1), False, "没有这个调用")
            continue
        try:
            args = json.loads(calls[i].get("args") or "{}")
        except Exception as e:
            check("1.3 %s 第 %d 个调用参数是 JSON" % (fn, i + 1), False, repr(e))
            continue
        for k, v in want.items():
            if k.endswith("_has"):
                key = k[:-4]
                check("1.3 %s #%d %s 含 %r" % (fn, i + 1, key, v),
                      isinstance(args.get(key), str) and v in args.get(key),
                      "实际 %r" % (str(args.get(key))[:120],))
            elif k.endswith("_tail"):
                key = k[:-5]
                check("1.3 %s #%d %s 以 %r 收尾" % (fn, i + 1, key, v),
                      isinstance(args.get(key), str) and args.get(key).rstrip().endswith(v),
                      "实际尾部 %r" % (str(args.get(key))[-60:],))
            else:
                check("1.3 %s #%d %s == %r" % (fn, i + 1, k, v), args.get(k) == v,
                      "实际 %r" % (args.get(k),))

print("[2] 客户端实际拿到的正文里不许有信封残片")
#: 判成 calls 时网关**不发正文**（stream.ts / chat.ts 只发 tool_calls）⇒ 正文必须为空
for fn in WANT_CALLS:
    text = (r.get(fn) or {}).get("text") or ""
    check("2.1 %s 判成 calls 时不交付正文" % fn, text == "", repr(text[:160]))
#: 拒派 / 拒收时正文会被剥掉区间 ⇒ 剥完不许剩残片（这才是 spans 真会影响可见输出的路）
for fn in list(WANT_REFUSE) + list(WANT_BLOCKED):
    text = (r.get(fn) or {}).get("text") or ""
    for bad in FORBIDDEN_LEAK:
        check("2.2 %s 剥完正文不含 %r" % (fn, bad), bad not in text, repr(text[:160]))

#: ⭐ 标签层（spans 住这层）单独剥一遍也不许剩残片 —— 收尾标签之后的 </function> /
#:    </tool_call> / <tool_call> 都算残片（收尾后残片不入 span 就会漏进正文）
for fn in list(WANT_CALLS) + list(WANT_REFUSE) + list(WANT_BLOCKED):
    tag_text = (r.get(fn) or {}).get("tagText") or ""
    for bad in FORBIDDEN_LEAK:
        check("2.3 %s 标签层剥完不含 %r" % (fn, bad), bad not in tag_text, repr(tag_text[:160]))

print("[3] 必须拒派：真截断 / 开标签写坏 / 参数没收尾（半截命令不许执行）")
for fn, why in WANT_REFUSE.items():
    got = r.get(fn) or {}
    check("3.1 %s 不派发（%s）" % (fn, why), got.get("kind") == "text" and not (got.get("calls") or []),
          "kind=%r calls=%r" % (got.get("kind"), got.get("calls")))
    check("3.2 %s 记了 proto_broken" % fn, bool((got.get("diag") or {}).get("proto_broken")),
          "diag=%r" % (got.get("diag"),))

print("[4] 白名单外的工具：拒派 + 记 broken + 正文干净")
for fn, why in WANT_BLOCKED.items():
    got = r.get(fn) or {}
    check("4.1 %s 不派发（%s）" % (fn, why), got.get("kind") == "text" and not (got.get("calls") or []),
          "kind=%r calls=%r" % (got.get("kind"), got.get("calls")))
    check("4.2 %s 记了 proto_broken" % fn, bool((got.get("diag") or {}).get("proto_broken")),
          "diag=%r" % (got.get("diag"),))

print()
if FAILED:
    print("FAILED %d:" % len(FAILED))
    for f in FAILED:
        print("  - " + f)
    sys.exit(1)
print("ALL OK")
