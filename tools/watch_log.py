#!/usr/bin/env python3
"""watch_log.py —— **网关实时请求日志**（排版好的）。
⭐⭐ 2026-12-18：网关自带 Rust 版查看器 —— `polymas log`（主视图：请求摘要 / --errors /
--last / --once / --trace）。**日常优先用它**；本脚本保留作兼容与额外视图
（--incoming / --sent / --in 等），两者读同一份 JSONL、可互换。


⭐ 为什么不用直接 tail 原始 JSONL：原始行太长（20+ 字段）⇒ 眼睛找不到重点。
   这里按「什么时候 / 选了哪个模型 / 多大的上下文 / 慢在哪 / 成没成」排好。

用法：
    python3 tools/watch_log.py                 # 实时跟踪（默认）
    python3 tools/watch_log.py --once          # 只看当前已有的
    python3 tools/watch_log.py --errors        # 只看失败/超时的
    python3 tools/watch_log.py --follow        # 实时（显式写出来）
"""
from __future__ import annotations

import argparse
import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def reasoning_cap() -> int:
    """⇒ 思考转发上限；0 = 不判断封顶。

    ⭐ 2026-12-06：Python 网关（polymas_log / polymas_agent）已删 ⇒ 这里**读不到**
       上限常量了，返回 0 = 查看器不再标「被封顶」。
       ⚠️ 这是**显式**的「不知道」，不是静默兜底：网关侧的封顶逻辑仍在
          （TS 侧 src/log/cap.ts），只是这个查看器不再跟着判断。
    """
    return 0


import time


# ── 颜色（终端才开；NO_COLOR 或 --no-color 关闭）────────────────────
_COLOR_ON = None


def set_color(mode: str) -> None:
    """mode = auto | always | never"""
    global _COLOR_ON
    if mode == "always":
        _COLOR_ON = True
    elif mode == "never":
        _COLOR_ON = False
    else:
        _COLOR_ON = None


def _color_enabled() -> bool:
    global _COLOR_ON
    if _COLOR_ON is None:
        _COLOR_ON = (not os.environ.get("NO_COLOR")) and sys.stdout.isatty()
    return _COLOR_ON


def _c(text: str, code: str) -> str:
    """给一段文字上色（关色时原样返回 ⇒ 管道/重定向也安全）。"""
    if not _color_enabled():
        return text
    return chr(27) + "[" + code + "m" + text + chr(27) + "[0m"


def _scale(n) -> str:
    """字数 → 人话（199670 ⇒ 20.0万）。"""
    try:
        n = int(n or 0)
    except Exception:
        return "0"
    if n >= 10000:
        return "%.1f万" % (n / 10000.0)
    return str(n)


def _k(n) -> str:
    """token 数 → 49.9k。"""
    try:
        n = int(n or 0)
    except Exception:
        return "0"
    if n >= 1000:
        return "%.1fk" % (n / 1000.0)
    return str(n)


#: trace 四类记录的图标与配色（一眼分得清谁是谁）
KIND_ICON = {"incoming": "⇥", "question": "?", "reasoning": "∴", "answer": "✓", "upstream_raw": "▣"}
KIND_COLOR = {"incoming": "36", "question": "33", "reasoning": "35", "answer": "32", "upstream_raw": "31"}
#: trace 记录的**中文标签**（kind 的别名 ⇒ 一眼看出谁是谁）
KIND_LABEL = {"incoming": "入站", "question": "网关提问", "reasoning": "思考",
             "answer": "答复", "upstream_raw": "上游原始响应（空答复留痕）"}

DEFAULT_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")

BUCKET_EDGES = (10_000, 60_000, 150_000)


def bucket(n: int) -> str:
    if n < BUCKET_EDGES[0]:
        return "S  "
    if n < BUCKET_EDGES[1]:
        return "M  "
    if n < BUCKET_EDGES[2]:
        return "L  "
    return "XL "


import unicodedata


def _dw(s: str) -> int:
    """终端显示宽度（中文/全角算 2）。"""
    w = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _pad(s: str, width: int, right: bool = False) -> str:
    s = _trunc(s, width)
    gap = max(0, width - _dw(s))
    return (" " * gap + s) if right else (s + " " * gap)


