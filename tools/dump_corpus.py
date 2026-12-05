#!/usr/bin/env python3
"""导「黄金语料」：生产 trace 里的上游原文 + Python 版当时的解析输出。

⭐ 用途：TS 重构的**差分测试基线**（docs/TS重构方案-2026-12-05.md 第二节）。
   · 输入 = 上游原文（真实生产数据，只读）
   · 期望 = Python 版 parse_agent_reply_safe 的输出（**它就是当前生产行为 = 黄金标准**）

⚠️ 全程只读本地 trace，**不打上游**。
⚠️ ALLOWED 硬编码（opencode 真实 13 个工具），不读运行时状态 ⇒ 对拍可复现。
"""
import io, json, os, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import polymas_agent as A  # noqa: E402

TRACE = os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl")
OUT = os.path.join(REPO, "corpus")
ANS = os.path.join(OUT, "answers")

ALLOWED = ["edit", "glob", "grep", "question", "read", "shell", "skill",
           "subagent", "todowrite", "webfetch", "websearch", "write", "execute"]


def dump_one(text, cid, source, extra):
    d = {}
    try:
        kind, val = A.parse_agent_reply_safe(text, list(ALLOWED), d)
    except Exception as e:
        return {"id": cid, "source": source, "error": type(e).__name__ + ": " + str(e),
                "chars": len(text), "file": None, **extra}
    fn = "answers/%s.txt" % cid
    io.open(os.path.join(OUT, fn), "w", encoding="utf-8").write(text)
    item = {"id": cid, "source": source, "file": fn, "chars": len(text),
            "kind": kind, "diag": d}
    if kind == "calls":
        item["calls"] = [[n, a] for (n, a) in val]
    else:
        item["text"] = val
    item.update(extra)
    return item


def main():
    os.makedirs(ANS, exist_ok=True)
    items = []
    n = 0
    with io.open(TRACE, encoding="utf-8", errors="replace") as f:
        for line in f:
            if "answer" not in line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("kind") != "answer":
                continue
            txt = rec.get("text") or ""
            if not txt.strip():
                continue
            n += 1
            cid = "%04d" % n
            items.append(dump_one(txt, cid, "trace",
                                  {"ts": rec.get("ts"), "model": rec.get("model")}))
    # 再把现有 fixtures 也收进来（它们是「已知会丢」的样本）
    fdir = os.path.join(REPO, "tools", "fixtures")
    for name in sorted(os.listdir(fdir)):
        if not name.endswith(".txt"):
            continue
        txt = io.open(os.path.join(fdir, name), encoding="utf-8", errors="replace").read()
        if not txt.strip():
            continue
        n += 1
        cid = "%04d" % n
        items.append(dump_one(txt, cid, "fixture:" + name, {}))
    idx = {"allowed": ALLOWED, "count": len(items), "items": items}
    io.open(os.path.join(OUT, "index.json"), "w", encoding="utf-8").write(
        json.dumps(idx, ensure_ascii=False, indent=1))
    kinds = {}
    for it in items:
        k = it.get("kind") or ("ERROR" if it.get("error") else "?")
        kinds[k] = kinds.get(k, 0) + 1
    print("语料 %d 条 -> %s" % (len(items), OUT))
    print("kind 分布:", json.dumps(kinds, ensure_ascii=False))
    broken = sum(1 for it in items if (it.get("diag") or {}).get("proto_broken"))
    rep = sum(1 for it in items if (it.get("diag") or {}).get("repaired"))
    print("其中 proto_broken=%d  repaired=%d" % (broken, rep))


if __name__ == "__main__":
    main()