#!/usr/bin/env python3
"""polymas_log.py —— **按请求的结构化日志**（给「我想看实时日志」用）。

⭐ 为什么要有（2026-12-02 用户提问驱动）：
   网关原来**只有启动日志**（journal 里就几行）⇒ 出问题时「实时日志」里
   什么也看不到 ⇒ 只能靠猜。而这里要记的是**每个请求**发生了什么：
   选了哪个上游模型、走了哪条路、耗时多少、token 多少、有没有工具调用、成没成。

⭐⭐ **两条出口**：
   ① **stdout** ⇒ systemd 的 journal ⇒ journalctl --user -u polymas-openai.service -f
      （**人读的一行**：key=value，好 grep）
   ② **JSONL 文件** ⇒ ~/.local/share/polymas-openai/requests.jsonl（**机读**）
      ⇒ 可 tail -f、可 jq、可离线统计；超过 8MB 自动轮转（留 3 份）

⚠️ **默认不记对话内容**（只记元数据 + 长度）：
   提示词/答复可能含隐私 ⇒ 默认**不落盘**；
   调试时想要摘要 ⇒ POLYMAS_LOG_CONTENT=1（只截前 200 字）。

⚠️ **绝不记凭证**：不记 cookie / api key / 账号名。
"""
from __future__ import annotations

import json
import os
import threading
import time

#: 日志文件（可用环境变量覆盖；设 off/none/- ⇒ 只走 stdout）
PATH_ENV = "POLYMAS_LOG_FILE"
#: 内容开关（默认关 ⇒ 只记元数据）
CONTENT_ENV = "POLYMAS_LOG_CONTENT"
#: 单文件上限 + 保留份数
MAX_BYTES = 8 * 1024 * 1024
KEEP = 3

_LOCK = threading.Lock()


def default_path() -> str:
    env = (os.environ.get(PATH_ENV) or "").strip()
    if env in ("off", "none", "-"):
        return ""
    if env:
        return env
    return os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")


def content_enabled() -> bool:
    return (os.environ.get(CONTENT_ENV) or "").strip() not in ("", "0")


def _rotate(path: str) -> None:
    """⇒ 超过上限就轮转（path.1 最老，path.3 保留）。"""
    try:
        if os.path.getsize(path) < MAX_BYTES:
            return
    except OSError:
        return
    try:
        for i in range(KEEP - 1, 0, -1):
            src = "%s.%d" % (path, i)
            dst = "%s.%d" % (path, i + 1)
            if os.path.exists(src):
                os.replace(src, dst)
        os.replace(path, path + ".1")
    except OSError:
        pass


def _human(rec: dict) -> str:
    """⇒ 人读的一行（journal 里好 grep）。"""
    parts = ["[polymas-req]", time.strftime("%H:%M:%S")]
    for k, v in rec.items():
        if k in ("ts", "event"):
            continue
        if v is None or v == "":
            continue
        parts.append("%s=%s" % (k, v))
    return " ".join(parts)