def _trunc(s: str, width: int) -> str:
    if _dw(s) <= width:
        return s
    out, w = "", 0
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if w + cw > width - 1:
            break
        out += ch
        w += cw
    return out + "…"


#: 表头（列宽与 fmt_line 逐列一致）
def _header() -> str:
    widths = [10, 7, 6, 6, 8, 5, 5, 6, 52]
    labels = ["时间 ✓", "耗时", "首字", "思考", "上下文", "in", "out", "思考字", "模型 → 上游"]
    cells = []
    for i, (w, label) in enumerate(zip(widths, labels)):
        cells.append(_c(_pad(label, w, right=(1 <= i <= 7)), "90"))
    return " │ ".join(cells)


HEADER = _header()


def fmt_line(r: dict) -> str:
    """⇒ 请求摘要（对齐的一行 + 失败时追加一行原因）。"""
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    model = str(r.get("model") or "-")
    up = str(r.get("upstream") or "-")
    ms = int(r.get("ms") or 0)
    ok = int(r.get("ok") or 0)
    pc = int(r.get("prompt_chars") or 0)

    def sec(key):
        v = r.get(key)
        return ("%5.1f" % ((v or 0) / 1000.0)) if v is not None else "    -"

    tcol = "31" if ms >= 60000 else ("33" if ms >= 30000 else "32")
    mark = _c("✓", "32") if ok else _c("✗", "31")

    # 模型段：同一模型只写一次；否则 客户端模型(dim) → 上游(cyan)
    if model == up:
        pair = _c(model, "90")
    else:
        pair = _c(model, "90") + _c(" → ", "90") + _c(up, "36")

    cells = [
        _c(t, "90") + " " + mark,
        _c("%6.1fs" % (ms / 1000.0), tcol),
        _c(sec("first_r_ms"), "33") + " ",
        _c(sec("think_ms"), "35") + " ",
        _c(_pad(_scale(pc) + "字", 8, right=True), "90"),
        _c(_pad(_k(r.get("tokens_in")), 5, right=True), "90"),
        _c(_pad(_k(r.get("tokens_out")), 5, right=True), "32" if int(r.get("tokens_out") or 0) else "90"),
        _c(_pad(_scale(r.get("reasoning_chars")), 6, right=True), "35"),
        _pad(pair, 52),
    ]

    marks = []
    if int(r.get("tool_calls") or 0):
        marks.append(_c("⚙%s" % r.get("tool_calls"), "36"))
    if int(r.get("ct") or 0):
        marks.append(_c("ⓘ游标", "36"))
    if int(r.get("auto") or 0) == 2:
        marks.append(_c("⇄接管", "31"))
    if r.get("proto_broken"):
        shape = str(r.get("proto_shape") or "?")
        names = ",".join(str(x) for x in (r.get("tool_names") or []))
        marks.append(_c("⚠协议[%s%s]" % (shape, ("/" + names) if names else ""), "31"))
    if r.get("truncated"):
        marks.append(_c("✂截断", "33"))
    _cap = reasoning_cap()
    _rc = int(r.get("reasoning_chars") or 0)
    if _cap and _rc > _cap:
        marks.append(_c("🧠封顶", "33"))
    if r.get("loose_json"):
        marks.append(_c("~宽松JSON", "33"))

    line = " │ ".join(cells)
    if marks:
        line += "  " + " ".join(marks)
    if not ok:
        line += "\n" + _c(
            "      └─ FAIL %s" % str(r.get("error") or r.get("status") or "")[:150], "31"
        )
    return line

IN_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl")


