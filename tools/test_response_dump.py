#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_response_dump.py —— 出站响应体按需转储（POLYMAS_DUMP_RESPONSE）

⭐ 为什么（ISS-001）：deepseek 问卷乱码判不了 A/B 分支，根因是日志不记
   「网关最终吐给客户端的字节」。本判据钉住这个开关的四条硬性质：
     ① 缺省关 ⇒ 一行都不写（生产行为逐字不变）
     ② 开 ⇒ 写一行，字段齐全、sha256/bytes 可对账
     ③ 非法 UTF-8 ⇒ utf8_valid=0 且 fffd>0（乱码的硬信号，不靠肉眼）
     ④ 转储失败**必须喊话**（纪律③），且不许把请求带崩

⭐ 判据纪律①：期望值**全部硬编码在本文件**，不引用 src/log/dump.ts 的任何常量。
⭐ 判据纪律⑧：每条断言先想清楚「改坏被测对象它会不会红」。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROBE = os.path.join(REPO, "tools", "ts_response_dump_probe.mjs")

# ── 硬编码期望（纪律①）──
WANT_OFF_ENABLED = False
WANT_OFF_WROTE = False
WANT_OFF_FILE_IS_NONE = True

WANT_ON_ENABLED = True
WANT_ON_WROTE = True
WANT_ON_LINES = 1
WANT_ON_KIND = "response_dump"
WANT_ON_TS = 1796630000.123
WANT_ON_STREAM = 0
WANT_ON_STATUS = 200
WANT_ON_MODEL = "deepseek-v4.1-flash"
WANT_ON_COURSE = "c1"
WANT_ON_CONTENT_TYPE = "application/json"
WANT_ON_BYTES = 26
WANT_ON_TRUNCATED = 0
WANT_ON_UTF8_VALID = 1
WANT_ON_FFFD = 0
WANT_ON_BODY_MARK = "测试答复"

WANT_BAD_UTF8_VALID = 0
WANT_BAD_FFFD_AT_LEAST = 1
WANT_BAD_STREAM = 1

WANT_BIG_TRUNCATED = 1
WANT_BIG_STORED_CHARS = 16
WANT_BIG_BYTES = 100

WANT_FAIL_WROTE = False
WANT_FAIL_SAID_COUNT = 1
WANT_FAIL_SAID_MARK = "转储失败"

