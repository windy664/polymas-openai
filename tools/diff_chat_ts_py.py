#!/usr/bin/env python3
"""tools/diff_chat_ts_py.py —— 阶段 4b-3 **非流式正文**对拍。

⭐ 不起真服务器：Python 侧用**假 wfile** 驱动真实的 do_POST（走完非流式分支），
   网关换成**用例里写死的桩**（split_model / is_auto / resolve_auto / resolve / ask …），
   TS 侧跑纯函数 handlePostEarly + handleChatNonStream。
   ⇒ 逐字节对拍：status / headers / body + **每一条** LOG.request 字段（含顺序）
     + LOG.incoming + SPEED.record + gw._trace + 桩的调用入参 + ENV 的调用入参。

⭐ 时钟冻结：time.time() 按 now_seq 逐次弹出（两边消耗顺序必须一致），
   time.localtime() 也消耗一次（_now_stamp 用它）⇒ 与 TS 的 nowStamp(now) 对齐。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time as _real_time
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIX = os.path.join(REPO, "tools", "fixtures", "chat_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "server", "chat.ts")

ENV_KEYS = ("POLYMAS_CLEAN_TIME", "POLYMAS_AGENT_LANE_MODEL", "POLYMAS_COMPACT_LITE",
            "POLYMAS_FORWARD_SYSTEM", "POLYMAS_INJECT_ENV", "POLYMAS_COURSE")

# ── 独立硬编码期望（**不引用被测模块**）──────────────────────────────────
EXPECT_STATUS = {
    "plain_basic": 200,
    "plain_reasoning": 200,
    "agent_call": 200,
    "agent_text": 200,
    "compact_on": 200,
    "auto_throw": 502,
    "resolve_throw": 502,
    "ask_throw": 502,
    "seam_bad_json": 400,
    "seam_tools_str": 400,
    "seam_401": 401,
    "seam_404": 404,
}
#: Python 侧**必须抛**（连接被重置）
EXPECT_RAISED = ("msg_nondict", "msg_nondict_agent", "msg_nondict_compact",
                 "msg_nondict_lane", "msg_string", "msg_dict")
#: **已知偏差**（两边形状都要钉住）
EXPECT_DIVERGE = {"seam_nonobj": ("TS 回 400 bad json；Python AttributeError（连接被重置）")}
EXPECT_DIVERGE_TS_STATUS = 400
EXPECT_FINISH = {
    "plain_basic": "stop",
    "agent_text": "stop",
    "agent_call": "tool_calls",
    "agent_call_two": "tool_calls",
    "agent_call_wrapped": "tool_calls",
    "compact_on": "stop",
}
EXPECT_KIND = {"compact_on": "summary", "compact_on_lead_ws": "summary",
               "compact_on_py_ws": "summary", "compact_last_user_empty": "summary"}
EXPECT_AUTO = {"lane_takeover": 2, "auto_ok": 1, "plain_basic": 0,
               "lane_off": 0, "lane_no_tool_history": 0}
EXPECT_UPSTREAM = {"upstream_default": "deepseek-v4.1-flash",
                   "upstream_explicit": "my-model",
                   "lane_takeover": "lane-model"}
EXPECT_TOOL_CALLS = {"agent_call": 1, "agent_call_two": 2, "agent_text": 0,
                     "plain_basic": 0}
EXPECT_CT = {"ct_off": 0, "ct_agent_on": 1, "ct_agent_plain": 0,
             "ct_always_plain": 1, "ct_bogus": 0, "ct_upper": 1}
EXPECT_SPEED_OK = {"plain_empty_answer": False, "plain_blank_answer": False,
                   "plain_basic": True, "agent_call": True}
EXPECT_CALL_ID = {"agent_call": "call_0_1700000000123456789"}


class CI(dict):
    """大小写不敏感的 header 表（Python 的 HTTPMessage 就是这样）"""

    def get(self, k, d=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return d


class _FakeTime:
    """PO.time 的替身：time() 按 seq 逐次弹出；localtime() 也消耗一次。"""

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


def _new_cap(api_key):
    return {
        "api_key": api_key,
        "log_fields": [],
        "incoming": [],
        "speed": [],
        "traces": [],
        "gw_calls": {"resolve_auto": [], "resolve": [], "ask": [], "clean_time": []},
        "env_calls": [],
    }


def run_one(PO, LOG, fx, c):
    class FakeHandler(PO.Handler):
        def __init__(self, gw, path, headers, body):
            self.gw = gw
            self.path = path
            self.headers = headers
            self.rfile = io.BytesIO(body)
            self.wfile = io.BytesIO()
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
    PO.time = _FakeTime(fx["now_seq"], fx["now_ns"])
    try:
        h.do_POST()
    except Exception:  # noqa: BLE001 —— Python 侧冒出去的异常（连接被重置）
        raised = True
    finally:
        PO.time = old_time
        LOG.request, LOG.incoming = old_req, old_inc
        PO.SPEED.REGISTRY.record = old_rec
        PO.ENV.extract_client_facts = old_facts
        PO.ENV.render = old_render
        PO.ENV.detect = old_detect
        os.environ.clear()
        os.environ.update(old_environ)

    out = {
        "raised": raised,
        "status": None if raised else h.status,
        "headers": [] if raised else [list(x) for x in h.sent],
        "body_hex": "" if raised else h.wfile.getvalue().hex(),
        "log_fields": cap["log_fields"],
        "incoming": cap["incoming"],
        "speed": cap["speed"],
        "traces": cap["traces"],
        "gw_calls": cap["gw_calls"],
        "env_calls": cap["env_calls"],
    }
    return out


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


FIELDS = ("status", "headers", "body_hex", "log_fields", "incoming",
          "speed", "traces", "gw_calls", "env_calls")


def _body_json(rec):
    h = rec.get("body_hex") or ""
    return json.loads(bytes.fromhex(h).decode("utf-8")) if h else None


def _log_dict(rec, idx=-1):
    lf = rec.get("log_fields") or []
    if not lf:
        return None
    return dict(lf[idx])


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/server/chat.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("chat 用例 %d 条" % len(cases))

    work = "/tmp/polymas-chat-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--chat-cases", FIX], capture_output=True, cwd=REPO)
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
            # 两边都抛 ⇒ 其余捕获也必须一致（抛在哪一步是可观测的）
            for k in FIELDS[3:]:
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
        body = _body_json(pr)
        if body is not None:
            if cid in EXPECT_FINISH:
                got = body["choices"][0]["finish_reason"]
                if got != EXPECT_FINISH[cid]:
                    indep_bad += 1
                    print("✗ 硬编码 finish_reason 不符 %s: 期望 %r 实际 %r"
                          % (cid, EXPECT_FINISH[cid], got))
            if cid in EXPECT_CALL_ID:
                got = body["choices"][0]["message"]["tool_calls"][0]["id"]
                if got != EXPECT_CALL_ID[cid]:
                    indep_bad += 1
                    print("✗ 硬编码 tool_call id 不符 %s: 期望 %r 实际 %r"
                          % (cid, EXPECT_CALL_ID[cid], got))
            if cid == "plain_basic":
                ch = body["choices"][0]["message"]
                if ch.get("role") != "assistant" or "reasoning_content" in ch:
                    indep_bad += 1
                    print("✗ 硬编码 message 形状不符 %s: %r" % (cid, ch))
            if cid == "plain_reasoning" and not body["choices"][0]["message"].get(
                    "reasoning_content"):
                indep_bad += 1
                print("✗ plain_reasoning 应当带 reasoning_content")
            if cid == "plain_decor":
                ch = body["choices"][0]["message"]
                if "（AI生成）" in (ch.get("content") or ""):
                    indep_bad += 1
                    print("✗ plain_decor 正文里的平台装饰没剥掉")
                if "（AI生成）" in (ch.get("reasoning_content") or ""):
                    indep_bad += 1
                    print("✗ plain_decor 思考里的平台装饰没剥掉")
            # ── 只对「成功包」做外壳/usage 断言
            if "choices" in body:
                if body.get("id") != "chatcmpl-polymas" or body.get("object") != "chat.completion":
                    indep_bad += 1
                    print("✗ 响应外壳 id/object 不符 %s: %r" % (cid, body))
                u = body.get("usage") or {}
                if sorted(u.keys()) != ["completion_tokens", "prompt_tokens", "total_tokens"]:
                    indep_bad += 1
                    print("✗ usage 键集不符 %s: %r" % (cid, sorted(u.keys())))
                if u.get("total_tokens") != (u.get("prompt_tokens", 0)
                                              + u.get("completion_tokens", 0)):
                    indep_bad += 1
                    print("✗ usage total 不等于 in+out %s: %r" % (cid, u))
            elif "error" in body:
                if not isinstance(body["error"], (dict, str)):
                    indep_bad += 1
                    print("✗ 错误响应形状不对 %s: %r" % (cid, body))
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
        sp = pr.get("speed") or []
        if cid in EXPECT_SPEED_OK and sp:
            if sp[-1]["ok"] != EXPECT_SPEED_OK[cid]:
                indep_bad += 1
                print("✗ 硬编码 speed.ok 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_SPEED_OK[cid], sp[-1]["ok"]))
        if cid in ("ask_throw", "ask_throw_long", "ask_throw_agent"):
            if not sp or sp[-1]["ok"] is not False:
                indep_bad += 1
                print("✗ %s 失败时必须记一条 ok=False 的 speed" % cid)
        # 外壳：Content-Length 必须等于实际字节数
        if pr.get("status") is not None and not pr.get("raised"):
            hdr = dict(pr.get("headers") or [])
            n = len(bytes.fromhex(pr.get("body_hex") or ""))
            if hdr.get("Content-Type") != "application/json; charset=utf-8":
                indep_bad += 1
                print("✗ Content-Type 不符 %s: %r" % (cid, hdr.get("Content-Type")))
            if hdr.get("Content-Length") != str(n):
                indep_bad += 1
                print("✗ Content-Length 与实际字节数不符 %s: 头 %r 实际 %d"
                      % (cid, hdr.get("Content-Length"), n))

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
