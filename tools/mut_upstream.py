#!/usr/bin/env python3
"""tools/mut_upstream.py —— 阶段 3a 的**变异自检**（纪律⑧：每写一条判据，先确认它能红）。

做法：把 TS 侧关键逻辑逐个改坏 ⇒ 判据**必须红且不是崩溃** ⇒ 全部改回 ⇒ 确认绿。

⭐ 三条硬要求：
   ① **写前重读**：应用变异前先读文件、算 sha256；应用后确认 sha256 真的变了
   ② **写后核对**：还原后逐文件比对 sha256（与变异前一致）
   ③ **结尾全量比对**：所有 src/ 文件的 sha256 与最初快照逐字一致 + 两个判据都绿

⚠️ 全程离线（判据自己装了网络绊线）。
⚠️ 只改 src/upstream/*.ts 与 src/cli.ts，**绝不改 Python 侧与判据**。

退出码：0 = 全部抓住 + 还原干净 + 判据绿；1 = 有逃逸 / 崩溃 / 残留。
"""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: 变异清单：id / 文件 / 精确替换（old 必须**唯一**出现，否则判为「无法应用」= 工具失败）
MUTATIONS = (
    {"id": "sse_dispatch", "what": "SSE 事件分派（ANSWER→answer）",
     "file": "src/upstream/sse.ts",
     "old": 'if (name === "ANSWER" && isStr && t) {',
     "new": 'if (name === "answer" && isStr && t) {'},
    {"id": "sse_accum", "what": "data 行累积（改成覆盖而非追加）",
     "file": "src/upstream/sse.ts",
     "old": "data.push(pyStrip(pySlice(line, 5)));",
     "new": "data = [pyStrip(pySlice(line, 5))];"},
    {"id": "sse_blank", "what": "空行触发（去掉 ev 真值判定）",
     "file": "src/upstream/sse.ts",
     "old": "} else if (!line && ev) {",
     "new": "} else if (!line) {"},
    {"id": "sse_reset", "what": "解析失败复位（失败后不清空 ev/data）",
     "file": "src/upstream/sse.ts",
     "old": "      if (!lr.ok) {\n        ev = null;\n        data = [];\n        return;\n      }",
     "new": "      if (!lr.ok) {\n        return;\n      }"},
    {"id": "creds_priority_env", "what": "凭证来源优先级（env 级不再要求 token）",
     "file": "src/upstream/creds.ts",
     "old": "  if (cfg.cookie && cfg.token) {",
     "new": "  if (cfg.cookie) {"},
    {"id": "creds_priority_file", "what": "凭证来源优先级（文件级不再要求 ai-poly）",
     "file": "src/upstream/creds.ts",
     "old": '  if (pyTruthy(m1.get("ai-poly"))) {',
     "new": "  if (m1.keys.length > 0) {"},
    {"id": "timeout_select", "what": "超时分档（>= 改成 >）",
     "file": "src/upstream/config.ts",
     "old": "  return n >= cfg.timeoutLongChars ? cfg.timeoutLong : cfg.timeout;",
     "new": "  return n > cfg.timeoutLongChars ? cfg.timeoutLong : cfg.timeout;"},
    {"id": "body_key_order", "what": "body 键序（webRetrieve 提到 prompt 前）",
     "file": "src/upstream/body.ts",
     "old": '  metadata.set("prompt", systemPrompt(i.env));\n  metadata.set("webRetrieve", num(1));',
     "new": '  metadata.set("webRetrieve", num(1));\n  metadata.set("prompt", systemPrompt(i.env));'},
    {"id": "header_capitalize", "what": "上线 header 名（去掉 capitalize）",
     "file": "src/upstream/headers.ts",
     "old": "  return h.map(([k, v]) => [capitalizeHeaderName(k), nonAscii(v) ? latin1Safe(v) : v]);",
     "new": "  return h.map(([k, v]) => [k, nonAscii(v) ? latin1Safe(v) : v]);"},
    {"id": "wire_latin1", "what": "header latin-1 兜底（去掉）",
     "file": "src/upstream/headers.ts",
     "old": "    out += (ch.codePointAt(0) as number) > 0xff ? \"?\" : ch;",
     "new": "    out += ch;"},
    {"id": "unquote_split", "what": "unquote 的 ASCII 段切分（整串当一段）",
     "file": "src/upstream/pytext.ts",
     "old": "    bits.push(s.slice(last, m.index));\n    bits.push(m[0]);",
     "new": "    bits.push(\"\");\n    bits.push(s);"},
)

