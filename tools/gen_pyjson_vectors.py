#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/gen_pyjson_vectors.py —— 用 **CPython 自己**生成 Python-JSON 语义的期望表。

⭐ 为什么用 Python 生成：Rust 侧要复刻的语义**就是** Python 的 json / str 行为
   ⇒ 最权威的期望来源是 CPython 本身（不是 TS 实现，更不是 Rust 实现自产自销）。
   本脚本不读 src/ 下任何代码，只调标准库 json 与内建 str 方法。

用法：
    python3 tools/gen_pyjson_vectors.py            # 写表
    python3 tools/gen_pyjson_vectors.py --check    # 校验表与生成器是否漂移
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tools/fixtures/pyjson_vectors.json"

#: json.loads 用例：合法与非法各一半（非法的那一半才是「救非法 JSON」的依据）
LOADS = [
    # ── 合法 ──
    '{"a": 1, "b": [1, 2, {"c": null}]}',
    '{"k": "中文"}',
    '"\u4e2d"',
    '"\\u4e2d"',
    '"\\ud83d\\ude00"',
    '  {  }  ',
    '[]',
    '""',
    'null',
    'true',
    'false',
    # 数字：Python 的 repr 规则（2.10→2.1、13e2→1300.0、1e16→1e+16、1e-05）
    '2.10',
    '13e2',
    '1e16',
    '1e15',
    '0.0001',
    '0.00001',
    '-0.0',
    '0',
    '-0',
    '123456789012345678901234567890',
    '1e400',
    'NaN',
    'Infinity',
    '-Infinity',
    # 转义
    '"\\/"',
    '"\\b\\f\\n\\r\\t"',
    '"\\\\"',
    '"\\u0001"',
    '"a\\u00e9b"',
    # 键序：重复键「首次位置、末次值」
    '{"b": 1, "a": 2, "b": 3}',
    '{"2": 1, "1": 2}',
    # ── 非法（Python 会抛）──
    '01',
    '1.',
    '.5',
    '+1',
    '1e',
    '"a\tb"',          # 裸制表符
    '"\x01"',          # 裸控制字符
    '{"a": 1,}',
    '[1,]',
    "{'a': 1}",
    'tru',
    'null x',
    '{"a" 1}',
    '"\\q"',
    '"\\u12"',
    '',
    ' ',
    '\ufeff{}',        # BOM
    '[,]',
    '{"a":}',
]

#: str.strip / lstrip / rstrip：Python 的空白集合（含 \x1c-\x1f、\x85；不含 \ufeff）
STRIPS = [
    "\x1c1\x1f",
    "\u00a01\u3000",
    "\t\n 42 \r\n",
    "\ufeffx\ufeff",
    "\u0085y\u2028",
    "abc",
    "   ",
]

#: str.lower
LOWERS = ["ABc", "İ", "Σ", "ABC１２３"]

#: sorted(str)：按码点，前缀更短者更小
SORTED_INPUTS = ["b", "a", "中", "A", "aa", "á", "Z", "1", "_"]


def build() -> dict:
    loads = []
    for text in LOADS:
        try:
            value = json.loads(text)
        except Exception as e:  # noqa: BLE001 —— 这里就是要记录「Python 抛不抛」
            loads.append({"input": text, "ok": False, "py_error": type(e).__name__})
            continue
        loads.append(
            {
                "input": text,
                "ok": True,
                "dumps": json.dumps(value, ensure_ascii=False),
            }
        )

    strips = [
        {
            "input": s,
            "strip": s.strip(),
            "lstrip": s.lstrip(),
            "rstrip": s.rstrip(),
            "len": len(s),
        }
        for s in STRIPS
    ]

    lowers = [{"input": s, "lower": s.lower()} for s in LOWERS]

    sorted_ = {"inputs": SORTED_INPUTS, "sorted": sorted(SORTED_INPUTS)}

    return {
        "meta": {
            "generated_by": "tools/gen_pyjson_vectors.py",
            # ⚠️ 故意不记 python 版本：CI 是 3.12、开发机是 3.14，
            #    记进去 ⇒ --check 的字节比对在 CI 上必然漂移（2026-12-12 真踩过）。
            "count": len(loads) + len(strips) + len(lowers) + 1,
            "note": "期望值来自 CPython 标准库（json / str），不许手改；改语义先改本脚本",
        },
        "loads": loads,
        "strips": strips,
        "lowers": lowers,
        "sorted": sorted_,
    }


def render(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> int:
    data = build()
    text = render(data)
    if "--check" in sys.argv:
        if not OUT.exists():
            print(f"⛔ 表不存在：{OUT}")
            return 1
        if OUT.read_text(encoding="utf-8") != text:
            print("⛔ 表与生成器漂移：重跑 python3 tools/gen_pyjson_vectors.py")
            return 1
        print(f"OK 表与生成器一致（{data['meta']['count']} 条）")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"写出 {OUT.relative_to(ROOT)}（{data['meta']['count']} 条；python {sys.version.split()[0]}，不入表）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
