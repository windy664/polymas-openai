#!/usr/bin/env python3
"""导「提示词语料」：trace 的 incoming 输入 + Python 版渲染出的 question。

⭐ 阶段 2（提示词装配搬 TS）的差分基线。
⭐⭐ **只收「能被当前代码 + 当前 env 逐字重放」的样本**：
   实测 19:00 之前的样本是旧 env（QUEST_REAL_USER / INJECT_ENV 开着）+ 旧文案产物，
   重放不一致 ⇒ **不能当基线**（会把历史行为当标准）。
⚠️ 全程只读本地 trace，不打上游。
"""
import io, json, os, sys, time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACE = os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl")
ENVFILE = os.path.expanduser("~/.config/polymas-openai/env")
OUT = os.path.join(REPO, "corpus", "prompts")
MAX_KEEP = 12

# 重放必须用生产真实开关；同时把**提示词相关开关**存进语料（语料必须自包含，
# 否则 CI 上没有开发机 env 文件就判不了）
# ⚠️ 刻意**不含任何凭证变量**（语料要进 git）
PROMPT_KEYS = (
    "POLYMAS_FORWARD_SYSTEM", "POLYMAS_PLAIN_FINAL", "POLYMAS_TOOL_FENCE",
    "POLYMAS_BRACKET_COMPLETE", "POLYMAS_TOOL_WORDING", "POLYMAS_DESC_COMPRESS",
    "POLYMAS_DESC_BUDGET", "POLYMAS_TOOL_ORDER", "POLYMAS_MAX_PARAMS_CHARS",
    "POLYMAS_CONTEXT_HEAD_RATIO", "POLYMAS_MAX_CONTEXT_CHARS",
    "POLYMAS_AGENT_SOFT_PROTOCOL", "POLYMAS_QUEST_REAL_USER",
    "POLYMAS_PLAN_ASK_HINT", "POLYMAS_TOOL_SCAFFOLD",
    "POLYMAS_AGENT_TOOL_HINT", "POLYMAS_AGENT_EXTRA_PROMPT",
    "POLYMAS_MAX_DESC_CHARS", "POLYMAS_KEEP_DESC_FULL", "POLYMAS_TOOL_BLOCK_AT",
)
RAW = {}
for line in io.open(ENVFILE, encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        RAW[k.strip()] = v.strip()
        os.environ[k.strip()] = v.strip()
ENV_SNAP = {k: RAW[k] for k in PROMPT_KEYS if k in RAW}

sys.path.insert(0, REPO)
import polymas_agent as AGENT  # noqa: E402

FS = (os.environ.get("POLYMAS_FORWARD_SYSTEM", "") or "").strip() not in ("", "0")

inc, que = [], []
with io.open(TRACE, encoding="utf-8", errors="replace") as f:
    for line in f:
        if "incoming" not in line and "question" not in line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("kind") == "incoming" and isinstance(d.get("messages"), list):
            inc.append(d)
        elif d.get("kind") == "question":
            que.append(d)
inc.sort(key=lambda d: d["ts"])
que.sort(key=lambda d: d["ts"])


def match(q):
    best, bestdt = None, 1e9
    for i in inc:
        dt = abs(i["ts"] - q["ts"])
        if dt > 5 or i.get("msgs_count") != q.get("messages"):
            continue
        if len(i.get("tools") or []) != q.get("tools"):
            continue
        if dt < bestdt:
            best, bestdt = i, dt
    return best


def replay(msgs, tools, compact):
    quest = AGENT.pick_quest(msgs, "")[1]
    if compact:
        return AGENT.build_plain_question(msgs, quest, forward_system=FS)
    return AGENT.build_agent_question(msgs, tools, quest, forward_system=FS, env_extra="")


def tags_of(msgs, tools, compact):
    t = []
    if compact:
        t.append("plain")
    else:
        t.append("agent")
    if not tools:
        t.append("no_tools")
    if len(tools) >= 10:
        t.append("many_tools")
    if msgs and str(msgs[-1].get("role") or "") in ("tool", "function"):
        t.append("tool_tail")
    if len(msgs) <= 1:
        t.append("first_turn")
    if sum(len(json.dumps(m, ensure_ascii=False)) for m in msgs) > 600000:
        t.append("huge_history")
    return t


os.makedirs(OUT, exist_ok=True)
kept, dropped, seen_tags = [], 0, set()
for q in reversed(que):          # 从最新往回挑，覆盖面优先
    i = match(q)
    if not i:
        continue
    msgs = i.get("messages") or []
    tools = i.get("tools") or []
    compact = bool(q.get("compact_lite"))
    want = q.get("text") or ""
    try:
        got = replay(msgs, tools, compact)
    except Exception:
        dropped += 1
        continue
    if got != want:
        dropped += 1
        continue
    tg = tags_of(msgs, tools, compact)
    key = tuple(sorted(tg))
    if key in seen_tags and len(kept) >= 4:
        continue              # 同类只留一条（避免语料爆炸）
    seen_tags.add(key)
    cid = "%04d" % (len(kept) + 1)
    rec = {"id": cid, "tags": tg, "compact_lite": compact, "forward_system": FS,
           "messages": msgs, "tools": tools, "want": want,
           "ts": q.get("ts"), "want_chars": len(want)}
    io.open(os.path.join(OUT, cid + ".json"), "w", encoding="utf-8").write(
        json.dumps(rec, ensure_ascii=False))
    kept.append({"id": cid, "file": cid + ".json", "tags": tg,
                 "messages": len(msgs), "tools": len(tools),
                 "want_chars": len(want), "compact_lite": compact})
    if len(kept) >= MAX_KEEP:
        break

idx = {"forward_system": FS, "env": ENV_SNAP, "count": len(kept), "dropped": dropped, "items": kept}
io.open(os.path.join(OUT, "index.json"), "w", encoding="utf-8").write(
    json.dumps(idx, ensure_ascii=False, indent=1))
print("入库 %d 条（丢弃不可重放/重复 %d 条）-> %s" % (len(kept), dropped, OUT))
for k in kept:
    print("  %s tags=%s msgs=%d tools=%d want=%d字"
          % (k["id"], ",".join(k["tags"]), k["messages"], k["tools"], k["want_chars"]))
tot = sum(k["want_chars"] for k in kept)
print("want 合计 %.1f 万字" % (tot / 10000.0))