CRITERIA = (
    ("synth", ["python3", "tools/test_upstream_synth.py"]),
    ("diff", ["python3", "tools/diff_upstream_ts_py.py"]),
)

CRASH_MARKERS = (
    "Traceback", "运行失败", "NETWORK_TRIPWIRE", "抛异常", "找不到 node",
    "SKIP:", "Error:", "error TS",
)


def sha(path: str) -> str:
    return hashlib.sha256(io.open(path, "rb").read()).hexdigest()


def src_files() -> list:
    out = []
    for root, _dirs, files in os.walk(os.path.join(REPO, "src")):
        for f in sorted(files):
            if f.endswith(".ts"):
                out.append(os.path.relpath(os.path.join(root, f), REPO))
    return sorted(out)


def run_criteria() -> dict:
    """跑两个判据 ⇒ {name: (exit, output)}"""
    res = {}
    for name, cmd in CRITERIA:
        proc = subprocess.run(cmd, capture_output=True, cwd=REPO)
        res[name] = (proc.returncode,
                     (proc.stdout + proc.stderr).decode("utf-8", "replace"))
    return res


def verdict(res: dict):
    """⇒ (红了没有, 崩溃了没有, 哪个判据红的)"""
    red, crash, who = False, False, []
    for name, (code, out) in res.items():
        if any(m in out for m in CRASH_MARKERS):
            crash = True
        if code == 1 and "结果: FAIL" in out:
            red = True
            who.append(name)
        elif code not in (0, 1):
            crash = True
    return red, crash, who


def main() -> int:
    snap = {p: sha(os.path.join(REPO, p)) for p in src_files()}
    print("src/ 快照 %d 个文件" % len(snap))

    # 先确认基线是绿的（否则变异自检没有意义）
    base = run_criteria()
    red, crash, who = verdict(base)
    if red or crash:
        print("✗ 变异前判据就不是绿的 / 有崩溃：%s" % who)
        for name, (code, out) in base.items():
            print("   %s exit=%d" % (name, code))
        return 1
    print("✓ 变异前两个判据都绿")

    caught, escaped, crashed, apply_fail = [], [], [], []
    for m in MUTATIONS:
        path = os.path.join(REPO, m["file"])
        orig = io.open(path, encoding="utf-8").read()
        before = hashlib.sha256(orig.encode()).hexdigest()
        n = orig.count(m["old"])
        if n != 1:
            apply_fail.append(m["id"])
            print("✗ 无法应用 %s：old 出现 %d 次（应为 1）" % (m["id"], n))
            continue
        mutated = orig.replace(m["old"], m["new"])
        io.open(path, "w", encoding="utf-8").write(mutated)
        after = hashlib.sha256(mutated.encode()).hexdigest()
        if after == before:
            apply_fail.append(m["id"])
            print("✗ 应用后 sha256 没变 %s" % m["id"])
            io.open(path, "w", encoding="utf-8").write(orig)
            continue
        res = run_criteria()
        red, crash, who = verdict(res)
        if crash:
            crashed.append(m["id"])
            print("✗ 崩溃 %s（%s）" % (m["id"], m["what"]))
        elif red:
            caught.append(m["id"])
            print("✓ 抓住 %-22s %s  ← %s" % (m["id"], ",".join(who), m["what"]))
        else:
            escaped.append(m["id"])
            print("✗ 逃逸 %-22s %s" % (m["id"], m["what"]))
        # ── 写后核对：还原 + sha256 比对 ──
        io.open(path, "w", encoding="utf-8").write(orig)
        if sha(path) != before:
            apply_fail.append(m["id"] + "(还原失败)")
            print("✗ 还原后 sha256 不一致 %s" % m["id"])

    # ── 结尾全量比对 ──
    bad_restore = [p for p in src_files() if sha(os.path.join(REPO, p)) != snap.get(p)]
    if bad_restore:
        print("✗ src/ 有残留：%s" % ", ".join(bad_restore))
    else:
        print("✓ src/ %d 个文件 sha256 与最初快照逐字一致" % len(snap))

    final = run_criteria()
    red, crash, who = verdict(final)
    if red or crash:
        print("✗ 还原后判据不绿 / 崩溃：%s" % who)
        for name, (code, out) in final.items():
            print("   %s exit=%d" % (name, code))
    else:
        print("✓ 还原后两个判据都绿")

    print()
    print("变异 %d 个 | 抓住 %d | 逃逸 %d | 崩溃 %d | 应用/还原失败 %d"
          % (len(MUTATIONS), len(caught), len(escaped), len(crashed), len(apply_fail)))
    ok = (not escaped and not crashed and not apply_fail and not bad_restore
          and not red and not crash)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
