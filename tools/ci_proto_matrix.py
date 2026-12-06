#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ci_proto_matrix.py —— **各模型协议转换冒烟**（真上游 · 每模型一条会话 · 设门槛）

⭐ 为什么单独立这道工序（2026-12-07 用户拍板）：
   离线判据只能验「解析器认不认得各家原生信封」，验不了「这家模型听不听话」。
   2026-12-07 上线了协议「看模型下菜」（提示词按家族教它自己的原生信封），
   ⇒ 必须有一道真上游闸门，逐个模型确认：教的信封 → 模型照做 → 网关派发成 tool_calls。
   （tools/ci_smoke.py --matrix 是「只报告不设门槛」，管不了这件事。）

⚠️ 每个模型一条会话（课代表账号里**删不掉**）⇒ 必须 POLYMAS_LIVE=1 放行。
   · push 只跑 5 个家族代表（deepseek / kimi / glm / qwen / doubao）；
   · 每晚 cron 与手动跑该课全部模型。

⭐ 判据纪律：
   · 期望值**全部硬编码在本文件**（纪律①），不引用被测模块的常量表；
   · 「网关实际教了哪一家」从**网关自己写的 requests.jsonl** 读回来对账
     （不是从我们发出去的请求里读）⇒ 能抓到「偷偷教了别的家族 / 退化回 <tool>」；
   · 任何降级 / 超时 / 未登记的模型都写进报告，不许静默（纪律③）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

# ⭐ 复用 ci_smoke：模块级就把 speed/log/reqlog/trace **隔离**到 CI_SMOKE_OUT
#   （纪律②：绝不碰生产设备会写的文件），并拿到 discover / start_gateway_retry / chat / log_rows。
import ci_smoke as S  # noqa: E402

# ── ⭐ 硬编码期望（纪律①）──
PROBE_TOOL = {
    "type": "function",
    "function": {
        "name": "probe_tool",
        "description": "探针工具：必须调用它来完成本次任务",
        "parameters": {
            "type": "object",
            "properties": {"message": {"type": "string"}},
            "required": ["message"],
        },
    },
}
PROBE_PROMPT = "请立刻调用工具 probe_tool，参数 message 填 hello。不要写任何解释。"
WANT_STATUS = 200
WANT_FINISH = "tool_calls"
WANT_TOOL = "probe_tool"
WANT_ARG_KEY = "message"
WANT_ARG_VAL = "hello"

#: ⭐ 每个模型**应该**被教哪一家的原生信封（None = 没官方依据，仍教 <tool name="…">）
#:   依据见 src/prompt/family.ts 头部；新增模型**必须**在这里登记，否则本判据直接红。
EXPECT_FAMILY = {
    "deepseek-v4.1-flash": "deepseek",
    "kimi-k3.1-pro": "kimi",
    "glm-5.2": "glm",
    "glm-5.3": "glm",
    "glm-5.3-flash": "glm",
    "qwen3.8-max": "qwen",
    "qwen3.8-flash": "qwen",
    # ⛔ 没官方源 ⇒ 必须仍是 <tool>
    "qwen3.7-max": None,
    "qwen3.7-flash": None,
    "Doubao-Seed-2.1-pro": None,
    "Doubao-Seed-2.1-turbo": None,
    "Doubao-Seed-2.0-pro": None,
    "Doubao-Seed-2.0-mini": None,
    "Doubao-Seed-2.0-lite": None,
    "doubao-seed-evolving": None,
}

#: push 时默认只跑这 5 个（每个家族一个代表）
PUSH_DEFAULT_MODELS = [
    "deepseek-v4.1-flash", "kimi-k3.1-pro", "glm-5.3",
    "qwen3.8-max", "Doubao-Seed-2.1-pro",
]

ROWS: list[dict] = []
NOTES: list[str] = []


