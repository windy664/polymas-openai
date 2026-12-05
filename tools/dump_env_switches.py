#!/usr/bin/env python3
"""只读：扫出 Python 版所有 POLYMAS_* env 开关（变量名 / 缺省 / 位置 / 上下文）。

⭐ 用途：TS 重构必须逐个对齐缺省值（docs/TS重构方案-2026-12-05.md 第六节坑 3）。
⚠️ 全程只读源码，不跑网关、不打上游。
"""
import io, os, re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GET_RE = re.compile(r"(?:os\.environ\.get|os\.getenv|environ\.get)\(\s*([A-Za-z_][A-Za-z0-9_]*)")
CONST_RE = re.compile(r"^([A-Z][A-Z0-9_]*)\s*=\s*[\x22\x27](POLYMAS_[A-Z0-9_]+)[\x22\x27]")
LIT_RE = re.compile(r"[\x22\x27](POLYMAS_[A-Z0-9_]+)[\x22\x27]")

rows = []
consts = {}

for name in sorted(os.listdir(REPO)):
    if not (name.startswith("polymas_") and name.endswith(".py")):
        continue
    path = os.path.join(REPO, name)
    src = io.open(path, encoding="utf-8", errors="replace").read()
    ls = src.split(chr(10))
    for i, line in enumerate(ls, 1):
        m = CONST_RE.match(line.strip())
        if m:
            consts[m.group(1)] = m.group(2)
            rows.append({"var": m.group(2), "how": "常量 %s = %s" % (m.group(1), m.group(2)),
                         "file": name, "line": i, "ctx": ""})
            continue
        m = GET_RE.search(line)
        if m:
            var = m.group(1)
            real = consts.get(var, var)
            ctx = " / ".join(x.strip() for x in ls[max(0, i - 3):i - 1] if x.strip())[-160:]
            rows.append({"var": real, "how": line.strip()[:110],
                         "file": name, "line": i, "ctx": ctx})
            continue
        for lit in LIT_RE.findall(line):
            rows.append({"var": lit, "how": line.strip()[:110],
                         "file": name, "line": i, "ctx": ""})

seen = {}
for r in rows:
    seen[(r["var"], r["file"], r["line"])] = r
rows = sorted(seen.values(), key=lambda r: (r["var"], r["file"], r["line"]))

out = []
out.append("# POLYMAS_* env 开关清单（Python 版现状）")
out.append("")
out.append("> 2026-12-05 自动导出 · 生成脚本 `tools/dump_env_switches.py`")
out.append("> 用途：TS 版**逐个对齐缺省值**（缺省行为不一致 = 静默行为漂移）")
out.append("")
out.append("共 %d 处读取，涉及 %d 个不同变量。" % (len(rows), len(set(r["var"] for r in rows))))
out.append("")
out.append("| 变量 | 文件:行 | 读法（原文） | 上下文 |")
out.append("|---|---|---|---|")
for r in rows:
    how = r["how"].replace("|", "\\|")
    ctx = (r["ctx"] or "").replace("|", "\\|")
    out.append("| `%s` | %s:%d | `%s` | %s |" % (r["var"], r["file"], r["line"], how, ctx))
out.append("")
path = os.path.join(REPO, "docs", "env开关清单-2026-12-05.md")
io.open(path, "w", encoding="utf-8").write(chr(10).join(out))
print("导出 %d 行 -> %s" % (len(rows), path))
vars_ = sorted(set(r["var"] for r in rows))
print("不同变量 %d 个:" % len(vars_))
for v in vars_:
    print("  ", v)