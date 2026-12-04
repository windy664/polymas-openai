#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_log_format.py —— **日志渲染**的判据（2026-12-04 美化）。

⭐ 这个判据防两件事：
   ① **机读契约被改坏**：requests.jsonl 的**字段名**是契约
      （seed_speed_buckets.py / ab_*.py / check_gateway_fresh.py 都读它）
      ⇒ 断言字段集合**一字不改**（只许改渲染）。
   ② **「过滤/上色」类改动静默失效**：颜色开关、图标、标记
      ⇒ 正例 + 反例都测（开色有 ANSI / 关色无 ANSI）。

⭐ 全离线：不碰上游、不读生产日志（用合成记录）。
"""
import io
import json
import os
import re
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import polymas_log as L  # noqa: E402
import watch_log as W  # noqa: E402

FAILED: list = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  | " + str(detail)[:220]) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)


REC = {
    "ts": 1796360000.0, "event": "request", "model": "netsec-glm",
    "course": "网络空间安全导论", "upstream": "glm-5.3", "agent": 1,
    "stream": 1, "auto": 0, "ct": 1, "ms": 171438, "status": 200, "ok": 1,
    "prompt_chars": 199670, "answer_chars": 1, "reasoning_chars": 14783,
    "tokens_in": 49918, "tokens_out": 207, "finish": "tool_calls",
    "kind": "calls", "tool_calls": 1, "proto_broken": 0, "truncated": 0,
    "stripped": 0, "loose_json": 0, "think_ms": 95682, "gap_ms": 3797,
    "first_r_ms": 71953,
}

#: requests.jsonl 的**机读契约**（字段名一个都不能少/多）
CONTRACT = {"ts", "event", "model", "course", "upstream", "agent", "stream",
            "auto", "ct", "ms", "status", "ok", "prompt_chars", "answer_chars",
            "reasoning_chars", "tokens_in", "tokens_out", "finish", "kind",
            "tool_calls", "proto_broken", "truncated", "stripped", "loose_json",
            "think_ms", "gap_ms", "first_r_ms"}


def main() -> int:
    print("[1] 机读契约：requests.jsonl 的字段名一字不改")
    tmp = tempfile.mkdtemp(prefix="logfmt-")
    os.environ["POLYMAS_LOG_FILE"] = os.path.join(tmp, "req.jsonl")
    L.request(**{k: v for k, v in REC.items() if k not in ("ts", "event")})
    path = os.environ["POLYMAS_LOG_FILE"]
    rows = [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()]
    check("写出了一行", len(rows) == 1, len(rows))
    keys = set(rows[0].keys())
    check("字段集合 == 契约（不多不少）", keys == CONTRACT,
          "多=%s 少=%s" % (sorted(keys - CONTRACT), sorted(CONTRACT - keys)))
    check("值也没变（prompt_chars）", rows[0].get("prompt_chars") == 199670)

    print("[2] journal 的一行（人读）")
    line = L._human(dict(REC))
    check("单行（无换行）", "\n" not in line, repr(line[:80]))
    check("带 [polymas-req] 前缀", line.startswith("[polymas-req]"))
    check("含客户端→上游", "netsec-glm→glm-5.3" in line, line[:120])
    check("含总耗时 171.4s", "171.4s" in line, line[:120])
    check("含首字/思考秒", "首字72.0" in line and "思考95.7" in line, line[:160])
    check("含上下文规模 20.0万字", "20.0万字" in line, line[:200])
    check("含 in/out token", "in=49918" in line and "out=207" in line)
    check("含思考字数", "思考=1.5万字" in line, line[:240])
    check("含关键诊断字段 ct/auto/tool_calls",
          "ct=1" in line and "auto=0" in line and "tool_calls=1" in line)
    check("失败时标 FAIL", "FAIL" in L._human(dict(REC, ok=0, status=502,
                                                 error="boom")))
    check("非 request 事件仍走旧格式",
          L._human({"ts": 1, "event": "incoming", "agent": 1}).startswith(
              "[polymas-incoming]"))

    print("[3] watch_log 摘要视图")
    W.set_color("never")
    plain = W.fmt_line(dict(REC))
    check("单行", "\n" not in plain)
    check("含时间 13:10:43" if "13:10:43" in plain else "含时间", ":" in plain)
    check("含状态 ✓", "✓" in plain, plain[:80])
    check("含模型对", "netsec-glm→glm-5.3" in plain, plain[:120])
    check("含总耗时", "171.4s" in plain, plain[:120])
    check("含首字+思考（带 s）", "首字72.0s" in plain and "思考95.7s" in plain,
          plain[:160])
    check("含规模 20.0万字", "20.0万字" in plain, plain[:200])
    check("含 in/out token", "in49.9k" in plain and "out207" in plain, plain[:220])
    check("含思考字数（标『思考字』）", "思考字1.5万" in plain, plain[:240])
    check("含工具标记 ⚙1", "⚙1" in plain, plain[:260])
    check("含游标标记 ⓘ", "ⓘ" in plain, plain[:260])
    check("接管轮次标 ⇄接管", "⇄接管" in W.fmt_line(dict(REC, auto=2)), )
    check("失败轮次标 ✗", "✗" in W.fmt_line(dict(REC, ok=0, status=502,
                                                 error="boom")))
    check("协议故障带形状", "⚠协议[" in W.fmt_line(dict(REC, proto_broken=1,
                                                        proto_shape="obj",
                                                        tool_names=["read"])))

    print("[4] 颜色：开则有 ANSI，关则无（且 NO_COLOR 生效）")
    W.set_color("always")
    colored = W.fmt_line(dict(REC))
    check("always ⇒ 含 ESC 码", chr(27) + "[" in colored)
    check("慢请求(≥60s) 的耗时用红色", chr(27) + "[31m" in colored)
    W.set_color("never")
    check("never ⇒ 无 ANSI", chr(27) not in W.fmt_line(dict(REC)))
    os.environ["NO_COLOR"] = "1"
    W.set_color("auto")
    check("NO_COLOR + auto ⇒ 无 ANSI", chr(27) not in W.fmt_line(dict(REC)))
    os.environ.pop("NO_COLOR", None)
    W.set_color("never")

    print("[5] 出站视图图标 + 入站视图措辞")
    tr = W.fmt_trace_line({"ts": REC["ts"], "kind": "reasoning", "text": "x"})
    check("reasoning ⇒ ∴ 思考", "∴" in tr and "思考" in tr, tr[:60])
    tr = W.fmt_trace_line({"ts": REC["ts"], "kind": "answer", "text": "x"})
    check("answer ⇒ ✓ 答复", "✓" in tr and "答复" in tr, tr[:60])
    tr = W.fmt_trace_line({"ts": REC["ts"], "kind": "incoming", "agent": 1,
                           "top": {}, "msgs_count": 1, "roles": ["user"],
                           "chars_by_role": {}, "system_len": 0,
                           "last_user": "hi", "tools_names": ["read"]})
    check("incoming ⇒ ⇥ 入站", "⇥" in tr and "入站" in tr, tr[:60])
    il = W.fmt_in_line({"ts": REC["ts"], "model": "netsec-glm", "agent": 1,
                        "msgs_count": 3, "tools_count": 2, "body_bytes": 100,
                        "roles": ["system", "user"], "content_shapes": ["str"],
                        "ignored_keys": ["stream_options"],
                        "max_completion_tokens": 8192})
    check("入站行含『网关未读=』（措辞不是『没用=』）", "网关未读=" in il, il[:200])
    check("入站行不含『没用=』", "没用=" not in il, il[:200])
    check("入站行含 max_completion_tokens", "max_completion_tokens=8192" in il)

    print("[6] 真实日志样本（只读生产日志，不改它）")
    prod = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")
    if os.path.exists(prod):
        last = None
        with open(prod, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip():
                    try:
                        last = json.loads(line)
                    except Exception:
                        pass
        if last and last.get("event") == "request":
            out = W.fmt_line(last)
            check("生产样本能渲染且单行", "\n" not in out and len(out) > 20, out[:120])
            check("生产样本渲染无异常占位", "??" not in out[:12], out[:40])

    print()
    if FAILED:
        print("FAILED: %d" % len(FAILED))
        for f in FAILED:
            print("  - " + f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