def fmt_in_line(r: dict) -> str:
    """⇒ 入站请求体摘要（opencode 到底发了什么）。"""
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    roles = [str(x) for x in (r.get("roles") or [])]
    seq = ",".join(x[:4] for x in roles[:8]) + ("…" if len(roles) > 8 else "")
    shapes = sorted(set(str(s) for s in (r.get("content_shapes") or [])))
    ignored = r.get("ignored_keys") or []
    names = r.get("tools_names") or []
    # ⭐⭐⭐ 措辞修正（2026-12-03）：原来写「没用=」⇒ 极易被读成
    #   「客户端没发」⇒ 用户据此以为 opencode 没传 max token。
    #   实际是「客户端发了、网关不读」⇒ 改成「网关未读=」，并把客户端
    #   实际预留的 max_completion_tokens 直接打出来，别再靠猜。
    mct = r.get("max_completion_tokens")
    mct_s = ("max_completion_tokens=%s" % mct) if mct is not None else "max_completion_tokens=无"
    segs = [
        _c(t, "90") + " " + _c(str(r.get("model") or "-")[:30], "36"),
        _c("agent=%s" % r.get("agent"), "35"),
        _c("msgs=%s" % r.get("msgs_count"), "90"),
        _c("tools=%s" % r.get("tools_count"), "90"),
        _c("body=%s字" % r.get("body_bytes"), "90"),
        _c("roles=[%s]" % seq, "90"),
        _c("shapes=%s" % ",".join(shapes), "90"),
        _c(mct_s, "33"),
        _c("网关未读=%s" % (",".join(ignored) if ignored else "无"), "31"),
    ]
    return " │ ".join(segs)
TRACE_DEFAULT = os.path.expanduser("~/.local/share/polymas-openai/trace")


def _clip(text: str, head: int = 400, tail: int = 220) -> str:
    """长文本：**头 + 尾**（头是任务/结论，尾是协议/结果）⇒ 中间省略。

    ⚠️ 坑（2026-12-04 实测抓到）：Python 里 t[-0:] == t[0:] == **整段**！
       ⇒ 以前 tail=0（只想留头）会把全文又拼一遍 ⇒ 裁剪形同虚设。
       ⇒ 这里显式判 tail<=0 ⇒ 只留头。
    """
    t = text or ""
    if len(t) <= head + tail:
        return t
    mid = "\n│ …（中略 %d 字）…\n│ " % (len(t) - head - tail)
    if tail <= 0:
        return t[:head] + mid + "（以下省略）"
    return t[:head] + mid + t[-tail:]


def fmt_trace_line(r: dict, full: bool = False) -> str:
    """⇒ **trace 的一行**（人话版）：入站 / 网关提问 / 上游思考 / 上游答复。"""
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    kind = str(r.get("kind") or "?")
    text = r.get("text") or ""
    out = []
    if kind == "incoming":
        icon = KIND_ICON.get(kind, "•")
        kcol = KIND_COLOR.get(kind, "90")
        out.append("%s %s  %s %s  agent=%s" % (
            _c("━━", kcol), _c(t, "90"), icon, _c(KIND_LABEL.get(kind, "入站"), kcol), r.get("agent")))
        out.append("│ 顶层字段: %s" % json.dumps(r.get("top") or {}, ensure_ascii=False))
        out.append("│ 结构: msgs=%s 角色=%s 各角色字数=%s" % (
            r.get("msgs_count"), ",".join((r.get("roles") or [])[:10]),
            json.dumps(r.get("chars_by_role") or {}, ensure_ascii=False)))
        out.append("│ system: %s 字（客户端发来的，被网关丢弃）" % r.get("system_len"))
        lu = r.get("last_user") or ""
        out.append("│ 本轮任务: %s" % (lu if full else _clip(lu, 300, 0)))
        if r.get("tools_names"):
            out.append("│ 工具: %s" % ",".join(r["tools_names"]))
        if full:
            out.append("│ ── system 全文 ──")
            out.extend("│ " + ln for ln in (r.get("system") or "").splitlines())
            out.append("│ ── messages 全文 ──")
            out.append("│ " + json.dumps(r.get("messages") or [], ensure_ascii=False))
            out.append("│ ── tools 全文 ──")
            out.append("│ " + json.dumps(r.get("tools") or [], ensure_ascii=False))
        return "\n".join(out)
    icon = KIND_ICON.get(kind, "•")
    kcol = KIND_COLOR.get(kind, "90")
    label = KIND_LABEL.get(kind, kind)
    out.append("%s %s  %s %s  %s 字" % (
        _c("━━", kcol), _c(t, "90"), icon, _c(label, kcol),
        r.get("len", len(text))))
    if kind == "upstream_raw":
        # 空答复留痕：形状一行 + 上游原文（换行转义，免得一行行刷屏）
        out.append("│ 形状: status=%s bytes=%s events=%s content-type=%s%s" % (
            r.get("status"), r.get("bytes"), r.get("events"),
            r.get("content_type") or "(空)",
            " ［头部可能被截断］" if r.get("head_truncated") else ""))
        body = text if full else text[:400]
        body = body.replace("\r", "\\r").replace("\n", "\\n")
        out.append("│ 原文: " + body)
        return "\n".join(out)
    body = text if full else _clip(text)
    out.extend("│ " + ln for ln in body.splitlines())
    return "\n".join(out)


