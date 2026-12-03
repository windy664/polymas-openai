#!/usr/bin/env python3
"""test_tool_capability_probe.py —— **逐工具探针的判据自检**。

⭐ 为什么要有这个：
   `tools/probe_tool_capability.py` 里的「参数契约」判据是整套测量的核心
   （它回答「上游给的 arguments 客户端到底能不能执行」）。
   ⇒ 判据自己会错 ⇒ 必须有**正负向对照**：
       · 参数齐全 ⇒ 必须判「通过」
       · 缺必填 / 类型错 / 参数名错 ⇒ 必须判「不通过」
   ⚠️ 尤其「参数名错」这种：模型很爱把 `command` 写成 `cmd` ——
   如果判据只看「有没有参数」，这类错会被放过。

跑法：
    python3 tools/test_tool_capability_probe.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from fixtures.tool_manifests import opencode_tools  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def _load_probe():
    path = os.path.join(REPO, "tools", "probe_tool_capability.py")
    spec = importlib.util.spec_from_file_location("ptc", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    print("=" * 68)
    print("逐工具探针 · 判据自检（正负向对照）")
    print("=" * 68)
    m = _load_probe()
    tools = opencode_tools()

    print("\n[1] 参数契约判据")
    cases = [
        ({"path": "/a", "content": "x"}, "write", True, "write 参数齐全"),
        ({"path": "/a"}, "write", False, "write 缺 content"),
        ({"content": "x"}, "write", False, "write 缺 path"),
        ({"path": "/a", "content": 123}, "write", False, "write content 类型错"),
        ({"path": "/a", "content": "x", "extra": 1}, "write", True,
         "write 多余参数（只警告，不判失败）"),
        ({"command": "ls"}, "shell", True, "shell 参数齐全"),
        ({"cmd": "ls"}, "shell", False, "shell 参数名错（cmd）"),
        ({"command": "ls", "workdir": 1}, "shell", False, "shell workdir 类型错"),
        ({"path": "/a"}, "read", True, "read 必填只有 path"),
        ({"path": "/a", "offset": "x"}, "read", False, "read offset 类型错"),
        ({"code": "1+1"}, "execute", True, "execute 参数齐全"),
        ({"code": "1+1", "x": 1}, "execute", True, "execute 多余参数（只警告）"),
        ({"pattern": "x"}, "grep", True, "grep 参数齐全"),
        ({"pattern": "x", "limit": "10"}, "grep", False, "grep limit 类型错"),
        ({"url": "https://example.com"}, "webfetch", True, "webfetch 参数齐全"),
        ({"query": "x"}, "websearch", True, "websearch 参数齐全"),
        ({}, "write", False, "空参数 ⇒ 不通过"),
    ]
    for args, tool, want_ok, name in cases:
        ok, fatal, warn = m.check_params(args, m.schema_of(tools, tool))
        check(name, ok == want_ok, f"致命={fatal} 警告={warn}")

    print("\n[2] 参数名错要能同时报「缺必填」和「未知参数」")
    ok, fatal, warn = m.check_params({"cmd": "ls"}, m.schema_of(tools, "shell"))
    check("缺必填 command 被报出", any("command" in f for f in fatal), str(fatal))
    check("未知参数 cmd 被报为警告", any("cmd" in w for w in warn), str(warn))

    print("\n[3] arguments 不是对象 ⇒ 不通过")
    ok, fatal, _ = m.check_params(["a"], m.schema_of(tools, "write"))
    check("list 形式的 arguments ⇒ 不通过", not ok, str(fatal))

    print("\n[4] 用例表本身要自洽")
    names = {c["tool"] for c in m.CASES}
    check("每个用例的首选工具都在 accept 集里",
          all(c["tool"] in c["accept"] for c in m.CASES),
          str([c["tool"] for c in m.CASES if c["tool"] not in c["accept"]]))
    schema_names = {t["function"]["name"] for t in tools}
    check("用例里的工具都在真实 schema 里",
          all(c["tool"] in schema_names for c in m.CASES),
          str(sorted({c["tool"] for c in m.CASES} - schema_names)))
    check("真实 schema 里多出来的正是客户端侧工具（不参与判据）",
          schema_names - names == m.CLIENT_ONLY,
          str(sorted(schema_names - names)))
    check("客户端侧工具（question/skill/subagent）不在判据用例里",
          not (names & m.CLIENT_ONLY), str(names & m.CLIENT_ONLY))
    check("覆盖了 8 个可测工具",
          len(names) >= 8, f"实际 {len(names)}：{sorted(names)}")

    print("\n" + "=" * 68)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