def event(name: str, **fields) -> None:
    """⇒ 记一条事件（stdout + JSONL 文件）。"""
    rec = {"ts": round(time.time(), 3), "event": name}
    rec.update({k: v for k, v in fields.items() if v is not None})
    line = _human(rec)
    with _LOCK:
        try:
            print(line, flush=True)
        except Exception:
            pass
        path = default_path()
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            _rotate(path)
            with open(path, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except Exception:
            pass


def request(**fields) -> None:
    """⇒ 记一个请求（按请求日志的主入口）。"""
    event("request", **fields)


# ── 入站请求体留痕（2026-12-03 用户要「看到 opencode 给网关发了什么」）─────
#: 入站**结构摘要**日志（不含正文 ⇒ 默认可以开）
IN_PATH_ENV = "POLYMAS_REQLOG_FILE"
#: 全文开关（默认关 ⇒ 完整 body 会落盘，含用户代码/提示词 ⇒ 有隐私代价）
FULL_ENV = "POLYMAS_REQLOG_FULL"
#: 网关**只读**的顶层字段 ⇒ 其余都是「客户端发了但网关没用」
READ_KEYS = ("model", "messages", "tools", "stream")


def incoming_path() -> str:
    env = (os.environ.get(IN_PATH_ENV) or "").strip()
    if env in ("off", "none", "-"):
        return ""
    if env:
        return env
    return os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl")


def full_enabled() -> bool:
    return (os.environ.get(FULL_ENV) or "").strip() not in ("", "0")


def _shape(content) -> str:
    if isinstance(content, str):
        return "str"
    if isinstance(content, list):
        types = [str(it.get("type") or "text") for it in content
                 if isinstance(it, dict)]
        return "list[" + ",".join(types) + "]"
    if content is None:
        return "none"
    return type(content).__name__


def summarize_body(body: dict) -> dict:
    """⇒ **结构摘要**（零正文）：顶层字段 / role 序列 / content 形态 / 工具清单 / 体量。

    ⭐ 只记**形状与体量**，不记一个字的内容 ⇒ 隐私代价≈0 ⇒ 默认可以开。
    ⭐ 额外给出 `ignored_keys` ⇒ 客户端发了但**网关不读**的参数（白送的信息）。
    """
    try:
        body = body if isinstance(body, dict) else {}
        raw_msgs = body.get("messages") or []
        msgs = [m for m in raw_msgs if isinstance(m, dict)] if isinstance(raw_msgs, list) else []
        roles, shapes, chars = [], [], {}
        tool_calls_in = 0
        for m in msgs:
            role = str(m.get("role") or "?")
            roles.append(role)
            c = m.get("content")
            shapes.append(_shape(c))
            if isinstance(c, str):
                n = len(c)
            elif c:
                n = len(json.dumps(c, ensure_ascii=False))
            else:
                n = 0
            chars[role] = chars.get(role, 0) + n
            tc = m.get("tool_calls")
            if isinstance(tc, list):
                tool_calls_in += len(tc)
        raw_tools = body.get("tools") or []
        tools = [t for t in raw_tools if isinstance(t, dict)] if isinstance(raw_tools, list) else []
        names = []
        for t in tools:
            f = t.get("function") if isinstance(t.get("function"), dict) else {}
            names.append(str(f.get("name") or t.get("name") or "?"))
        top = sorted(str(k) for k in body.keys())
        out = {
            "body_bytes": len(json.dumps(body, ensure_ascii=False).encode("utf-8")),
            "top_keys": top,
            "ignored_keys": [k for k in top if k not in READ_KEYS],
            "model": str(body.get("model") or ""),
            "stream": bool(body.get("stream")),
            "agent": bool(tools),
            "tools_count": len(tools),
            "tools_names": names,
            "tools_bytes": len(json.dumps(tools, ensure_ascii=False).encode("utf-8")),
            "msgs_count": len(msgs),
            "roles": roles,
            "content_shapes": shapes,
            "chars_by_role": chars,
            "tool_calls_in": tool_calls_in,
            "tool_msgs": sum(1 for r in roles if r in ("tool", "function")),
        }
        if content_enabled():
            # 只截前 200 字（沿用现有内容开关的尺度）
            for m in msgs:
                if str(m.get("role")) in ("system", "developer", "user"):
                    c = m.get("content")
                    if isinstance(c, str) and c.strip():
                        out["preview"] = c.strip()[:200]
                        break
        return out
    except Exception:
        return {}


def _append(path: str, rec: dict) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _rotate(path)
        with open(path, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def incoming(body: dict, **extra) -> None:
    """⇒ 记一条**入站请求**（结构摘要；全文可选）。

    ⭐ 落两个文件：
      · `requests_in.jsonl`  ⇒ 每次请求一行**结构摘要**（默认开，零正文）
      · `requests_full.jsonl` ⇒ 完整 body（**仅** POLYMAS_REQLOG_FULL=1 时）
    """
    try:
        rec = {"ts": round(time.time(), 3), "event": "incoming"}
        rec.update(summarize_body(body))
        rec.update({k: v for k, v in extra.items() if v is not None})
        path = incoming_path()
        if path:
            _append(path, rec)
        if full_enabled():
            base = os.path.dirname(path) if path else os.path.expanduser(
                "~/.local/share/polymas-openai")
            _append(os.path.join(base, "requests_full.jsonl"),
                     {"ts": rec["ts"], "event": "incoming_full",
                      "body": body})
    except Exception:
        pass          # 留痕失败绝不能影响正常服务
