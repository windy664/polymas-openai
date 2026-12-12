#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/gen_env_inventory.py —— 导出 POLYMAS_* 读取点清单（波次 1 的地基）。

⭐ 为什么要有：旧清单 docs/env开关清单-2026-12-05.md 是 **Python 版**导出的
   （92 处读取 / 59 个变量），Python 网关已删 ⇒ 那份清单描述的已不是生产在跑的代码。
   波次 1 要把这 69 个变量收成一张带类型的表，前提是先有一份**跟着源码走**的清单。

本脚本只做**机械盘点**：变量名、读取点、读法（helper）、能看见的缺省值。
它**不判断**缺省值对不对 —— 那是判据（tools/test_env_inventory.py）与对拍的事。

用法：
    python3 tools/gen_env_inventory.py            # 写表
    python3 tools/gen_env_inventory.py --check    # 只校验表与源码是否漂移
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
OUT = ROOT / "tools/fixtures/env_inventory.json"

TOKEN_RE = re.compile(r'"(POLYMAS_[A-Z0-9_]+)"')

#: 读法识别：顺序有意义（先匹配更具体的）。capture 组是「能看见的缺省值」。
HELPERS = [
    (re.compile(r'envInt\(\s*env\s*,\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)'), "int"),
    (re.compile(r'envInt\(\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)'), "int"),
    (re.compile(r'pyIntStrict\(\s*envGet\(\s*env\s*,\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)\s*\)'), "int-strict"),
    (re.compile(r'envFloatStrict\(\s*envGet\(\s*env\s*,\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)\s*\)'), "float-strict"),
    (re.compile(r'envGet\(\s*env\s*,\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)'), "str"),
    (re.compile(r'envTruthy\(\s*"POLYMAS_[A-Z0-9_]+"\s*\)'), "truthy"),
    (re.compile(r'envNotFalsy\(\s*"POLYMAS_[A-Z0-9_]+"\s*(?:,\s*([^)]*))?\)'), "notfalsy"),
    (re.compile(r'rawEnv\(\s*"POLYMAS_[A-Z0-9_]+"\s*\)'), "raw"),
    (re.compile(r'(?:process\.)?env\[\s*"POLYMAS_[A-Z0-9_]+"\s*\]'), "direct"),
    (re.compile(r'=\s*"POLYMAS_[A-Z0-9_]+"\s*;?\s*$'), "decl"),
    # 启动期校验用的名字清单（main.ts 的 intKeys/floatKeys），既不是读也不是声明
    (re.compile(r'^"?[A-Z0-9_]+"?(,\s*"?[A-Z0-9_]+"?)*,?$'), "registry"),
    (re.compile(r'^(?:const|let)\s+\w+\s*=\s*\[.*\]\s*;?$'), "registry"),
]


def classify(line: str) -> tuple[str, str | None]:
    for rx, kind in HELPERS:
        m = rx.search(line)
        if m:
            default = None
            if m.groups():
                default = m.group(1).strip() if m.group(1) else None
            return kind, default
    return "other", None


def scan() -> dict:
    sites: dict[str, list[dict]] = {}
    for path in sorted(SRC.rglob("*.ts")):
        rel = str(path.relative_to(ROOT))
        for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            # 跳注释行：//…、块注释续行 *…、块注释开头 /*…
            if line.startswith("//") or line.startswith("*") or line.startswith("/*"):
                continue
            for name in TOKEN_RE.findall(raw):
                kind, default = classify(line)
                sites.setdefault(name, []).append(
                    {
                        "file": rel,
                        "line": lineno,
                        "kind": kind,
                        "default": default,
                        "code": line[:160],
                    }
                )

    vars_out = []
    for name in sorted(sites):
        ss = sites[name]
        kinds = sorted({s["kind"] for s in ss})
        vars_out.append(
            {
                "name": name,
                "kinds": kinds,
                # 「有没有真的被读」：decl 只是把名字登记成常量，间接读它的人不在本行
                "read_sites": sum(1 for s in ss if s["kind"] not in ("decl",)),
                "sites": ss,
            }
        )

    return {
        "meta": {
            "generated_by": "tools/gen_env_inventory.py",
            "count_vars": len(vars_out),
            "count_sites": sum(len(v["sites"]) for v in vars_out),
            "note": "机械盘点，不判断缺省值对错；缺省值以源码行里能看见的为准",
        },
        "vars": vars_out,
    }


def render(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> int:
    data = scan()
    text = render(data)
    if "--check" in sys.argv:
        if not OUT.exists():
            print(f"⛔ 清单不存在：{OUT}")
            return 1
        if OUT.read_text(encoding="utf-8") != text:
            print("⛔ 清单与源码漂移：重跑 python3 tools/gen_env_inventory.py")
            return 1
        print(f"OK 清单与源码一致（{data['meta']['count_vars']} 变量 / {data['meta']['count_sites']} 处）")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"写出 {OUT.relative_to(ROOT)}：{data['meta']['count_vars']} 变量 / {data['meta']['count_sites']} 处读取")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
