#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_smoke_tier.py —— 自检：**ci_smoke.py 的 fast 层「能红」且不会假绿**。

⭐⭐ 为什么要有这个（纪律⑧：每写一条判据，先确认它能红）：

  2026-12-06 给 tools/ci_smoke.py 加了 `--tier=fast|full`，让**每次 push** 都能跑一层
  真上游冒烟（fast：只验机械判据，不跑 opencode / 不跑顾问）。
  但「跳过 opencode 和顾问」本身就是一个**会假绿/假红的方向**：
    · 假红：跳过项被记成 0 分 ⇒ oc_total>0 而 oc_points=0 ⇒ 明明没测却判红；
    · 假绿：跳过项把阈值稀释掉 ⇒ 机械判据全挂也能过。

  ⇒ 这个自检用**本地桩网关**（不打上游、不碰 8402、不读凭证）把 fast 层跑四遍，
    期望值**全部硬编码在本文件**（纪律①：不引用被测模块的任何常量表）：

    | 场景                      | 期望退出码 | 期望 report                     |
    |---------------------------|-----------|---------------------------------|
    | 1 好桩 + fast             | 0         | tier=fast, score=90, total=90, oc_total=0 |
    | 2 坏桩（502）+ fast       | 1         | 硬门槛 A1/A2 没过                |
    | 3 好桩 + 日志写错课程     | 1         | 硬门槛 H 没过                    |
    | 4 --tier 拼错（fasst）    | 2         | argparse 直接拒绝（不许静默跑成 full）|

  ⚠️ 场景 1 的 score/total/oc_total 是**硬编码期望**：fast 层满分 = A1 15 + A2 15 + A3 10
     + A4 20 + A5 5 + A6 15 + A7 5 + A8 5 = 90，H 权重 0。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── ⭐ 硬编码期望（纪律①：不引用被测对象的常量表）──
WANT_TIER = "fast"
WANT_SCORE = 90
WANT_TOTAL = 90
WANT_OC_TOTAL = 0
WANT_HARD_FAILED_SCENARIO2 = ("A1 非流式拿到正文", "A2 流式拿到正文")
WANT_HARD_FAILED_SCENARIO3 = "H 日志对账（课/模型）"
#: 坏桩（502）的得分：A1/A2/A3/A4/A5/A6/A8 全挂，只有 A7「无协议外壳泄漏」拿 5 分
WANT_SCORE_BAD = 5
COURSE = "自检课程"
MODEL = "自检模型"

LONG_TEXT = "二分查找是一种在有序数组里每次砍掉一半的查找算法，时间复杂度是 O(log n)。"
SHORT_TEXT = "已完成"
TOOL_ANSWER = "# polymas-openai"
TOOL_NAME = "read"
TOOL_ARGS = '{"filePath": "README.md"}'


