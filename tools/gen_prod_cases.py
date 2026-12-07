#!/usr/bin/env python3
# tools/gen_prod_cases.py —— 从**生产日志**重建 tools/fixtures/prod_proto_cases.json
#
# ⭐ 为什么用生产日志当题目（2026-12-07 用户要求）：
#   合成题只覆盖「块写坏」，覆盖不到「块位置不对 / 写法不一样 ⇒ 网关压根没认出来」。
#   生产里真实发生过的形状（行中 <tool>、裸字段标签 <path>/<content>、原生 XTML、混写收尾…）
#   才是判据该钉的东西。
#
# 配对纪律：answer 记录必须和**同一次请求**的 incoming 配对（拿真实工具白名单 + schema），
#   且和 requests.jsonl 配对（拿生产那一轮网关到底怎么判的）。只用时间窗会配错。
#
# 用法：python3 tools/gen_prod_cases.py            # 读 ~/.local/share/polymas-openai
#       python3 tools/gen_prod_cases.py <日志目录>
import ast
import hashlib
import json
import os
import re
import sys
import time

LOG = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/.local/share/polymas-openai")
REQ = os.path.join(LOG, "requests.jsonl")
TR = os.path.join(LOG, "trace/upstream.jsonl")
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "prod_proto_cases.json")

# ── 读生产请求日志（网关那一轮的判定）──
reqs = []
with open(REQ, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("event") != "request":
            continue
        try:
            d["_ts"] = float(d.get("ts") or 0)
        except Exception:
            continue
        reqs.append(d)
reqs.sort(key=lambda r: r["_ts"])

# ── 读 trace ──
incoming, answers = [], []
with open(TR, encoding="utf-8") as f:
    for line in f:
        try:
            d = json.loads(line)
        except Exception:
            continue
        try:
            d["_ts"] = float(d.get("ts") or 0)
        except Exception:
            continue
        if d.get("kind") == "incoming":
            incoming.append(d)
        elif d.get("kind") == "answer":
            answers.append(d)
incoming.sort(key=lambda r: r["_ts"])
answers.sort(key=lambda r: r["_ts"])


def pair_request(ans):
    """answer ↔ requests.jsonl：模型 + 课程 + 流式 + 时间窗（网关在答复之后才记日志）"""
    m = ans.get("model") or ""
    c = ans.get("course") or ""
    st = str(ans.get("stream"))
    t = ans["_ts"]
    best = None
    for r in reqs:
        if r["_ts"] < t - 5:
            continue
        if r["_ts"] > t + 900:
            break
        if (r.get("upstream") or r.get("model")) != m:
            continue
        if (r.get("course") or "") != c:
            continue
        if str(r.get("stream")) not in (st, st.replace("True", "1").replace("False", "0")):
            continue
        if best is None or r["_ts"] < best["_ts"]:
            best = r
    return best


TOOLNAME_RE = re.compile(r"<tool\b[^>]*\bname\s*=\s*[\"']?([^\"'>\s]+)", re.I)
CALLNAME_RE = re.compile(r"<\|open\|>\s*call\s+tool\s*=\s*[\"']?([^\"'>\s]+)", re.I)


def tool_names_in(text):
    out = set()
    for m in TOOLNAME_RE.finditer(text):
        out.add(m.group(1))
    for m in CALLNAME_RE.finditer(text):
        out.add(m.group(1))
    return out


def pair_incoming(ans):
    """answer ↔ incoming：取答复之前最近、且工具白名单覆盖答复里出现的工具名的那条"""
    names = tool_names_in(ans.get("text") or "")
    t = ans["_ts"]
    cands = [i for i in incoming if i["_ts"] <= t and t - i["_ts"] <= 1800]
    for i in reversed(cands):
        tn = i.get("tools_names") or []
        if isinstance(tn, str):
            try:
                tn = ast.literal_eval(tn)
            except Exception:
                tn = []
        if names and set(names) <= set(tn):
            return i
    return cands[-1] if cands else None


def slim_tools(inc):
    """只留 name + parameters（判据只需要 schema；description 会把 fixture 撑到几 MB）"""
    raw = inc.get("tools")
    if not isinstance(raw, list):
        return []
    out = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        fn = t.get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        params = fn.get("parameters") or {}
        out.append({"type": "function", "function": {"name": name, "parameters": params}})
    return out


# ── 形状分类：这条到底该判「不许静默」还是「正文原样不许被吃」──
OPEN_ANY = re.compile(r"<tool\b([^>]*)>", re.I)
PARAM_TAG = re.compile(r"^\s*<(?:arg[a-z]*|parameter)\b", re.I)
NATIVE = re.compile(r"<\|open\|>\s*(?:tools|call|argument|message)", re.I)
CALLWRAP = re.compile(r"<(?:tools|calls)\b[^>]*>\s*<call\b|<call\b[^>]*tool\s*=", re.I)


def classify(text):
    """返回 (expect, why)。expect ∈ {not_silent, text_untouched}"""
    opens = list(OPEN_ANY.finditer(text))
    has_param_follow = False
    for m in opens:
        after = text[m.end():m.end() + 60]
        if PARAM_TAG.match(after):
            has_param_follow = True
            break
    if opens and not has_param_follow:
        # 行首开标签 ⇒ 本来就是块；行中且后面没有参数标签 ⇒ 正文里「提到」标签
        line_starts = [text.rfind("\n", 0, m.start()) + 1 for m in opens]
        at_line_start = any(text[ls:m.start()].strip() == "" for ls, m in zip(line_starts, opens))
        if not at_line_start:
            return "text_untouched", "正文里提到 <tool>（无参数标签跟随）"
    if NATIVE.search(text) or CALLWRAP.search(text):
        return "not_silent", "原生信封 / <tools><call> 包装"
    if opens:
        return "not_silent", "有 <tool> 块"
    return "text_untouched", "没有可识别的块"


# ⭐ 人工判定覆盖（2026-12-07）：这两条不能靠标签形状自动分类
EXPECT_OVERRIDE = {
    # deepseek 半 DSML：裸 <arg key="…" string="true">…</arg>（外壳丢了）⇒ 真调用意图，必须「不许静默」
    "14:42:08": ("not_silent", "deepseek 半 DSML：裸 <arg> 配对收尾，外壳丢了"),
}

SECRET_RE = re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{20,}\.)")

