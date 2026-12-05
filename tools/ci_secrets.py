#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ci_secrets.py —— 把本机凭证**值**写到 stdout（给 `gh secret set` 用）。

⚠️ 只在**管道**里用：
    python3 -u tools/ci_secrets.py POLYMAS_COOKIE | gh secret set POLYMAS_COOKIE
   **绝不**把值打印到终端 / 日志。

模式：
    --check   验活（必要时让 sidecar 用浏览器换发一次）；打印 OK / EXPIRED
    <KEY>     打印 POLYMAS_COOKIE / POLYMAS_TOKEN / POLYMAS_ZHSUID 之一的值
"""
from __future__ import annotations

import contextlib
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

KEYS = ("POLYMAS_COOKIE", "POLYMAS_TOKEN", "POLYMAS_ZHSUID")


def _load():
    import polymas_openai as P
    cfg = P.Config()
    # ⭐ 装载过程可能往 stdout 打印提示 ⇒ 全部改道 stderr，别污染管道里的值
    with contextlib.redirect_stdout(sys.stderr):
        cfg.load_credentials()
        cfg.validate()
    return P, cfg


def main() -> int:
    if len(sys.argv) != 2:
        sys.stderr.write("用法：ci_secrets.py {--check | %s}" % "|".join(KEYS) + chr(10))
        return 2
    arg = sys.argv[1]
    P, cfg = _load()

    if arg == "--check":
        ok = P.credentials_valid(cfg)
        if not ok:
            sys.stderr.write("凭证作废 ⇒ 让 sidecar 用浏览器换发一次（30~60 秒）" + chr(10))
            with contextlib.redirect_stdout(sys.stderr):
                try:
                    P.refresh_credentials(cfg)
                except Exception as e:  # noqa: BLE001
                    sys.stderr.write("换发失败：%s" % str(e)[:200] + chr(10))
            P, cfg = _load()
            ok = P.credentials_valid(cfg)
        sys.stdout.write("OK" if ok else "EXPIRED")
        return 0 if ok else 1

    if arg not in KEYS:
        sys.stderr.write("未知 key：%s" % arg + chr(10))
        return 2
    val = {"POLYMAS_COOKIE": cfg.cookie, "POLYMAS_TOKEN": cfg.token,
           "POLYMAS_ZHSUID": cfg.zhsuid}[arg]
    if not val:
        sys.stderr.write("值是空的：%s" % arg + chr(10))
        return 1
    sys.stdout.write(val)
    return 0


if __name__ == "__main__":
    sys.exit(main())