def _msg_text(m: dict) -> str:
    """⇒ 一条消息的正文（照抄网关的 _text_of 语义：str / 多模态 list）。"""
    c = m.get("content")
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, list):
        parts = []
        for it in c:
            if isinstance(it, dict) and isinstance(it.get("text"), str):
                parts.append(it["text"])
        return "\n".join(parts).strip()
    return ""


# ── 入站正文视图（2026-12-04 用户要求：「日志里我更想看到每次 opencode 给网关到底发了什么」）──

#: 工具名 → 一句话说明（让「发了什么」一眼可读，而不是一串 JSON schema）
TOOL_HINT = {
    "edit": "改文件", "glob": "按名找文件", "grep": "搜内容", "question": "问用户",
    "read": "读文件", "shell": "跑命令", "skill": "用技能", "subagent": "派子代理",
    "webfetch": "抓网页", "websearch": "搜网", "write": "写文件", "execute": "执行代码",
}


def _tool_one_line(t: dict) -> str:
    """⇒ 一个工具声明压成一行：名字 + 参数名清单（不铺开 schema 正文）。"""
    f = t.get("function") if isinstance(t.get("function"), dict) else {}
    name = str(f.get("name") or t.get("name") or "?")
    hint = TOOL_HINT.get(name)
    props = (f.get("parameters") or {}).get("properties") or {}
    pnames = ",".join(list(props.keys())[:6])
    desc = str(f.get("description") or "").replace("\n", " ").strip()
    out = name + (("(%s)" % hint) if hint else "")
    if pnames:
        out += " 参数[%s]" % pnames
    if desc:
        out += " — " + desc[:110]
    return out


def _role_line(r: dict) -> str:
    """⇒ 一条消息压成一行：role + 字数 + 工具调用名 + 正文首句。"""
    role = str(r.get("role") or "?")
    txt = _msg_text(r)
    tcs = r.get("tool_calls") or []
    bits = ["[%s]" % role]
    if tcs:
        names = []
        for tc in tcs:
            fn = tc.get("function") or {}
            arglen = len(json.dumps(fn.get("arguments") or "", ensure_ascii=False))
            names.append("%s(%d字参)" % (fn.get("name"), arglen))
        bits.append("⚙" + ",".join(names))
    if txt:
        one = " ".join(txt.split())
        bits.append("%d字" % len(txt))
        bits.append(one[:160])
    else:
        bits.append("(无正文)")
    return " ".join(bits)


def fmt_sent(r: dict, last_n: int = 12, show_system: bool = False,
             show_tools: bool = True) -> str:
    """⇒ **「opencode 这次给网关发了什么」**正文视图（入站 only）。

    ⭐ 数据来源：trace 的 `incoming` 记录（顶层已存完整 messages/tools/system）。
       ⇒ 不用再猜「发了什么」：逐条消息原文 + 工具声明都在这里。

    ⚠️ 只讲**入站**：上游返回了什么不在本视图里（用户明确说过「上游给什么我不管」）。
    """
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    top = r.get("top") or {}
    cbr = r.get("chars_by_role") or {}
    out = []
    out.append("━━ %s  opencode → 网关  (msgs=%s)" % (t, r.get("msgs_count")))
    out.append("│ model=%s  stream=%s  max_completion_tokens=%s" % (
        top.get("model"), top.get("stream"),
        top.get("max_completion_tokens", top.get("max_tokens", "无"))))
    out.append("│ 顶层字段: %s" % ", ".join(r.get("top_keys") or []))
    out.append("│ 字符分布: %s" % json.dumps(cbr, ensure_ascii=False))
    if show_tools and r.get("tools"):
        out.append("│ ── 工具声明（%d 个）──" % len(r["tools"]))
        for tdesc in r["tools"]:
            out.append("│   " + _tool_one_line(tdesc))
    if show_system and r.get("system"):
        out.append("│ ── system（%s 字）──" % r.get("system_len"))
        out.extend("│ " + ln for ln in _clip(r["system"], 400, 200).splitlines())
    msgs = r.get("messages") or []
    if msgs:
        out.append("│ ── 消息原文（最近 %d 条 / 共 %d 条）──" % (
            min(last_n, len(msgs)), len(msgs)))
        for m in msgs[-last_n:]:
            out.append("│ " + _role_line(m))
    return "\n".join(out)