cases = []
tool_sets = {}
seen = set()
for a in answers:
    r = pair_request(a)
    if r is None:
        continue
    if str(r.get("status")) != "200" or str(r.get("ok")) != "1":
        continue
    if str(r.get("tool_calls") or "0") != "0":
        continue
    text = a.get("text") or ""
    if not (OPEN_ANY.search(text) or NATIVE.search(text) or CALLWRAP.search(text)):
        continue
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    if key in seen:
        continue
    seen.add(key)
    inc = pair_incoming(a)
    tools = slim_tools(inc) if inc else []
    allowed = []
    if inc is not None:
        tn = inc.get("tools_names") or []
        if isinstance(tn, str):
            try:
                tn = ast.literal_eval(tn)
            except Exception:
                tn = []
        allowed = list(tn)
    tkey = hashlib.sha256(json.dumps(tools, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:10]
    if tools and tkey not in tool_sets:
        tool_sets[tkey] = tools
    expect, why = classify(text)
    hhmmss_key = time.strftime("%H:%M:%S", time.localtime(a["_ts"]))
    if hhmmss_key in EXPECT_OVERRIDE:
        expect, why = EXPECT_OVERRIDE[hhmmss_key]
    hit = SECRET_RE.search(text)
    if hit:
        print("⚠️ 片段里疑似凭证，已跳过：", a["_ts"], hit.group(0)[:12], flush=True)
        continue
    hhmmss = time.strftime("%H%M%S", time.localtime(a["_ts"]))
    label = "prod_12-07_%s_%s" % (hhmmss, (r.get("proto_shape") or "silent"))
    names = sorted(tool_names_in(text))
    cases.append({
        "label": label,
        "ts": time.strftime("%H:%M:%S", time.localtime(a["_ts"])),
        "model": a.get("model"),
        "prod_kind": r.get("kind"),
        "prod_shape": r.get("proto_shape"),
        "prod_proto_broken": int(r.get("proto_broken") or 0),
        "delivered": True,
        "expect": expect,
        "why": why,
        "tool_set": tkey if tools else None,
        "allowed": allowed,
        "tool_names": names,
        "names_allowed": bool(names) and set(names) <= set(allowed),
        "fragment": text,
    })

cases.sort(key=lambda c: c["ts"])
data = {
    "note": "生产真实片段（tools/gen_prod_cases.py 生成）。只取「网关 200 下发 + 零工具调用 + 上游原文带工具痕迹」的请求；"
            "原文逐字保留（仓库私有），工具定义只留 name + parameters。",
    "generated_by": "tools/gen_prod_cases.py",
    "tool_sets": tool_sets,
    "cases": cases,
}
with open(OUT, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
    f.write("\n")

print("写出 %s" % OUT)
print("案例 %d 条；工具集 %d 个" % (len(cases), len(tool_sets)))
for c in cases:
    print("  %-34s %-14s broken=%s expect=%-14s names=%s allowed_ok=%s frag=%d" % (
        c["label"], str(c["prod_shape"]), c["prod_proto_broken"], c["expect"],
        ",".join(c["tool_names"]) or "-", c["names_allowed"], len(c["fragment"])))
