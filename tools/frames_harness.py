#!/usr/bin/env python3
"""tools/frames_harness.py —— 阶段 4a 判据共用的 Python 侧装置（**零网络**）。

⭐ 跑的是**真实的** Python 函数（polymas_openai._openai_* / to_openai_stream /
   _with_heartbeat、polymas_tokens.*、polymas_log.*），不在判据里重写一份逻辑。

⭐ 三件事必须做对：
   ① **网络绊线**（复用 upstream_harness.install_tripwire）⇒ 判据能跑完 = 零网络
   ② **冻结时钟**：帧的 `created` 是 int(time.time())、日志的 ts / strftime 也读时钟
      ⇒ 不冻结就永远对不上
   ③ **心跳不靠真 sleep**：把 queue / threading / time 换成脚本化的假实现，
      由判据**手动驱动**静默期（Python 的 worker 同步跑完 ⇒ 顺序完全确定）

⚠️ 纪律②：先 isolate_state 再导网关（import_gateway 已含）。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import time as _real_time
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

#: 日志层会读的环境变量（判据必须让 Python 侧看到的与 TS 侧**完全一致**）
RELEVANT_ENV = (
    "POLYMAS_LOG_FILE", "POLYMAS_LOG_CONTENT",
    "POLYMAS_REQLOG_FILE", "POLYMAS_REQLOG_FULL", "HOME",
)


def import_all():
    """⇒ (PO, L, T, H)；已装网络绊线。"""
    import upstream_harness as H

    PO = H.import_gateway()
    H.install_tripwire(PO)
    import polymas_log as L  # noqa: E402
    import polymas_tokens as T  # noqa: E402
    return PO, L, T, H


# ── 冻结时钟 ────────────────────────────────────────────────────────────────

class _FrozenTime:
    """PO.time 的替身：time() 固定，其余属性透传给真 time 模块。"""

    def __init__(self, now):
        self._now = now

    def time(self):
        # ⚠️ 心跳用例把 _now 换成可变时钟 dict（要手动推进静默期）
        n = self._now
        return n["t"] if isinstance(n, dict) else n

    def __getattr__(self, name):
        return getattr(_real_time, name)


class _LogTime(_FrozenTime):
    """polymas_log.time 的替身：额外固定 strftime（等价于 strftime(fmt, localtime(now))）。"""

    def strftime(self, fmt, *args):
        if args:
            return _real_time.strftime(fmt, *args)
        return _real_time.strftime(fmt, _real_time.localtime(self._now))


class _patched:
    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value
        self.old = None

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)
        return self.value

    def __exit__(self, *exc):
        setattr(self.obj, self.name, self.old)
        return False


# ── 输入生成（TS 侧逐字镜像）────────────────────────────────────────────────

def resolve_text(c):
    if isinstance(c.get("answer"), str):
        return c["answer"]
    g = c.get("gen")
    if g:
        if g["kind"] == "repeat":
            return g["unit"] * g["count"]
        if g["kind"] == "lines":
            return (g["line"] + g["newline"]) * g["count"]
        raise AssertionError("未知 gen: %r" % (g,))
    return ""


# ── 心跳：脚本化队列 + 假时钟（**不靠真 sleep**）────────────────────────────

def run_heartbeat_case(PO, c):
    items = c.get("items") or []
    raise_at = c.get("raise_at")
    interval = c["interval"]
    empties_before = c.get("empties_before") or []
    poll = c.get("poll", 0.5)
    hb_on = c.get("on_heartbeat", True) is not False
    clock = {"t": c.get("t0", 1000)}
    trace = []
    hb = {"n": 0}
    puts = []
    state = {"idx": 0, "left": None}

    class _Empty(Exception):
        pass

    class _Q:
        def __init__(self, maxsize=None):
            pass

        def put(self, x):
            puts.append(x)

        def get(self, timeout=None):
            if state["idx"] >= len(puts):
                clock["t"] += poll
                raise _Empty()
            if state["left"] is None:
                state["left"] = (empties_before[state["idx"]]
                                 if state["idx"] < len(empties_before) else 0)
            if state["left"] > 0:
                state["left"] -= 1
                clock["t"] += poll
                raise _Empty()
            state["left"] = None
            x = puts[state["idx"]]
            state["idx"] += 1
            return x

    class _Thread:
        """同步跑完 worker ⇒ puts 的顺序完全确定（真线程会引入竞态）。"""

        def __init__(self, target=None, daemon=None, name=None):
            self._t = target

        def start(self):
            self._t()

    fake_queue = types.SimpleNamespace(Queue=_Q, Empty=_Empty)
    fake_threading = types.SimpleNamespace(Thread=_Thread)

    def mk_gen():
        for i, it in enumerate(items):
            if raise_at is not None and i == raise_at:
                raise ValueError(c.get("raise_msg") or "boom")
            yield it

    def on_hb():
        hb["n"] += 1
        trace.append("hb")

    old_q = sys.modules.get("queue")
    old_th = sys.modules.get("threading")
    sys.modules["queue"] = fake_queue
    sys.modules["threading"] = fake_threading
    yielded = []
    try:
        with _patched(PO, "time", _FrozenTime.__new__(_FrozenTime)):
            PO.time._now = clock  # time() 返回可变的假时钟
            try:
                for it in PO._with_heartbeat(mk_gen(), on_hb if hb_on else None, interval):
                    trace.append("i:" + str(it))
                    yielded.append(it)
            except Exception as e:  # noqa: BLE001
                trace.append("e:%s: %s" % (type(e).__name__, e))
    finally:
        sys.modules["queue"] = old_q
        sys.modules["threading"] = old_th
    return {"trace": trace, "yielded": yielded, "heartbeats": hb["n"]}


# ── 帧 ──────────────────────────────────────────────────────────────────────

def run_frames_case(PO, c, now):
    kind = c["kind"]
    try:
        with _patched(PO, "time", _FrozenTime(now)):
            if kind == "chunk":
                return {"hex": PO._openai_chunk(c["piece"], bool(c.get("reasoning"))).hex()}
            if kind == "done":
                return {"hex": PO._openai_done().hex()}
            if kind == "finish":
                return {"hex": PO._openai_finish(c["reason"]).hex()}
            if kind == "usage":
                return {"hex": PO._openai_usage_chunk(json.loads(c["value_json"])).hex()}
            if kind == "tool_call":
                return {"hex": PO._openai_tool_call_chunk(
                    c["index"], c.get("call_id") or "",
                    c.get("name") or "", c.get("arguments") or "").hex()}
            if kind == "stream":
                answer = resolve_text(c)
                frames = PO.to_openai_stream(answer)
                found = re.findall(r"[\s\S]{1,40}", answer)
                used = found or [answer]
                return {
                    "frames_hex": [f.hex() for f in frames],
                    "piece_count": len(used),
                    "piece_lens": [len(x) for x in used],
                    "input_len": len(answer),
                }
            if kind == "dump":
                return {"dumped": json.dumps(json.loads(c["value_json"]), ensure_ascii=False)}
            if kind == "encode":
                return {"bytes_hex": c["text"].encode("utf-8").hex()}
            if kind == "heartbeat":
                return run_heartbeat_case(PO, c)
        raise AssertionError("未知用例 kind: %r" % (kind,))
    except Exception as e:  # noqa: BLE001
        return {"error": "%s: %s" % (type(e).__name__, e)}


# ── token ───────────────────────────────────────────────────────────────────

def run_tokens_case(T, c):
    kind = c["kind"]
    try:
        if kind == "estimate":
            return {"value": T.estimate_tokens(c.get("text"))}
        if kind == "estimate_of":
            return {"value": T.estimate_tokens_of(c.get("parts") or [])}
        if kind == "usage_for":
            return {"dumped": json.dumps(
                T.usage_for(c.get("prompt"), c.get("completion")), ensure_ascii=False)}
        raise AssertionError("未知用例 kind: %r" % (kind,))
    except Exception as e:  # noqa: BLE001
        return {"error": "%s: %s" % (type(e).__name__, e)}


# ── 日志 ────────────────────────────────────────────────────────────────────

def case_env(fx, c, d):
    env = dict(fx.get("base_env") or {})
    env.update(c.get("env") or {})
    return {k: str(v).replace("__DIR__", d) for k, v in env.items()}


def _apply_cap(cap):
    """让**真实的** reasoning_cap() 返回指定值：改 polymas_agent 的常量 / 阻断导入。"""
    if cap is None:
        sys.modules["polymas_agent"] = None  # import 会抛 ImportError ⇒ cap 0
        return
    sys.modules.pop("polymas_agent", None)
    import polymas_agent as A
    A.MAX_REASONING_CHARS = cap


def _restore_cap(saved):
    if saved is None:
        sys.modules.pop("polymas_agent", None)
    else:
        sys.modules["polymas_agent"] = saved


def run_log_case(L, fx, c, tmp):
    kind = c["kind"]
    cid = c["id"]
    d = os.path.join(tmp, cid)
    now = c.get("now", 1700000000.0)
    old_environ = dict(os.environ)
    saved_agent = sys.modules.get("polymas_agent")
    try:
        env = case_env(fx, c, d)
        for k in RELEVANT_ENV:
            os.environ.pop(k, None)
        for k, v in env.items():
            if k in RELEVANT_ENV:
                os.environ[k] = v
        with _patched(L, "time", _LogTime(now)):
            if kind == "default_path":
                return {"path": L.default_path()}
            if kind == "content_enabled":
                return {"value": L.content_enabled()}
            if kind == "full_enabled":
                return {"value": L.full_enabled()}
            if kind == "incoming_path":
                return {"path": L.incoming_path()}
            if kind == "scale":
                return {"text": L._scale(json.loads(c["value_json"]))}
            if kind == "shape":
                return {"text": L._shape(json.loads(c["value_json"]))}
            if kind == "human":
                _apply_cap(c.get("cap"))
                return {"line": L._human(json.loads(c["rec_json"]))}
            if kind == "rotate":
                shutil.rmtree(d, ignore_errors=True)
                os.makedirs(d, exist_ok=True)
                for name, content in (c.get("files") or {}).items():
                    io.open(os.path.join(d, name), "w", encoding="utf-8").write(content)
                old_mb, old_k = L.MAX_BYTES, L.KEEP
                L.MAX_BYTES, L.KEEP = c["max_bytes"], c["keep"]
                try:
                    L._rotate(os.path.join(d, c["target"]))
                finally:
                    L.MAX_BYTES, L.KEEP = old_mb, old_k
                return {"listing": {f: os.path.getsize(os.path.join(d, f))
                                    for f in sorted(os.listdir(d))}}
            if kind in ("event", "request"):
                shutil.rmtree(d, ignore_errors=True)
                os.makedirs(d, exist_ok=True)
                _apply_cap(c.get("cap"))
                lines = []
                fields = json.loads(c["fields_json"]) if c.get("fields_json") else {}
                had_print = "print" in L.__dict__
                old_print = L.__dict__.get("print")
                L.print = lambda s, **kw: lines.append(s)
                try:
                    if kind == "request":
                        L.request(**fields)
                    else:
                        L.event(c["name"], **fields)
                finally:
                    if had_print:
                        L.print = old_print
                    else:
                        L.__dict__.pop("print", None)
                p = L.default_path()
                fh = io.open(p, "rb").read().hex() if (p and os.path.exists(p)) else None
                return {"stdout": lines, "file_hex": fh}
            if kind == "summarize":
                return {"dumped": json.dumps(
                    L.summarize_body(json.loads(c["body_json"])), ensure_ascii=False)}
            if kind == "incoming":
                shutil.rmtree(d, ignore_errors=True)
                os.makedirs(d, exist_ok=True)
                extra = json.loads(c["extra_json"]) if c.get("extra_json") else {}
                L.incoming(json.loads(c["body_json"]), **extra)

                def rh(name):
                    p = os.path.join(d, name)
                    return io.open(p, "rb").read().hex() if os.path.exists(p) else None

                return {"in_hex": rh("requests_in.jsonl"),
                        "full_hex": rh("requests_full.jsonl")}
        raise AssertionError("未知用例 kind: %r" % (kind,))
    except Exception as e:  # noqa: BLE001
        return {"error": "%s: %s" % (type(e).__name__, e)}
    finally:
        _restore_cap(saved_agent)
        os.environ.clear()
        os.environ.update(old_environ)
