#!/usr/bin/env python3
"""test_check_undefined_names.py —— **静态检查器自己的**自检（负向对照）。

⭐ 为什么要有这个：
   `tools/check_undefined_names.py` 是**守卫**（专门抓 `NameError` 那种
   「一切正常时反而挂」的 bug，2026-12-01 真的抓到过）。
   ⇒ 但**守卫自己也会错**：
     · 2026-12-01 实测抓到它的**假警报**：「函数里定义类」时，
       类的方法闭包引用**外层函数的形参**（Python 完全合法），
       旧版判据报 4 处「未定义名」⇒ 差点把一段**正确代码**判成坏的。
   ⇒ 所以守卫必须**同时有正负向测试**：
       ① 坏样本（真有未定义名）⇒ **必须红**
       ② 好样本（合法的各种闭包）⇒ **必须绿**

跑法：
    python3 tools/test_check_undefined_names.py
"""
from __future__ import annotations

import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

import check_undefined_names as C  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def scan(src: str) -> list[tuple[str, int, str, str]]:
    """把源码写到临时文件，跑判据，返回问题列表。"""
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False,
                                     encoding="utf-8") as f:
        f.write(src)
        path = f.name
    try:
        return C.check_file(path)
    finally:
        os.unlink(path)


def main() -> int:
    print("=" * 68)
    print("静态检查器自检（正负向对照）")
    print("=" * 68)

    # ── ① 负向：真有未定义名 ⇒ 必须抓到 ─────────────────────────────
    print("\n[1] 负向对照：真未定义名必须被抓到")
    bad = """
def f(a):
    return a + undefined_thing
"""
    probs = scan(bad)
    check("抓到未定义名", any(p[2] == "undefined_thing" for p in probs),
          str(probs))
    check("报出的行号对得上", any(p[1] == 3 for p in probs), str(probs))

    bad2 = """
def g():
    print(missing_var)
"""
    probs2 = scan(bad2)
    check("嵌套层级的未定义名也能抓到",
          any(p[2] == "missing_var" for p in probs2), str(probs2))

    # ── ② 正向：合法代码 ⇒ 必须不报 ─────────────────────────────────
    print("\n[2] 正向：合法代码不许误报")
    ok_nested_fn = """
def outer(p):
    def inner():
        return p
    return inner
"""
    check("函数套函数闭包 ⇒ 不报", scan(ok_nested_fn) == [],
          str(scan(ok_nested_fn)))

    ok_nested_cls = """
def make_handler(out_path, n_max):
    class H:
        def do_POST(self):
            with open(out_path, "a") as f:
                f.write("x" * n_max)
    return H
"""
    probs3 = scan(ok_nested_cls)
    check("⭐ 函数里定义类 + 闭包引用外层形参 ⇒ 不报（2026-12-01 的假警报）",
          probs3 == [], str(probs3))

    ok_class_in_class = """
def outer(a):
    class Outer:
        class Inner:
            def m(self):
                return a
    return Outer
"""
    probs4 = scan(ok_class_in_class)
    check("类里套类 ⇒ 不报", probs4 == [], str(probs4))

    ok_global = """
X = 1
def f():
    return X
"""
    check("模块级全局变量 ⇒ 不报", scan(ok_global) == [])

    ok_builtin = """
def f():
    return len([1, 2, 3])
"""
    check("内置函数 ⇒ 不报", scan(ok_builtin) == [])

    ok_nonlocal = """
def outer():
    total = 0
    def inner():
        nonlocal total
        total += 1
    inner()
    return total
"""
    check("nonlocal ⇒ 不报", scan(ok_nonlocal) == [])

    # ── ③ 守卫对自己也得成立：真项目文件必须干净 ───────────────────
    print("\n[3] 真实项目文件必须干净")
    for rel in ("polymas_openai.py", "polymas_crypto.py"):
        p = os.path.join(REPO, rel)
        probs = C.check_file(p)
        check(f"{rel} 无未定义名", not probs, str(probs[:3]))

    print("\n" + "=" * 68)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