def fmt_incoming_detail(r: dict, full: bool = False, last_n: int = 6) -> str:
    """⇒ **「opencode 给网关发了什么」**的详细视图（上游返回的不要）。

    ⭐ 为什么单独一个视图（2026-12-04 用户要求）：
       trace 里还有上游的思考/答复 ⇒ 用户明确说「上游给什么我不管」
       ⇒ 这一视图**只讲入站**：顶层字段 / 消息体量 / system 全文 / 最近几条消息原文 / 工具。
    """
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    top = r.get("top") or {}
    out = []
    out.append("━━ %s  opencode → 网关" % t)
    out.append("│ model=%s  stream=%s  max_completion_tokens=%s" % (
        top.get("model"), top.get("stream"),
        top.get("max_completion_tokens", top.get("max_tokens", "无"))))
    out.append("│ 顶层字段: %s" % ", ".join(r.get("top_keys") or []))
    out.append("│ 消息 %s 条，各角色体量: %s" % (
        r.get("msgs_count"),
        json.dumps(r.get("chars_by_role") or {}, ensure_ascii=False)))
    tn = r.get("tools_names") or []
    out.append("│ 工具 %d 个: %s" % (len(tn), ", ".join(tn)))
    out.append("│")
    out.append("│ ── system（客户端发来的整份提示词，%s 字）──" % r.get("system_len"))
    st = r.get("system") or ""
    out.extend("│ " + ln for ln in _clip(st, 600, 600).splitlines())
    msgs = r.get("messages") or []
    if msgs:
        out.append("│")
        out.append("│ ── 最近 %d 条消息（原文）──" % min(last_n, len(msgs)))
        for m in msgs[-last_n:]:
            txt = _msg_text(m)
            out.append("│ [%s] %s" % (m.get("role"), _clip(txt, 400, 0) if txt else "(无正文)"))
            tcs = m.get("tool_calls") or []
            if tcs:
                nm = []
                for tc in tcs:
                    fn = tc.get("function") or {}
                    nm.append("%s(%s字)" % (fn.get("name"),
                                           len(json.dumps(fn.get("arguments") or "",
                                                          ensure_ascii=False))))
                out.append("│    └ tool_calls: %s" % ", ".join(nm))
    return "\n".join(out)


