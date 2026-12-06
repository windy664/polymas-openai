#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_smoke_gw_retry.py —— 自检：网关启动重试「该重试才重试、每次都留痕」。

⭐⭐ 为什么要有这个（2026-12-06 用户拍板加的改动）：
   run 47652990639 实测 —— 预热时上游 socket hang up，网关启动失败 ⇒ 整轮 full 白烧
   （几十条删不掉的上游会话），而代码一点问题都没有。⇒ 给冒烟的网关启动加了有限次重试。

⚠️ 这是**判据语义改动**：原来「上游抖一下就红」，现在「重试后还不行才红」。
   所以必须有判据钉住它，否则两个方向都会出事：
     · 假绿：重试次数无限 / 什么都重试 ⇒ 真坏也被磨成「等很久然后绿」；
     · 假红/静默：重试不留痕 ⇒ 看报告的人不知道发生过什么。

⭐ 纪律：
   · 期望值全部硬编码（纪律1：不引用被测对象的常量表）；
   · 不打上游、不碰 8402、不读凭证；ci_smoke 导入时会改写 4 个 env
     ⇒ 先把 CI_SMOKE_OUT 指到临时目录再导入（纪律2）；
   · 崩了 exit 3 + 明确标记（纪律3：不许把崩溃静默成通过）。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CI_SMOKE = os.path.join(REPO, "tools", "ci_smoke.py")

# ── ⭐ 硬编码期望（纪律1）──
WANT_CALLS_OK = 3             # 瞬时失败 2 次后成功 ⇒ 一共起 3 次
WANT_CALLS_ALWAYS_BAD = 3     # 一直瞬时失败 ⇒ 最多 3 次
WANT_CALLS_NON_TRANSIENT = 1  # 非瞬时错误 ⇒ 一次都不重试
WANT_ERR_RETRY_SUFFIX = "已重试 2 次，均为瞬时网络错误"
WANT_ERR_RAW = "网关进程退出 code=1"
TRANSIENT_LOG = "Error: socket hang up" + chr(10) + "    at TLSSocket.socketOnEnd"
NON_TRANSIENT_LOG = "Error: 课程不存在（配置错，重试也没用）"
BASE = "http://127.0.0.1:8403"
ISOLATED_KEYS = ("POLYMAS_SPEED_FILE", "POLYMAS_LOG_FILE",
                 "POLYMAS_REQLOG_FILE", "POLYMAS_TRACE_DIR")


class FakeProc:
    """够用的进程桩：start_gateway_retry 只会 poll / terminate / wait / kill。"""

    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


def load_ci_smoke():
    spec = importlib.util.spec_from_file_location("ci_smoke_under_test", CI_SMOKE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_fake(mod, results):
    """⇒ (fake_start_gateway, 调用记录)。每次调用按序取一项 (err, gw.log 内容)。"""
    calls = []

    def fake(port, course, gateway="ts"):
        i = len(calls)
        err, log_text = results[min(i, len(results) - 1)]
        calls.append(err)
        with open(os.path.join(mod.OUT, "gw.log"), "w", encoding="utf-8") as f:
            f.write(log_text)
        return FakeProc(), BASE, err

    return fake, calls


def main() -> int:
    fails = []

    def check(ok, label, detail=""):
        print("  %s %s%s" % ("✅" if ok else "❌", label,
                             ("  —— " + detail) if detail else ""), flush=True)
        if not ok:
            fails.append(label)

    tmp = tempfile.mkdtemp(prefix="smoke-gwretry-")
    saved = {k: os.environ.get(k) for k in ISOLATED_KEYS}
    saved_out = os.environ.get("CI_SMOKE_OUT")
    try:
        os.environ["CI_SMOKE_OUT"] = tmp
        os.environ.pop("POLYMAS_LIVE", None)   # 不放行真上游
        mod = load_ci_smoke()
        for k in ISOLATED_KEYS:
            v = os.environ.get(k, "")
            check(v.startswith(tmp), "%s 落在临时目录（不碰生产文件）" % k,
                  "实际 %r" % (v,))

        # ── 场景 1：瞬时失败 2 次后成功 ──
        print("[1] 瞬时抖动 2 次后成功：必须起 3 次、返回无错、留痕", flush=True)
        del mod.NOTES[:]
        fake1, calls = make_fake(mod, [
            (WANT_ERR_RAW, TRANSIENT_LOG),
            (WANT_ERR_RAW, TRANSIENT_LOG),
            ("", ""),
        ])
        mod.start_gateway = fake1
        _p, _base, err = mod.start_gateway_retry(8403, "自检课程", "ts",
                                                 attempts=3, wait=0)
        check(err == "", "返回无错误", "实际 %r" % (err,))
        check(len(calls) == WANT_CALLS_OK, "一共起了 %d 次" % WANT_CALLS_OK,
              "实际 %d" % len(calls))
        check(any("重试 2 次后成功" in n for n in mod.NOTES),
              "报告里记了「重试 2 次后成功」", "实际 %r" % (mod.NOTES,))
        check(os.path.exists(os.path.join(mod.OUT, "gw.attempt1.log"))
              and os.path.exists(os.path.join(mod.OUT, "gw.attempt2.log")),
              "两次失败的 gw.log 都留档（gw.attempt1/2.log）")

        # ── 场景 2：一直瞬时失败 ──
        print("[2] 一直瞬时失败：最多 3 次，错误串要写明重试了几次", flush=True)
        del mod.NOTES[:]
        fake2, calls2 = make_fake(mod, [(WANT_ERR_RAW, TRANSIENT_LOG)])
        mod.start_gateway = fake2
        _p, _base, err2 = mod.start_gateway_retry(8403, "自检课程", "ts",
                                                  attempts=3, wait=0)
        check(len(calls2) == WANT_CALLS_ALWAYS_BAD,
              "一共起了 %d 次（不许无限重试）" % WANT_CALLS_ALWAYS_BAD,
              "实际 %d" % len(calls2))
        check(WANT_ERR_RETRY_SUFFIX in err2,
              "错误串含「%s」" % WANT_ERR_RETRY_SUFFIX, "实际 %r" % (err2,))

        # ── 场景 3：非瞬时错误 ⇒ 一次都不重试 ──
        print("[3] 非瞬时错误（配置/代码错）：必须立刻失败，不重试", flush=True)
        del mod.NOTES[:]
        fake3, calls3 = make_fake(mod, [(WANT_ERR_RAW, NON_TRANSIENT_LOG)])
        mod.start_gateway = fake3
        _p, _base, err3 = mod.start_gateway_retry(8403, "自检课程", "ts",
                                                  attempts=3, wait=0)
        check(len(calls3) == WANT_CALLS_NON_TRANSIENT,
              "只起了 %d 次（不许把真错也重试 3 遍）" % WANT_CALLS_NON_TRANSIENT,
              "实际 %d" % len(calls3))
        check(err3 == WANT_ERR_RAW, "错误串原样返回（不加「已重试」）",
              "实际 %r" % (err3,))
        check(any("不重试" in n for n in mod.NOTES),
              "报告里记了「不重试」", "实际 %r" % (mod.NOTES,))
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
    print("✅ 网关启动重试自检通过（该重试才重试、每次都留痕）")
    return 0


if __name__ == "__main__":
    # ⭐ 崩了要能被变异器认出来（退出码 3 + 明确标记行）⇒ 不许把「崩溃」当成「判据红了」
    try:
        _rc = main()
    except Exception as _e:  # noqa: BLE001
        print("💥 自检崩了：%s: %s" % (type(_e).__name__, str(_e)[:300]))
        sys.exit(3)
    sys.exit(_rc)