WANT_DEC_GOOD_VALID = True
WANT_DEC_GOOD_TEXT = "中文"
WANT_DEC_BAD_VALID = False

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", str(PROBE)], capture_output=True, cwd=REPO, timeout=300)
    if proc.returncode != 0:
        check(False, "探针跑通", "stderr=%r" % (proc.stderr.decode("utf-8", "replace")[-500:],))
        print("❌ 响应体转储判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    got = json.loads(proc.stdout.decode("utf-8"))

    print("[D1] 缺省关 ⇒ 一行都不写（生产行为逐字不变）", flush=True)
    off = got.get("off") or {}
    check(off.get("enabled") is WANT_OFF_ENABLED, "off.enabled == False", "实际 %r" % (off.get("enabled"),))
    check(off.get("wrote") is WANT_OFF_WROTE, "off.wrote == False", "实际 %r" % (off.get("wrote"),))
    check((off.get("file") is None) is WANT_OFF_FILE_IS_NONE, "off 没写出文件", "实际 %r" % (off.get("file"),))

    print("[D2] 开 ⇒ 写一行，字段齐全可对账", flush=True)
    on = got.get("on") or {}
    rec = on.get("rec") or {}
    check(on.get("enabled") is WANT_ON_ENABLED, "on.enabled == True", "实际 %r" % (on.get("enabled"),))
    check(on.get("wrote") is WANT_ON_WROTE, "on.wrote == True", "实际 %r" % (on.get("wrote"),))
    check(on.get("lines") == WANT_ON_LINES, "on.lines == 1", "实际 %r" % (on.get("lines"),))
    check(rec.get("kind") == WANT_ON_KIND, "rec.kind == 'response_dump'", "实际 %r" % (rec.get("kind"),))
    check(abs(float(rec.get("ts", 0)) - WANT_ON_TS) < 1e-9, "rec.ts 保留三位小数", "实际 %r" % (rec.get("ts"),))
    check(rec.get("stream") == WANT_ON_STREAM, "rec.stream == 0", "实际 %r" % (rec.get("stream"),))
    check(rec.get("status") == WANT_ON_STATUS, "rec.status == 200", "实际 %r" % (rec.get("status"),))
    check(rec.get("model") == WANT_ON_MODEL, "rec.model 原样", "实际 %r" % (rec.get("model"),))
    check(rec.get("course") == WANT_ON_COURSE, "rec.course 原样", "实际 %r" % (rec.get("course"),))
    check(rec.get("content_type") == WANT_ON_CONTENT_TYPE, "rec.content_type 原样", "实际 %r" % (rec.get("content_type"),))
    check(rec.get("bytes") == WANT_ON_BYTES, "rec.bytes == 26", "实际 %r" % (rec.get("bytes"),))
    check(rec.get("truncated") == WANT_ON_TRUNCATED, "rec.truncated == 0", "实际 %r" % (rec.get("truncated"),))
    check(rec.get("utf8_valid") == WANT_ON_UTF8_VALID, "rec.utf8_valid == 1", "实际 %r" % (rec.get("utf8_valid"),))
    check(rec.get("fffd") == WANT_ON_FFFD, "rec.fffd == 0", "实际 %r" % (rec.get("fffd"),))
    check(WANT_ON_BODY_MARK in str(rec.get("body")), "rec.body 含原文中文（没被转义坏）")
    check(len(str(rec.get("sha256_16") or "")) == 16, "rec.sha256_16 是 16 位十六进制", "实际 %r" % (rec.get("sha256_16"),))

    print("[D3] 非法 UTF-8 ⇒ utf8_valid=0 且 fffd>0（乱码硬信号）", flush=True)
    bad = (got.get("bad") or {}).get("rec") or {}
    check(bad.get("utf8_valid") == WANT_BAD_UTF8_VALID, "bad.utf8_valid == 0", "实际 %r" % (bad.get("utf8_valid"),))
    check(int(bad.get("fffd") or 0) >= WANT_BAD_FFFD_AT_LEAST, "bad.fffd >= 1", "实际 %r" % (bad.get("fffd"),))
    check(bad.get("stream") == WANT_BAD_STREAM, "bad.stream == 1", "实际 %r" % (bad.get("stream"),))

    print("[D4] 超长 ⇒ truncated=1 且只存 MAX_BYTES", flush=True)
    big = (got.get("big") or {}).get("rec") or {}
    check(big.get("truncated") == WANT_BIG_TRUNCATED, "big.truncated == 1", "实际 %r" % (big.get("truncated"),))
    check(big.get("stored_chars") == WANT_BIG_STORED_CHARS, "big.stored_chars == 16", "实际 %r" % (big.get("stored_chars"),))
    check(big.get("bytes") == WANT_BIG_BYTES, "big.bytes 记原始长度 100", "实际 %r" % (big.get("bytes"),))

    print("[D5] 转储失败必须喊话（纪律③），且不许抛", flush=True)
    fail = got.get("fail") or {}
    check(fail.get("wrote") is WANT_FAIL_WROTE, "fail.wrote == False", "实际 %r" % (fail.get("wrote"),))
    said = fail.get("said") or []
    check(len(said) == WANT_FAIL_SAID_COUNT, "fail 喊了一句", "实际 %r" % (said,))
    check(WANT_FAIL_SAID_MARK in " ".join(str(x) for x in said), "喊话内容含「转储失败」")

    print("[D6] 严格解码口径", flush=True)
    dec = got.get("dec") or {}
    good = dec.get("good") or {}
    bad2 = dec.get("bad") or {}
    check(good.get("valid") is WANT_DEC_GOOD_VALID, "dec.good.valid == True", "实际 %r" % (good.get("valid"),))
    check(good.get("text") == WANT_DEC_GOOD_TEXT, "dec.good.text == 中文", "实际 %r" % (good.get("text"),))
    check(bad2.get("valid") is WANT_DEC_BAD_VALID, "dec.bad.valid == False", "实际 %r" % (bad2.get("valid"),))

    print()
    if fails:
        print("❌ 响应体转储判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 响应体转储判据全过（%d 项）" % 26)
    return 0


if __name__ == "__main__":
    sys.exit(main())