def trace_mode(trace_dir: str, args) -> int:
    """⇒ **实时看具体内容**：tail trace 目录下的 upstream.jsonl。

    ⭐ 这是「日志里没给具体内容」的正解：
       · requests_in.jsonl  ⇒ 只有**结构摘要**（零正文，隐私代价≈0）
       · trace/upstream.jsonl ⇒ **全文**（入站原文 / 网关拼的提问 /
         上游思考 / 上游答复）⇒ **只写本地**，且开关默认关
    """
    path = os.path.join(trace_dir, "upstream.jsonl")
    if not os.path.exists(path):
        print("trace 还不存在：%s" % path)
        print("（网关要设 POLYMAS_TRACE_DIR=%s 才会写）" % trace_dir)
        return 1
    def show(r: dict) -> None:
        if args.sent:
            if r.get("kind") != "incoming":
                return
            print(fmt_sent(r, args.sent_msgs, args.sent_system), flush=True)
        elif args.incoming:
            if r.get("kind") != "incoming":
                return
            print(fmt_incoming_detail(r, args.full, args.last_msgs), flush=True)
        else:
            print(fmt_trace_line(r, args.full), flush=True)

    print("# %s   （Ctrl-C 退出）" % path, flush=True)
    if args.incoming:
        print("# 只看入站：opencode → 网关（上游返回已隐藏）", flush=True)
    if args.sent:
        print("# 入站正文：opencode 这次给网关发了什么（逐条消息原文 + 工具声明）", flush=True)
    if args.last:
        rows = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
        if args.incoming or args.sent:
            # ⚠️ 先按 kind 过滤再取最后 N 条 ⇒ 否则末尾若全是上游记录，
            #    「最后 1 条」会筛出 0 条（用户以为没记录）。
            rows = [r for r in rows if r.get("kind") == "incoming"]
        for r in rows[-args.last:]:
            show(r)
    if args.once:
        return 0
    with open(path, encoding="utf-8") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        while True:
            line = f.readline()
            if not line:
                time.sleep(0.4)
                try:
                    if os.path.getsize(path) < pos:
                        pos = 0
                        f.seek(0)
                except OSError:
                    pass
                continue
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            show(r)          # ⚠️ 必须走 show() ⇒ --incoming 的过滤在跟读时同样生效
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--once", action="store_true", help="不跟踪，只打印已有的")
    ap.add_argument("--errors", action="store_true", help="只看失败的")
    ap.add_argument("--follow", action="store_true", help="实时跟踪（默认行为）")
    ap.add_argument("--last", type=int, default=0, help="先打印最后 N 条")
    ap.add_argument("--in", dest="in_only", action="store_true",
                    help="看入站请求体摘要（opencode 给网关发了什么）")
    ap.add_argument("--trace", nargs="?", const=TRACE_DEFAULT, default=None,
                    metavar="DIR",
                    help="看**完整内容**的实时流（入站/网关提问/上游思考/上游答复）；"
                         "默认目录 %s" % TRACE_DEFAULT)
    ap.add_argument("--full", action="store_true",
                    help="trace 模式下打印**全文**（默认头+尾，中间省略）")
    ap.add_argument("--incoming", action="store_true",
                    help="只看**opencode 给网关发了什么**（不含上游返回）")
    ap.add_argument("--sent", action="store_true",
                    help="**入站正文**：逐条消息原文 + 工具声明（opencode 到底发了什么）")
    ap.add_argument("--sent-msgs", type=int, default=12,
                    help="--sent 模式展示最近几条消息原文（默认 12）")
    ap.add_argument("--sent-system", action="store_true",
                    help="--sent 模式同时打印 system 提示词（很长，默认不打）")
    ap.add_argument("--last-msgs", type=int, default=6,
                    help="--incoming 模式下展示最近几条消息原文（默认 6）")
    ap.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                    help="颜色：auto=终端才上色（默认）｜always=强制｜never=关闭")
    args = ap.parse_args()

    if args.trace:
        return trace_mode(args.trace, args)

    log_path = IN_LOG if args.in_only else args.log
    want_event = "incoming" if args.in_only else "request"
    fmt = fmt_in_line if args.in_only else fmt_line

    if not os.path.exists(log_path):
        print("日志还不存在：%s" % log_path)
        return 1

    def rows():
        try:
            with open(log_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    if r.get("event") != want_event:
                        continue
                    if args.errors and (int(r.get("ok") or 0) or 0):
                        continue
                    yield r
        except Exception:
            pass

    print("# %s   （Ctrl-C 退出）" % log_path, flush=True)
    if not args.in_only:
        print(HEADER, flush=True)
        print(
            _c(
                "# ⚙工具 ⓘ游标 ⇄接管 ⚠协议 ✂截断 🧠封顶 ~宽松JSON ｜ ✓成功 ✗失败 ｜ 耗时 绿<30s 黄<60s 红≥60s",
                "90",
            ),
            flush=True,
        )

    if args.last:
        for r in list(rows())[-args.last:]:
            print(fmt(r), flush=True)
    if args.once:
        return 0
    # 实时：跟到文件末尾
    with open(log_path, encoding="utf-8") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        while True:
            line = f.readline()
            if not line:
                time.sleep(0.4)
                # 文件可能被轮转（8MB）⇒ 重新定位
                try:
                    if os.path.getsize(log_path) < pos:
                        pos = 0
                        f.seek(0)
                except OSError:
                    pass
                continue
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("event") != want_event:
                continue
            if args.errors and (int(r.get("ok") or 0) or 0):
                continue
            print(fmt(r), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