def note(msg: str) -> None:
    NOTES.append(msg)
    print("  ⚠️ " + msg, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("CI_PROTO_PORT", "8404")))
    ap.add_argument("--course", default=os.environ.get("CI_PROTO_COURSE", ""))
    ap.add_argument("--models", default=os.environ.get("CI_PROTO_MODELS", ""),
                    help="逗号分隔；留空 = 该课全部模型")
    ap.add_argument("--with-stream", action="store_true",
                    help="每个模型再打一条流式（多留一条会话；默认关）")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    S.require_live("http://127.0.0.1:%d" % args.port,
                   "各模型协议转换冒烟（每个模型一条删不掉的会话）")

    print("[1] 选课（只读目录接口，不建会话）", flush=True)
    try:
        course, _model, seen, codes = S.discover(args.course, S.WANT_MODEL)
    except S.AuthExpired as e:
        print("::error title=凭证过期（不是代码坏了）::%s" % e)
        return 2
    print("  课程池：%r" % (seen,), flush=True)
    print("  ✅ 课程：%s" % course, flush=True)

    only = [x.strip() for x in args.models.split(",") if x.strip()]
    todo = [c for c in codes if c] if not only else [c for c in only if c in codes]
    for m in only:
        if m not in codes:
            note("指定的模型 %s 不在「%s」的清单里 ⇒ 跳过（清单：%s）"
                 % (m, course, ",".join(codes)))
    if not todo:
        print("❌ 没有可跑的模型（codes=%r only=%r）" % (codes, only))
        return 1
    print("  本轮跑 %d 个模型：%s" % (len(todo), ",".join(todo)), flush=True)

    print("[2] 起隔离网关（端口 %d，绝不用生产 8402）" % args.port, flush=True)
    proc, base, err = S.start_gateway_retry(args.port, course, "ts")
    if err:
        tail = ""
        try:
            with open(os.path.join(S.OUT, "gw.log"), encoding="utf-8") as f:
                tail = f.read()[-1500:]
        except OSError:
            pass
        print("❌ " + err + chr(10) + tail, flush=True)
        return 1
    print("  ✅ 网关已起：%s" % base, flush=True)

    try:
        print("[3] 逐模型验「教的信封 → 模型照做 → 派发成 tool_calls」", flush=True)
        for m in todo:
            mf = "polymas/%s/%s" % (course, m)
            before = len(S.log_rows())
            r = S.chat(base, mf, [{"role": "user", "content": PROBE_PROMPT}],
                       tools=[PROBE_TOOL], stream=False, timeout=args.timeout)
            arg_raw = (r.get("tool_args") or {}).get(WANT_TOOL, "")
            try:
                ad = json.loads(arg_raw) if arg_raw else {}
            except ValueError:
                ad = {}
            if not isinstance(ad, dict):
                ad = {}
            ok_status = r.get("status") == WANT_STATUS
            ok_finish = r.get("finish") == WANT_FINISH
            ok_tool = r.get("tool_names") == [WANT_TOOL]
            ok_arg = ad.get(WANT_ARG_KEY) == WANT_ARG_VAL

            # ⭐ 从**网关自己写的日志**对账（不是从我们发的请求里读）
            log = None
            for row in S.log_rows()[before:]:
                if row.get("upstream") == m:
                    log = row
            got_family = (log or {}).get("proto_family")
            exp_family = EXPECT_FAMILY.get(m, "__unregistered__")
            ok_family = exp_family != "__unregistered__" and got_family == exp_family
            ok_broken = not (log or {}).get("proto_broken")
            ok_log = log is not None

            row = {
                "model": m,
                "ok": bool(ok_status and ok_finish and ok_tool and ok_arg
                           and ok_family and ok_broken and ok_log),
                "status": r.get("status"),
                "finish": r.get("finish"),
                "tools": r.get("tool_names"),
                "args": arg_raw[:200],
                "error": (r.get("error") or "")[:200],
                "expect_family": exp_family,
                "got_family": got_family,
                "native_family": (log or {}).get("native_family"),
                "proto_broken": (log or {}).get("proto_broken"),
                "proto_shape": (log or {}).get("proto_shape"),
                "sec": r.get("sec"),
            }
            if args.with_stream:
                rs = S.chat(base, mf, [{"role": "user", "content": PROBE_PROMPT}],
                            tools=[PROBE_TOOL], stream=True, timeout=args.timeout)
                row["stream_ok"] = bool(rs.get("ok") and rs.get("done")
                                       and rs.get("tool_names") == [WANT_TOOL])
                row["stream_sec"] = rs.get("sec")
            ROWS.append(row)
            print("  %s %-26s status=%s finish=%s tools=%r family=%r(期望 %r) %.1fs"
                  % ("✅" if row["ok"] else "❌", m, row["status"], row["finish"],
                     row["tools"], row["got_family"], row["expect_family"],
                     row["sec"] or 0.0), flush=True)
            if not row["ok"]:
                print("      细节：args=%r err=%r broken=%r shape=%r"
                      % (row["args"], row["error"], row["proto_broken"],
                         row["proto_shape"]), flush=True)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    bad = [r for r in ROWS if not r["ok"]]
    with open(os.path.join(S.OUT, "proto_matrix.json"), "w", encoding="utf-8") as f:
        json.dump({"course": course, "rows": ROWS, "notes": NOTES,
                   "ts": time.time()}, f, ensure_ascii=False, indent=2)
    md = ["### 各模型协议转换冒烟（%s）" % course, "",
          "| 模型 | 结论 | 状态 | finish | 工具 | 教的家族（实际 / 期望） | 用时 |",
          "|---|---|---|---|---|---|---|"]
    for r in ROWS:
        md.append("| %s | %s | %s | %s | %s | %r / %r | %.1fs |" % (
            r["model"], "✅" if r["ok"] else "❌", r["status"], r["finish"],
            ",".join(r["tools"] or []) or "(无)", r["got_family"],
            r["expect_family"], r["sec"] or 0.0))
    if NOTES:
        md += ["", "**降级/提示：**"] + ["- " + n for n in NOTES]
    with open(os.path.join(S.OUT, "proto_matrix.md"), "w", encoding="utf-8") as f:
        f.write(chr(10).join(md) + chr(10))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("## 各模型协议转换冒烟" + chr(10) + chr(10)
                    + "**结论：%s**（%d / %d 通过）" % (
                        "✅ 通过" if not bad else "❌ 未通过",
                        len(ROWS) - len(bad), len(ROWS)) + chr(10) + chr(10)
                    + chr(10).join(md) + chr(10))

    print()
    print("=== 协议转换冒烟：通过 %d / %d ===" % (len(ROWS) - len(bad), len(ROWS)))
    if bad:
        print("❌ 未通过：%s" % "、".join(r["model"] for r in bad))
        return 1
    return 0


if __name__ == "__main__":
    try:
        _rc = main()
    except SystemExit:
        raise
    except Exception as _e:  # noqa: BLE001
        print("💥 判据崩了：%s: %s" % (type(_e).__name__, str(_e)[:400]))
        sys.exit(3)
    sys.exit(_rc)
