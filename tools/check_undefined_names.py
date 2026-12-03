#!/usr/bin/env python3
"""check_undefined_names.py —— 静态扫「函数里用了不存在的变量」。

⭐ 为什么要有这个（2026-12-01 抓出来的真 bug）：
   `polymas_openai.py` 的 `_ask_map()` 里有一行
       self._trace("answer", answer, {"course": course, "model": model})
   而那个函数的形参只有 `(self, target, question, retries)`
   ⇒ **没有** course/model ⇒ 上游一旦给出**好答案**就 `NameError`
   ⇒ 图谱课非流式路径 100% 失效（502）。

   ⭐ 为什么这个 bug 特别阴险：
     · 上游**报错**时走 `except` 分支（不经过那一行）⇒ 看着像「上游崩了」；
     · 上游**正常**才是触发条件 ⇒ 「一切正常时反而挂」。
   ⇒ 串行跑测不出来（当时的用例恰好都在上游报错那一支）。

   环境里没有 ruff / pyflakes ⇒ 自己写一个（标准库 ast 就够）。

跑法：
    python3 tools/check_undefined_names.py [文件…]
退出码：0 = 干净；1 = 有未定义名。
"""
from __future__ import annotations

import ast
import builtins
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__"}


class Scope:
    """一个函数作用域的绑定名集合。"""

    def __init__(self) -> None:
        self.bound: set[str] = set()
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()


def _collect_bindings(node: ast.AST, scope: Scope) -> None:
    """把作用域内**所有**绑定名收进来（宽松，宁可多报也不要漏报）。"""
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            scope.bound.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope.bound.add(n.name)
        elif isinstance(n, ast.arg):
            scope.bound.add(n.arg)
        elif isinstance(n, ast.Global):
            scope.globals.update(n.names)
        elif isinstance(n, ast.Nonlocal):
            scope.nonlocals.update(n.names)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            scope.bound.add(n.name)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                scope.bound.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, ast.MatchAs) and n.name:
            scope.bound.add(n.name)
        elif isinstance(n, ast.MatchStar) and n.name:
            scope.bound.add(n.name)
        elif isinstance(n, ast.MatchMapping) and n.rest:
            scope.bound.add(n.rest)


def _loads_without_nested(node: ast.AST) -> list[tuple[str, int]]:
    """取本作用域的 Name(Load)，**跳过**嵌套函数/类体（它们有自己的作用域）。"""
    out: list[tuple[str, int]] = []

    def walk(n: ast.AST) -> None:
        for child in ast.iter_child_nodes(n):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # 嵌套定义的名字本身属于外层作用域，但它的**体**不属于
                continue
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                out.append((child.id, child.lineno))
            walk(child)

    walk(node)
    return out


def module_globals(tree: ast.Module) -> set[str]:
    g: set[str] = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            g.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        g.add(x.id)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            g.add(n.target.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                g.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            _collect_bindings(n, type("S", (), {"bound": g})())
    return g


def check_file(path: str) -> list[tuple[str, int, str, str]]:
    """返回 [(函数全名, 行号, 变量名, 作用域类型)]。"""
    src = open(path, encoding="utf-8").read()
    tree = ast.parse(src, filename=path)
    g = module_globals(tree)
    problems: list[tuple[str, int, str, str]] = []

    def visit_func(fn: ast.AST, prefix: str,
                   enclosing: frozenset[str] = frozenset()) -> None:
        name = getattr(fn, "name", "?")
        full = f"{prefix}.{name}" if prefix else name
        scope = Scope()
        _collect_bindings(fn, scope)
        # 嵌套函数/类的名字本身算外层绑定（_collect_bindings 已收）
        # ⭐⭐ `enclosing`：**外层函数**的绑定名
        #   （2026-12-01 实测踩到判据自己的缺口：
        #    「函数里定义类」时，类的方法会闭包引用**外层函数的形参**
        #    ⇒ Python 合法，但判据没把外层绑定传下去 ⇒ 误报「未定义」
        #    ⇒ 例：`make_handler(out_path, n_max)` 里定义的 `class H`
        #       的方法用 `out_path` ⇒ 旧版判据报 4 处未定义名（假警报）)
        known = (scope.bound | g | BUILTINS | scope.globals | scope.nonlocals
                 | enclosing)
        for var, lineno in _loads_without_nested(fn):
            if var not in known:
                problems.append((full, lineno, var, "未定义"))
        # 递归进嵌套函数（它的闭包变量在外层，单独算会误报 ⇒ 把外层绑定并进去）
        for child in ast.iter_child_nodes(fn):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sub = Scope()
                _collect_bindings(child, sub)
                known2 = sub.bound | g | BUILTINS | scope.bound | enclosing
                for var, lineno in _loads_without_nested(child):
                    if var not in known2:
                        problems.append((f"{full}.{child.name}", lineno, var, "未定义"))
            elif isinstance(child, ast.ClassDef):
                # ⭐ 类体也可能闭包引用**外层函数**的变量 ⇒ 把外层绑定传下去
                visit_func(child, full, frozenset(enclosing | scope.bound))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visit_func(node, "")
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    visit_func(sub, node.name)
    return problems


def main(argv: list[str]) -> int:
    files = argv[1:] or [os.path.join(REPO, "polymas_openai.py"),
                         os.path.join(REPO, "polymas_crypto.py")]
    files += sorted(os.path.join(REPO, "tools", f)
                    for f in os.listdir(os.path.join(REPO, "tools"))
                    if f.endswith(".py"))
    bad = 0
    for f in files:
        if not os.path.exists(f):
            continue
        try:
            problems = check_file(f)
        except SyntaxError as e:
            print(f"❌ {os.path.relpath(f, REPO)} 语法错误：{e}")
            bad += 1
            continue
        rel = os.path.relpath(f, REPO)
        if problems:
            bad += 1
            print(f"❌ {rel}  发现 {len(problems)} 处未定义名：")
            for fn, ln, var, kind in problems:
                print(f"   {fn}:{ln}  {var}  ← {kind}")
        else:
            print(f"✅ {rel}  无未定义名")
    print()
    if bad:
        print(f"❌ {bad} 个文件有问题")
        return 1
    print("✅ 全部文件：无未定义名")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
