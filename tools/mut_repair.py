#!/usr/bin/env python3
"""变异测试（纪律⑧）：改坏协议修复器 ⇒ tools/test_protocol_repair.py 必须红。

· 崩溃（Traceback）**不算红** ⇒ 必须是真的 FAIL 项。
· 改的是**真实文件** polymas_agent.py（不是副本逻辑），跑完恢复。
· 开头先跑一遍对照（必须绿）。
"""
import io, os, shutil, subprocess, sys

REPO = "/home/user/Projects/polymas-openai"
TARGET = os.path.join(REPO, "polymas_agent.py")
TEST = os.path.join(REPO, "tools", "test_protocol_repair.py")
Q = chr(34)
NL = chr(10)

orig = io.open(TARGET, encoding="utf-8").read()

MUTANTS = [
    ("M1 漏转义修复器整体失效",
     "    _ws = chr(32) + chr(9) + chr(13) + chr(10)",
     "    return s" + NL + "    _ws = chr(32) + chr(9) + chr(13) + chr(10)"),
    ("M2 裸引号不补反斜杠、直接删掉",
     "                out.append(chr(92))" + NL + "                out.append(c)",
     "                pass"),
    ("M3 标签式解析器整体失效",
     "    if " + Q + "<function=" + Q + " not in t:",
     "    return []" + NL + "    if " + Q + "<function=" + Q + " not in t:"),
    ("M4 未派发提示被删掉 ⇒ 静默失败（违反纪律③）",
     "            note = PROTOCOL_ERROR_NOTE",
     "            note = " + Q + Q),
    ("M5 标签式不查工具白名单",
     "    for name, body in blocks:" + NL + "        if name not in (allowed or []):" + NL + "            continue",
     "    for name, body in blocks:" + NL + "        if False:" + NL + "            continue"),
]


def clean():
    for root, dirs, files in os.walk(REPO):
        if "__pycache__" in dirs:
            shutil.rmtree(os.path.join(root, "__pycache__"), ignore_errors=True)


ENV = dict(os.environ)
ENV["PYTHONDONTWRITEBYTECODE"] = "1"


def run_test():
    p = subprocess.run([sys.executable, "-u", TEST], capture_output=True,
                       text=True, env=ENV, cwd=REPO)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


print("== 对照（未变异，必须绿）==")
clean()
rc, out = run_test()
if rc != 0:
    print(out[-1500:])
    print("!! 对照没绿，变异测试没意义")
    sys.exit(2)
print("对照绿 OK")

results = []
for name, old, new in MUTANTS:
    if orig.count(old) != 1:
        print("锚点不唯一或找不到:", name, orig.count(old))
        sys.exit(2)
    io.open(TARGET, "w", encoding="utf-8").write(orig.replace(old, new, 1))
    clean()
    rc, out = run_test()
    io.open(TARGET, "w", encoding="utf-8").write(orig)
    clean()
    crashed = "Traceback" in out
    has_fail = "  FAIL  " in out
    red = (rc != 0) and has_fail and not crashed
    results.append((name, red, crashed, has_fail))
    print(("  红 OK   " if red else "  !! 没红 ") + name
          + ("  [崩溃，不算红]" if crashed else ""))

rc, out = run_test()
print()
print("== 恢复后复跑 ==", "绿 OK" if rc == 0 else "!! 恢复后不绿")
if rc != 0:
    print(out[-1200:])

bad = [n for n, red, c, f in results if not red]
print()
print("变异体 %d 个，红 %d 个" % (len(results), len(results) - len(bad)))
if bad or rc != 0:
    print("不合格:", bad)
    sys.exit(1)
print("全部合格")