class Stub(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    #: ⭐ 每个场景显式塞进来的 env（**不能读父进程 os.environ**——
    #:   2026-12-06 首跑就踩了这个：桩一直跑在 good 模式，
    #:   「坏桩必须红」那条判据是因为**别的原因**红的 ⇒ 假通过。）
    ENV: dict = {}

    def log_message(self, fmt, *a):  # 静音
        pass

    def _append_log(self, course, model):
        # ⭐ ci_smoke.py 导入时会**无条件覆盖** POLYMAS_LOG_FILE = OUT/requests.jsonl
        #   （requests_in.jsonl 是**入站摘要日志**，不是 H 对账读的那份）
        #   ⇒ 桩必须写它实际会读的那个路径，不是我们传进 env 的那个。
        out = self.ENV.get("CI_SMOKE_OUT")
        if not out:
            return
        path = os.path.join(out, "requests.jsonl")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"status": 200, "course": course,
                                "upstream": model}, ensure_ascii=False) + "\n")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            payload = {}

        bad = self.ENV.get("STUB_MODE") == "bad"
        course = self.ENV.get("STUB_COURSE") or COURSE
        model = self.ENV.get("STUB_MODEL") or MODEL
        if self.ENV.get("STUB_BADLOG") == "1":
            course = "写错的课程"
        self._append_log(course, model)

        if bad:
            body = json.dumps({"error": {"message": "stub 故意 502"}}).encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        msgs = payload.get("messages") or []
        last = ""
        if msgs:
            last = str(msgs[-1].get("content") or "")
        has_tools = bool(payload.get("tools"))
        has_tool_msg = any(m.get("role") == "tool" for m in msgs)
        want_tool = has_tools and not has_tool_msg
        if want_tool:
            text = ""
        elif has_tool_msg:
            text = TOOL_ANSWER
        elif SHORT_TEXT in last:
            text = SHORT_TEXT
        else:
            text = LONG_TEXT

        stream = bool(payload.get("stream"))
        if not stream:
            msg = {"role": "assistant", "content": text}
            if want_tool:
                msg["tool_calls"] = [{"id": "call_1", "type": "function",
                                      "function": {"name": TOOL_NAME,
                                                   "arguments": TOOL_ARGS}}]
            obj = {"id": "x", "object": "chat.completion", "model": model,
                   "choices": [{"index": 0, "message": msg,
                                "finish_reason": "stop"}]}
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        frames = []
        if want_tool:
            frames.append({"choices": [{"index": 0, "delta": {
                "tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                "function": {"name": TOOL_NAME,
                                             "arguments": TOOL_ARGS}}]}}]})
        else:
            frames.append({"choices": [{"index": 0,
                                        "delta": {"content": text}}]})
        frames.append({"choices": [{"index": 0, "delta": {},
                                    "finish_reason": "stop"}]})
        out = ""
        for fr in frames:
            out += "data: " + json.dumps(fr, ensure_ascii=False) + "\n\n"
        out += "data: [DONE]\n\n"
        body = out.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def run_case(name, tier, mode="good", badlog=False, timeout=180, cli_tier=True):
    """⇒ (退出码, report dict 或 None, 耗时秒, stderr 尾巴)

    cli_tier=False ⇒ **只靠 env `CI_SMOKE_TIER`** 传层（CI 就是这么传的）
    ⇒ env 这条路径自己必须有判据，否则「env 被忽略」会是等价变异。
    """
    port = free_port()
    tmp = tempfile.mkdtemp(prefix="smoke-tier-")
    env = dict(os.environ)
    env["POLYMAS_LIVE"] = "1"
    env["CI_SMOKE_OUT"] = tmp
    env["POLYMAS_LOG_FILE"] = os.path.join(tmp, "requests.jsonl")
    env["GITHUB_STEP_SUMMARY"] = os.path.join(tmp, "summary.md")
    env["STUB_MODE"] = mode
    env["STUB_COURSE"] = COURSE
    env["STUB_MODEL"] = MODEL
    env["STUB_BADLOG"] = "1" if badlog else "0"
    env["CI_SMOKE_TIER"] = tier
    Stub.ENV = env
    srv = ThreadingHTTPServer(("127.0.0.1", port), Stub)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = "http://127.0.0.1:%d" % port
    cmd = [sys.executable, "-u", os.path.join(REPO, "tools", "ci_smoke.py"),
           "--base-url", base, "--course", COURSE, "--model", MODEL]
    if cli_tier:
        cmd += ["--tier", tier]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True,
                           timeout=timeout, env=env)
        code = r.returncode
        err = (r.stderr or "")[-400:]
    except subprocess.TimeoutExpired:
        code, err = -1, "超时"
    sec = round(time.time() - t0, 1)
    srv.shutdown()
    srv.server_close()
    rep = None
    rp = os.path.join(tmp, "report.json")
    if os.path.exists(rp):
        with open(rp, encoding="utf-8") as f:
            rep = json.load(f)
    shutil.rmtree(tmp, ignore_errors=True)
    return code, rep, sec, err


