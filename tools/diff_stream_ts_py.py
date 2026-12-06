#!/usr/bin/env python3
"""tools/diff_stream_ts_py.py —— 阶段 4b-4 **流式正文**对拍。

⭐ 不起真服务器：Python 侧用**假 wfile**（记录每一次 write / flush，可按序号抛 BrokenPipe）
   驱动真实的 do_POST 流式分支；网关换成**用例里写死的桩**（ask_stream 的事件序列、
   断在第几次写、心跳打在哪）。TS 侧跑 handleChatStream + 假 sink。
   ⇒ 逐字节对拍：status / headers / **全部写出的字节** / flush 次数 / close_connection
     + 每一条 LOG.request 字段（含顺序）+ SPEED.record + gw._trace + 桩的调用入参。

⭐ 时钟：帧函数各读一次 now() ⇒ 两边消耗序列必须完全一致（判据就靠这个抓
   「少读 / 多读一次时钟」）。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import builtins
import io
import json
import os
import subprocess
import sys
import time as _real_time
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIX = os.path.join(REPO, "tools", "fixtures", "stream_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "server", "stream.ts")

ENV_KEYS = ("POLYMAS_CLEAN_TIME", "POLYMAS_AGENT_LANE_MODEL", "POLYMAS_COMPACT_LITE",
            "POLYMAS_FORWARD_SYSTEM", "POLYMAS_INJECT_ENV", "POLYMAS_COURSE",
            "POLYMAS_HEARTBEAT", "POLYMAS_STREAM_EMPTY_GUARD")

# ── 独立硬编码期望（**不引用被测模块**）──────────────────────────────────
# ⚠️ HTTP 状态码：流式分支的头**已经发出**（`send_response(200)` 在 try 之前）
#    ⇒ 上游炸 / 空答复 / 客户端断开**都改不了 HTTP 状态码**，只改**日志**里的 status。
#    （2026-12-06 首跑抓到自己写错：曾把 502/499 当成 HTTP 状态码）
EXPECT_STATUS = {
    "s_plain_basic": 200, "s_agent_text": 200, "s_agent_call": 200,
    "s_compact": 200, "s_empty_no_events": 200, "s_empty_blank": 200,
    "s_empty_guard_off": 200, "s_empty_agent": 200, "s_up_raise": 200,
    "s_up_raise_mid": 200, "s_gone_early": 200, "s_gone_mid": 200,
    "s_gone_reset": 200, "s_auto_throw": 502, "s_resolve_throw": 502,
    "s_seam_bad_json": 400, "s_seam_tools_str": 400, "s_seam_401": 401,
    "s_seam_404": 404,
}
# ⭐ 日志里的 status 才是 502 / 499 的落点（头已发出 ⇒ HTTP 只能 200）
EXPECT_LOG_STATUS = {
    "s_empty_no_events": 502, "s_empty_blank": 502, "s_empty_agent": 502,
    "s_up_raise": 502, "s_up_raise_mid": 502,
    "s_gone_early": 499, "s_gone_mid": 499, "s_gone_reset": 499,
    "s_plain_basic": 200, "s_agent_call": 200, "s_empty_guard_off": 200,
}
# ⚠️ 前置段早退的 502 日志**没有** stream 字段（Python 源码里就没传这个 kwarg）
EXPECT_NO_STREAM_FIELD = ("s_auto_throw", "s_resolve_throw")
EXPECT_RAISED = ("s_msg_nondict", "s_msg_string")
EXPECT_DIVERGE = {"s_seam_nonobj": "TS 回 400 bad json；Python AttributeError（连接被重置）"}
EXPECT_DIVERGE_TS_STATUS = 400
EXPECT_CLOSED_TRUE = ("s_plain_basic", "s_agent_call", "s_up_raise", "s_gone_early",
                      "s_empty_no_events", "s_compact")
EXPECT_CLOSED_FALSE = ("s_auto_throw", "s_resolve_throw", "s_seam_bad_json",
                       "s_seam_401", "s_seam_404")
EXPECT_FINISH = {"s_plain_basic": "stop", "s_agent_text": "stop",
                 "s_agent_call": "tool_calls", "s_agent_call_two": "tool_calls",
                 "s_compact": "stop", "s_up_raise": "stop"}
EXPECT_KIND = {"s_compact": "summary", "s_compact_reasoning": "summary",
               "s_agent_call": "calls", "s_agent_text": "text",
               "s_plain_basic": ""}
EXPECT_AUTO = {"s_lane_takeover": 2, "s_auto_ok": 1, "s_plain_basic": 0}
EXPECT_UPSTREAM = {"s_upstream_default": "deepseek-v4.1-flash",
                   "s_lane_takeover": "lane-model"}
EXPECT_TOOL_CALLS = {"s_agent_call": 1, "s_agent_call_two": 2, "s_agent_text": 0}
EXPECT_CT = {"s_ct_agent": 1, "s_ct_always": 1, "s_plain_basic": 0}
EXPECT_LOG_OK = {"s_plain_basic": 1, "s_up_raise": 0, "s_gone_early": 0,
                 "s_empty_no_events": 0}
EXPECT_ERROR_HAS = {
    "s_up_raise": "RuntimeError: 上游 500",
    "s_up_raise_mid": "ValueError: 中途炸",
    "s_empty_no_events": "empty_answer",
    "s_gone_early": "client_gone: BrokenPipeError",
    "s_gone_reset": "client_gone: ConnectionResetError",
}
EXPECT_SPEED_OK = {"s_plain_basic": True, "s_empty_blank": False,
                   "s_agent_call": True, "s_agent_empty_answer": False}
EXPECT_FRAME_COUNT = {
    "s_plain_basic": 4,          # content + finish + usage + [DONE]
    "s_plain_hold_exact64": 4,   # 64 不触发 head ⇒ 只有 tail
    "s_plain_hold_65": 5,        # head(1) + tail(64)
    "s_plain_hold_63": 4,
    "s_plain_reasoning": 6,      # 2 reasoning + content + finish + usage + [DONE]
}
EXPECT_HB_CALLS = {"s_hb_off": [], "s_hb_zero": [], "s_hb_bad_env": [],
                   "s_hb_on_plain": [5.0], "s_hb_on_agent": [3.0]}


class CI(dict):
    def get(self, k, d=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return d


class _FakeTime:
    def __init__(self, seq, ns):
        self._seq = seq
        self._i = 0
        self._ns = ns

    def time(self):
        v = self._seq[min(self._i, len(self._seq) - 1)]
        self._i += 1
        return v

    def localtime(self, t=None):
        if t is None:
            t = self.time()
        return _real_time.localtime(t)

    def time_ns(self):
        return int(self._ns)

    def __getattr__(self, name):
        return getattr(_real_time, name)


def _mk_exc(spec):
    cls = type(spec["py"], (Exception,), {})
    return cls(spec["msg"])


def _new_cap(api_key):
    return {
        "api_key": api_key,
        "log_fields": [], "incoming": [], "speed": [], "traces": [],
        "gw_calls": {"resolve_auto": [], "resolve": [], "ask": [],
                      "ask_stream": [], "clean_time": []},
        "env_calls": [], "hb_calls": [],
    }


def run_one(PO, LOG, fx, c):
    break_at = c.get("break_at_write") or 0
    break_py = c.get("break_py") or "BrokenPipeError"
    break_msg = c.get("break_msg") or "Broken pipe"

    class FakeW:
        def __init__(self):
            self.chunks = []
            self.flushes = 0
            self.n = 0

        def write(self, raw):
            self.n += 1
            if break_at and self.n == break_at:
                raise getattr(builtins, break_py)(break_msg)
            self.chunks.append(bytes(raw))

        def flush(self):
            self.flushes += 1

    class FakeHandler(PO.Handler):
        def __init__(self, gw, path, headers, body):
            self.gw = gw
            self.path = path
            self.headers = headers
            self.rfile = io.BytesIO(body)
            self.wfile = FakeW()
            self.status = None
            self.sent = []
            self.close_connection = False

        def send_response(self, code, *a):
            self.status = code

        def send_header(self, k, v):
            self.sent.append((k, v))

        def end_headers(self):
            pass

    cap = _new_cap(c.get("api_key") or "")
    spec = c["gw"]

    class StubGw:
        def __init__(self):
            self.cfg = types.SimpleNamespace(api_key=cap["api_key"])

        def _v(self, name):
            v = spec.get(name)
            if v is None:
                raise AssertionError("未配置的 gw 方法: %s" % name)
            if isinstance(v, dict) and "raise" in v:
                raise RuntimeError(v["raise"])
            return v

        def upstream_models(self, course=""):
            return []

        def split_model(self, s):
            return tuple(self._v("split_model"))

        def is_auto(self, s):
            return bool(self._v("is_auto"))

        def _course_model_codes(self, course):
            return list(self._v("course_model_codes"))

        def _split_course_only(self, model):
            return self._v("split_course_only")

        def courses(self):
            return self._v("courses")

        def resolve_auto(self, model, agent_mode=False, prompt_chars=0,
                         force_lane=False):
            cap["gw_calls"]["resolve_auto"].append(
                [model, bool(agent_mode), prompt_chars, bool(force_lane)])
            return tuple(self._v("resolve_auto_lane" if force_lane
                                 else "resolve_auto"))

        def resolve(self, course):
            cap["gw_calls"]["resolve"].append(course)
            self._v("resolve")
            return {"ok": True}

        def ask(self, course, question, model):
            cap["gw_calls"]["ask"].append([course, question, model])
            a, r = self._v("ask")
            return a, r

        def ask_stream(self, course, question, model):
            # ⚠️ 生成器：函数体**第一次 next() 才跑**（TS 侧必须同样惰性）
            cap["gw_calls"]["ask_stream"].append([course, question, model])
            evs = c.get("ask_stream")
            if isinstance(evs, dict) and "raise" in evs:
                raise _mk_exc(evs["raise"])
            evs = evs or []
            raise_at = c.get("ask_stream_raise_at")
            for i, ev in enumerate(evs):
                if raise_at is not None and i == raise_at:
                    raise _mk_exc(c["ask_stream_raise"])
                yield (ev[0], ev[1])
            if raise_at is not None and raise_at >= len(evs):
                raise _mk_exc(c["ask_stream_raise"])

        def set_clean_time(self, ct):
            cap["gw_calls"]["clean_time"].append(ct)
            self._v("set_clean_time")

        def _trace(self, kind, text, extra):
            cap["traces"].append({"kind": kind, "text": text,
                                   "extra": json.dumps(extra, ensure_ascii=False)})

    old_req, old_inc = LOG.request, LOG.incoming
    LOG.request = lambda **kw: cap["log_fields"].append(list(kw.items()))
    LOG.incoming = lambda req, agent=0: cap["incoming"].append(
        [agent, json.dumps(req, ensure_ascii=False)])
    old_rec = PO.SPEED.REGISTRY.record

    def _rec(model, seconds, ok=True, tool_ok=None, prompt_chars=0):
        cap["speed"].append({"model": model, "seconds": seconds, "ok": ok,
                              "tool_ok": tool_ok, "prompt_chars": prompt_chars})

    PO.SPEED.REGISTRY.record = _rec
    old_facts, old_render, old_detect = (PO.ENV.extract_client_facts,
                                          PO.ENV.render, PO.ENV.detect)

    def _facts(sys_text):
        cap["env_calls"].append({"sys_text": sys_text})
        if c.get("facts_raise"):
            raise RuntimeError(c["facts_raise"])
        return fx["facts"]

    PO.ENV.extract_client_facts = _facts
    PO.ENV.render = lambda f, cc: fx["rendered"]
    PO.ENV.detect = lambda: fx["caps"]
    old_hb = PO._with_heartbeat

    def _fake_hb(gen, on_hb, interval):
        # ⚠️ 生成器：hb_calls 的追加也必须惰性（TS 侧同样）
        cap["hb_calls"].append(float(interval))
        after = c.get("heartbeats_after") or []
        for i, item in enumerate(gen):
            yield item
            if on_hb and (i + 1) in after:
                on_hb()

    PO._with_heartbeat = _fake_hb

    old_environ = dict(os.environ)
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    for k, v in (c.get("env") or {}).items():
        os.environ[k] = v

    body_bytes = (c.get("body") or "").encode("utf-8")
    headers = c.get("headers") or {"Content-Length": str(len(body_bytes))}
    h = FakeHandler(StubGw(), c.get("path") or "/v1/chat/completions",
                    CI(headers), body_bytes)
    raised = False
    old_time = PO.time
    # ⚠️ per-case 时钟覆盖（判 0.0 的 falsy 语义用）
    PO.time = _FakeTime(c.get("now_seq") or fx["now_seq"], fx["now_ns"])
    try:
        h.do_POST()
    except Exception:  # noqa: BLE001
        raised = True
    finally:
        PO.time = old_time
        LOG.request, LOG.incoming = old_req, old_inc
        PO.SPEED.REGISTRY.record = old_rec
        PO.ENV.extract_client_facts = old_facts
        PO.ENV.render = old_render
        PO.ENV.detect = old_detect
        PO._with_heartbeat = old_hb
        os.environ.clear()
        os.environ.update(old_environ)

    return {
        "raised": raised,
        "status": None if raised else h.status,
        "headers": [] if raised else [list(x) for x in h.sent],
        "body_hex": "" if raised else b"".join(h.wfile.chunks).hex(),
        "flushes": h.wfile.flushes,
        "closed": bool(h.close_connection),
        "log_fields": cap["log_fields"],
        "incoming": cap["incoming"],
        "speed": cap["speed"],
        "traces": cap["traces"],
        "gw_calls": cap["gw_calls"],
        "env_calls": cap["env_calls"],
        "hb_calls": cap["hb_calls"],
    }


def py_side(out_path: str) -> int:
    import frames_harness as F

    PO, LOG, _TOK, _H = F.import_all()
    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        try:
            out[c["id"]] = run_one(PO, LOG, fx, c)
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = {"_py_exc": "%s: %s" % (type(e).__name__, e)}
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=True))
    return 0


FIELDS = ("status", "headers", "body_hex", "flushes", "closed", "log_fields",
          "incoming", "speed", "traces", "gw_calls", "env_calls", "hb_calls")


def _frames(rec):
    """把 SSE 响应体拆成 data: 帧（[DONE] 单独算一个）"""
    raw = bytes.fromhex(rec.get("body_hex") or "").decode("utf-8")
    out = []
    for part in raw.split("\n\n"):
        if not part:
            continue
        if part.startswith("data: "):
            body = part[6:]
            out.append("[DONE]" if body == "[DONE]" else json.loads(body))
        else:
            out.append({"_raw": part})
    return out


def _log_dict(rec, idx=-1):
    lf = rec.get("log_fields") or []
    return dict(lf[idx]) if lf else None


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/server/stream.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("stream 用例 %d 条" % len(cases))

    work = "/tmp/polymas-stream-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--stream-cases", FIX], capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:6000])
        return 1
    ts = json.loads(proc.stdout.decode("utf-8"))

    bad, indep_bad, cover = 0, 0, {}
    for c in cases:
        cid = c["id"]
        for t in (c.get("covers") or []):
            cover[t] = cover.get(t, 0) + 1
        pr, tr = py.get(cid), ts.get(cid)
        if pr is None or tr is None:
            bad += 1
            print("✗ 缺条目 %s (PY=%s TS=%s)" % (cid, pr is not None, tr is not None))
            continue
        if "_py_exc" in pr:
            bad += 1
            print("✗ Python 侧装置异常 %s: %s" % (cid, pr["_py_exc"]))
            continue

        if cid in EXPECT_DIVERGE:
            if not pr.get("raised"):
                bad += 1
                print("✗ %s 预期 Python 冒异常，实际没抛" % cid)
            if tr.get("raised") or tr.get("status") != EXPECT_DIVERGE_TS_STATUS:
                bad += 1
                print("✗ %s 预期 TS 回 %d，实际 %r"
                      % (cid, EXPECT_DIVERGE_TS_STATUS, tr.get("status")))
            cover["known_divergence"] = cover.get("known_divergence", 0) + 1
            continue

        if bool(pr.get("raised")) != bool(tr.get("raised")):
            bad += 1
            print("✗ 抛异常不一致 %s: PY=%s TS=%s"
                  % (cid, pr.get("raised"), tr.get("raised")))
            continue
        if pr.get("raised"):
            for k in FIELDS[5:]:
                if pr.get(k) != tr.get(k):
                    bad += 1
                    print("✗ TS≠PY（抛异常路径）%s 字段 %s" % (cid, k))
                    print("   PY=%r" % (pr.get(k),))
                    print("   TS=%r" % (tr.get(k),))
            continue

        for k in FIELDS:
            if pr.get(k) != tr.get(k):
                bad += 1
                print("✗ TS≠PY %s 字段 %s" % (cid, k))
                print("   PY=%r" % (pr.get(k),))
                print("   TS=%r" % (tr.get(k),))

        # ── ② 独立硬编码期望 ──
        if cid in EXPECT_STATUS and pr.get("status") != EXPECT_STATUS[cid]:
            indep_bad += 1
            print("✗ 硬编码状态码不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_STATUS[cid], pr.get("status")))
        if cid in EXPECT_RAISED and not pr.get("raised"):
            indep_bad += 1
            print("✗ 硬编码预期 Python 抛异常 %s，实际没抛" % cid)
        if cid in EXPECT_CLOSED_TRUE and not pr.get("closed"):
            indep_bad += 1
            print("✗ %s 应当 close_connection=True" % cid)
        if cid in EXPECT_CLOSED_FALSE and pr.get("closed"):
            indep_bad += 1
            print("✗ %s 不应当 close_connection" % cid)
        hdr = dict(pr.get("headers") or [])
        if pr.get("closed"):
            if hdr.get("Content-Type") != "text/event-stream; charset=utf-8":
                indep_bad += 1
                print("✗ SSE Content-Type 不符 %s: %r" % (cid, hdr.get("Content-Type")))
            if hdr.get("Cache-Control") != "no-cache" or hdr.get("Connection") != "close":
                indep_bad += 1
                print("✗ SSE 头不符 %s: %r" % (cid, hdr))
            if cid in EXPECT_FRAME_COUNT:
                fr = _frames(pr)
                if len(fr) != EXPECT_FRAME_COUNT[cid]:
                    indep_bad += 1
                    print("✗ 硬编码帧数不符 %s: 期望 %d 实际 %d (%r)"
                          % (cid, EXPECT_FRAME_COUNT[cid], len(fr),
                           [f if f == "[DONE]" else "…" for f in fr]))
            if cid in EXPECT_FINISH:
                fin = [f for f in _frames(pr)
                       if isinstance(f, dict) and f.get("choices")
                       and f["choices"] and f["choices"][0].get("finish_reason")]
                got = fin[-1]["choices"][0]["finish_reason"] if fin else None
                if got != EXPECT_FINISH[cid]:
                    indep_bad += 1
                    print("✗ 硬编码 finish_reason 不符 %s: 期望 %r 实际 %r"
                          % (cid, EXPECT_FINISH[cid], got))
                if len(fin) != 1:
                    indep_bad += 1
                    print("✗ %s 应当只有**一个** finish_reason，实际 %d 个" % (cid, len(fin)))
            if cid in ("s_empty_no_events", "s_empty_blank", "s_empty_agent",
                       "s_empty_with_events", "s_empty_agent_events"):
                raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
                if "上游这一轮没有返回任何内容" not in raw:
                    indep_bad += 1
                    print("✗ %s 应当给客户端写空答复说明" % cid)
            if cid == "s_empty_guard_off":
                raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
                if "上游这一轮没有返回任何内容" in raw:
                    indep_bad += 1
                    print("✗ s_empty_guard_off 不应当写说明（开关关了）")
            if cid in ("s_up_raise", "s_up_raise_mid", "s_up_raise_agent"):
                raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
                if "[上游错误]" not in raw:
                    indep_bad += 1
                    print("✗ %s 应当给客户端写 [上游错误] 帧" % cid)
            if cid in ("s_gone_early", "s_gone_mid", "s_gone_reset", "s_gone_agent"):
                raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
                if "[上游错误]" in raw:
                    indep_bad += 1
                    print("✗ %s 客户端断开时**不应当**写错误帧" % cid)
            if cid in ("s_plain_basic", "s_agent_text", "s_agent_call", "s_compact"):
                raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
                if not raw.endswith("data: [DONE]\n\n"):
                    indep_bad += 1
                    print("✗ %s 响应体应当以 data: [DONE] 结尾" % cid)
        lg = _log_dict(pr)
        if lg is not None:
            if cid in EXPECT_KIND and lg.get("kind") != EXPECT_KIND[cid]:
                indep_bad += 1
                print("✗ 硬编码 kind 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_KIND[cid], lg.get("kind")))
            if cid in EXPECT_AUTO and lg.get("auto") != EXPECT_AUTO[cid]:
                indep_bad += 1
                print("✗ 硬编码 auto 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_AUTO[cid], lg.get("auto")))
            if cid in EXPECT_UPSTREAM and lg.get("upstream") != EXPECT_UPSTREAM[cid]:
                indep_bad += 1
                print("✗ 硬编码 upstream 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_UPSTREAM[cid], lg.get("upstream")))
            if cid in EXPECT_TOOL_CALLS and lg.get("tool_calls") != EXPECT_TOOL_CALLS[cid]:
                indep_bad += 1
                print("✗ 硬编码 tool_calls 数不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_TOOL_CALLS[cid], lg.get("tool_calls")))
            if cid in EXPECT_CT and lg.get("ct") != EXPECT_CT[cid]:
                indep_bad += 1
                print("✗ 硬编码 ct 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_CT[cid], lg.get("ct")))
            if cid in EXPECT_LOG_OK and lg.get("ok") != EXPECT_LOG_OK[cid]:
                indep_bad += 1
                print("✗ 硬编码 ok 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_LOG_OK[cid], lg.get("ok")))
            if cid in EXPECT_ERROR_HAS:
                want = EXPECT_ERROR_HAS[cid]
                got = lg.get("error") or ""
                if want not in got:
                    indep_bad += 1
                    print("✗ 硬编码 error 不符 %s: 期望含 %r 实际 %r"
                          % (cid, want, got))
            if cid in EXPECT_LOG_STATUS and lg.get("status") != EXPECT_LOG_STATUS[cid]:
                indep_bad += 1
                print("✗ 硬编码日志 status 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_LOG_STATUS[cid], lg.get("status")))
            if cid in EXPECT_NO_STREAM_FIELD:
                if "stream" in lg:
                    indep_bad += 1
                    print("✗ %s 前置段 502 日志不应当带 stream 字段，实际 %r"
                          % (cid, lg.get("stream")))
            elif lg.get("stream") != 1:
                indep_bad += 1
                print("✗ 流式日志的 stream 必须是 1：%s=%r" % (cid, lg.get("stream")))
        sp = pr.get("speed") or []
        if cid in EXPECT_SPEED_OK and sp:
            if sp[-1]["ok"] != EXPECT_SPEED_OK[cid]:
                indep_bad += 1
                print("✗ 硬编码 speed.ok 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_SPEED_OK[cid], sp[-1]["ok"]))
        if cid in EXPECT_HB_CALLS and pr.get("hb_calls") != EXPECT_HB_CALLS[cid]:
            indep_bad += 1
            print("✗ 硬编码心跳调用不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_HB_CALLS[cid], pr.get("hb_calls")))
        if cid in ("s_hb_on_plain", "s_hb_on_agent"):
            raw = bytes.fromhex(pr["body_hex"]).decode("utf-8")
            if ": keep-alive" not in raw:
                indep_bad += 1
                print("✗ %s 应当写出 SSE 心跳注释帧" % cid)

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
