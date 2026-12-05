#!/usr/bin/env python3
"""TS ↔ Python 差分对拍（docs/TS重构方案-2026-12-05.md 第二节）。

· 输入：corpus/index.json（199 条生产真实上游原文）
· 期望：index.json 里记录的 **Python 版输出**（它就是当前生产行为 = 黄金标准）
· 被测：TS 版 `node src/cli.ts --batch corpus/index.json`
· 对比字段：kind / calls（工具名 + args 字符串逐字）/ text / diag 全部键

⚠️ 纪律①：差分只能证明「TS 与 Python 一致」，**证明不了 Python 本身对**
   ⇒ 所以本文件末尾还有一组**独立硬编码**抽查（不读 index.json 的期望）。
⚠️ TS 侧缺席（src/cli.ts 不存在 / 跑不起来）⇒ 整体 SKIP，**不许假装绿**。
"""
import io, json, os, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(REPO, "corpus")
CLI = os.path.join(REPO, "src", "cli.ts")


def py_run(text, allowed):
    sys.path.insert(0, REPO)
    import polymas_agent as A
    d = {}
    kind, val = A.parse_agent_reply_safe(text, list(allowed), d)
    out = {"kind": kind, "diag": d}
    if kind == "calls":
        out["calls"] = [[n, a] for (n, a) in val]
    else:
        out["text"] = val
    return out


def ts_batch(allowed):
    """跑 TS 版批量解析；返回 {id: 结果} 或 None（缺席）。"""
    if not os.path.exists(CLI):
        print("TS 侧缺席：%s 不存在 ⇒ SKIP" % CLI)
        return None
    cmd = ["node", CLI, "--batch", os.path.join(CORPUS, "index.json")]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd=REPO)
    except Exception as e:
        print("TS 侧跑不起来：%r ⇒ SKIP" % (e,))
        return None
    if p.returncode != 0:
        print("TS 侧退出码 %d ⇒ SKIP" % p.returncode)
        print((p.stderr or "")[-800:])
        return None
    try:
        return json.loads(p.stdout)
    except Exception as e:
        print("TS 侧输出不是 JSON：%r ⇒ SKIP" % (e,))
        print((p.stdout or "")[:400])
        return None


def diff(a, b):
    """返回差异列表（空 = 一致）。"""
    bad = []
    if a.get("kind") != b.get("kind"):
        bad.append("kind: py=%s ts=%s" % (a.get("kind"), b.get("kind")))
        return bad
    if a.get("kind") == "calls":
        ca, cb = a.get("calls") or [], b.get("calls") or []
        if len(ca) != len(cb):
            bad.append("calls 条数: py=%d ts=%d" % (len(ca), len(cb)))
        else:
            for i, (x, y) in enumerate(zip(ca, cb)):
                if x[0] != y[0]:
                    bad.append("calls[%d] 工具名: py=%s ts=%s" % (i, x[0], y[0]))
                if x[1] != y[1]:
                    bad.append("calls[%d] args 不逐字一致（py %d 字 / ts %d 字）"
                               % (i, len(x[1]), len(y[1])))
    else:
        if (a.get("text") or "") != (b.get("text") or ""):
            bad.append("text 不逐字一致（py %d 字 / ts %d 字）"
                       % (len(a.get("text") or ""), len(b.get("text") or "")))
    da, db = a.get("diag") or {}, b.get("diag") or {}
    for k in sorted(set(da) | set(db)):
        if da.get(k) != db.get(k):
            bad.append("diag.%s: py=%r ts=%r" % (k, da.get(k), db.get(k)))
    return bad


def main():
    idx = json.load(io.open(os.path.join(CORPUS, "index.json"), encoding="utf-8"))
    allowed = idx["allowed"]
    items = idx["items"]
    print("语料 %d 条，ALLOWED %d 个" % (len(items), len(allowed)))

    # ── 1) Python 侧自检：重跑必须与 index.json 一致（基线可复现）──
    drift = 0
    for it in items:
        if not it.get("file"):
            continue
        txt = io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8").read()
        now = py_run(txt, allowed)
        want = {"kind": it.get("kind"), "diag": it.get("diag") or {}}
        if it.get("kind") == "calls":
            want["calls"] = it.get("calls")
        else:
            want["text"] = it.get("text")
        if diff(want, now):
            drift += 1
            if drift <= 3:
                print("  !! 基线漂移 %s: %s" % (it["id"], diff(want, now)[:2]))
    print("Python 基线自检：%d 条漂移" % drift)

    # ── 2) TS 侧对拍 ──
    ts = ts_batch(allowed)
    if ts is None:
        print()
        print("=== 差分对拍：SKIP（TS 侧缺席）===")
        print("（TS 实现落地后本判据才会真正生效；现在不许当绿）")
        return 3
    bad = []
    for it in items:
        if not it.get("file"):
            continue
        txt = io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8").read()
        py = py_run(txt, allowed)
        got = ts.get(it["id"])
        if got is None:
            bad.append((it["id"], ["TS 没输出这一条"]))
            continue
        d = diff(py, got)
        if d:
            bad.append((it["id"], d))
    print()
    print("=== 差分对拍：%d 条中 %d 条不一致 ===" % (len(items), len(bad)))
    for cid, d in bad[:15]:
        print("  %s: %s" % (cid, " | ".join(d[:3])))

    # ── 3) 独立硬编码抽查（不读 index.json 的期望）──
    print()
    print("=== 独立硬编码抽查 ===")
    checks = []
    for it in items:
        src = it.get("source") or ""
        if src == "fixture:bad_2024_36.txt":
            checks.append((it, "calls", "shell", "bare_quote"))
        elif src == "fixture:bad_2014_04_xml.txt":
            checks.append((it, "calls", "write", "xml_tags"))
    ok_all = True
    for it, want_kind, want_tool, want_rep in checks:
        txt = io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8").read()
        py = py_run(txt, allowed)
        got = ts.get(it["id"]) or {}
        for tag, r in (("py", py), ("ts", got)):
            ok = (r.get("kind") == want_kind
                  and r.get("calls") and r["calls"][0][0] == want_tool
                  and (r.get("diag") or {}).get("repaired") == want_rep)
            print(("  PASS  " if ok else "  FAIL  ") + "%s %s 期望 %s/%s/%s"
                  % (it["source"], tag, want_kind, want_tool, want_rep))
            if not ok:
                ok_all = False

    if bad or not ok_all or drift:
        print()
        print("❌ 对拍不合格（不一致 %d / 漂移 %d / 抽查 %s）"
              % (len(bad), drift, "过" if ok_all else "不过"))
        sys.exit(1)
    print()
    print("✅ 对拍全部一致")


if __name__ == "__main__":
    sys.exit(main() or 0)