def main() -> int:
    fails = []

    def check(ok, label, detail=""):
        print("  %s %s%s" % ("✅" if ok else "❌", label,
                             ("  —— " + detail) if detail else ""), flush=True)
        if not ok:
            fails.append(label)

    print("[1] 好桩 + fast：必须绿，且满分/满分、opencode 层不参与计分", flush=True)
    c1, r1, s1, e1 = run_case("good", WANT_TIER)
    check(c1 == 0, "退出码 == 0", "实际 %s（%s）" % (c1, e1))
    check(r1 is not None, "report.json 落盘")
    if r1:
        check(r1.get("tier") == WANT_TIER, "tier == %s" % WANT_TIER,
              "实际 %r" % (r1.get("tier"),))
        check(r1.get("score") == WANT_SCORE, "score == %d" % WANT_SCORE,
              "实际 %r" % (r1.get("score"),))
        check(r1.get("total") == WANT_TOTAL, "total == %d" % WANT_TOTAL,
              "实际 %r" % (r1.get("total"),))
        check(r1.get("oc_total") == WANT_OC_TOTAL, "oc_total == %d（跳过项不许进分母）"
              % WANT_OC_TOTAL, "实际 %r" % (r1.get("oc_total"),))
        check(not r1.get("hard_failed"), "硬门槛全过",
              "实际 %r" % (r1.get("hard_failed"),))
        # ⭐ 防假绿：任何一条判据没满分都要看得见
        zero = [c["name"] for c in (r1.get("checks") or [])
                if c["weight"] and c.get("points", 0) != c["weight"]]
        check(not zero, "每条计分判据都拿满", "没拿满：%r" % (zero,))
    check(s1 < 90, "fast 层耗时 < 90s（没偷偷去装/跑 opencode）", "实际 %ss" % s1)

    print("[2] 坏桩（502）+ fast：必须红，且红在 A1/A2 硬门槛", flush=True)
    c2, r2, s2, e2 = run_case("bad", WANT_TIER, mode="bad")
    check(c2 != 0, "退出码 != 0", "实际 %s（%s）" % (c2, e2))
    if r2:
        hard = tuple(r2.get("hard_failed") or ())
        # ⭐ 不只看「含不含」，还要看**只含这些** —— 否则「红在别处」也会算通过
        check(set(hard) == set(WANT_HARD_FAILED_SCENARIO2),
              "硬门槛恰好是 %s（不许红在别处）" % (WANT_HARD_FAILED_SCENARIO2,),
              "实际 %r" % (hard,))
        # ⭐ 坏桩仍拿 5 分是**对的**：那 5 分是 A7「无协议外壳泄漏」——
        #   502 时正文为空，确实没有 {"action / ``` 泄漏。期望值按实测行为硬编码，
        #   不改被测判据的语义（硬门槛 A1/A2 已经保证它红）。
        check(r2.get("score") == WANT_SCORE_BAD,
              "score == %d（只可能是 A7 无泄漏那 5 分）" % WANT_SCORE_BAD,
              "实际 %r" % (r2.get("score"),))

    print("[3] 好桩 + 日志写错课程：必须红在 H 对账（判据打在网关自己写的日志上）", flush=True)
    c3, r3, s3, e3 = run_case("badlog", WANT_TIER, badlog=True)
    check(c3 != 0, "退出码 != 0", "实际 %s（%s）" % (c3, e3))
    if r3:
        hard = tuple(r3.get("hard_failed") or ())
        check(set(hard) == {WANT_HARD_FAILED_SCENARIO3},
              "硬门槛恰好是 %s（不许红在别处）" % WANT_HARD_FAILED_SCENARIO3,
              "实际 %r" % (hard,))
        check(r3.get("score") == WANT_SCORE,
              "score == %d（只有 H 该挂，机械判据照样满分）" % WANT_SCORE,
              "实际 %r" % (r3.get("score"),))

    print("[4] --tier 拼错：必须被 argparse 直接拒（不许静默跑成 full 烧 40 分钟）", flush=True)
    c4, r4, s4, e4 = run_case("typo", "fasst", timeout=60)
    check(c4 == 2, "退出码 == 2", "实际 %s（%s）" % (c4, e4))

    print("[5] 好桩 + 只靠 env CI_SMOKE_TIER（CI 的真实传法）：必须仍是 fast 且绿", flush=True)
    c5, r5, s5, e5 = run_case("envtier", WANT_TIER, cli_tier=False)
    check(c5 == 0, "退出码 == 0", "实际 %s（%s）" % (c5, e5))
    if r5:
        check(r5.get("tier") == WANT_TIER, "tier == %s" % WANT_TIER,
              "实际 %r" % (r5.get("tier"),))
        check(r5.get("score") == WANT_SCORE, "score == %d" % WANT_SCORE,
              "实际 %r" % (r5.get("score"),))

    print()
    if fails:
        print("❌ 自检失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ fast 层判据自检通过（5 个场景，能红也能绿）")
    return 0


if __name__ == "__main__":
    # ⭐ 崩了要能被变异器认出来（退出码 3 + 明确标记行）⇒ 不许把「崩溃」当成「判据红了」
    try:
        _rc = main()
    except Exception as _e:  # noqa: BLE001
        print("💥 自检崩了：%s: %s" % (type(_e).__name__, str(_e)[:300]))
        sys.exit(3)
    sys.exit(_rc)
