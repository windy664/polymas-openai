#!/usr/bin/env python3
"""tools/diff_http_ts_py.py —— 阶段 4b-2 的**响应外壳对拍**（GET 路由 / 鉴权 / POST 早退）。

⭐ 不起真服务器：Python 侧用**假 wfile** 驱动真实的 do_GET / do_POST，
   TS 侧跑纯函数 ⇒ 逐字节对拍 status / headers / body，零网络、不占端口。

⭐ 不早退的 POST 用例：Python 的 do_POST 没有「早退返回」，会一路走下去
   ⇒ 判据在 `gw.split_model`（唯一未被 try 包住的点）放哨兵，
     捕获后记 status=None（= 进入了正文流程，4b-3/4b-4 才搬）。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import types

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIX = os.path.join(REPO, "tools", "fixtures", "http_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "server", "handler.ts")
DQ = chr(34)

ENV_KEYS = ("POLYMAS_CLEAN_TIME", "POLYMAS_AGENT_LANE_MODEL",
            "POLYMAS_STREAM_EMPTY_GUARD")

# ── 独立硬编码期望（不引用被测模块）──────────────────────────────────────
EXPECT_BODY = {
    "g_404": "{" + DQ + "error" + DQ + ": " + DQ + "not found" + DQ + "}",
    "g_404_query": "{" + DQ + "error" + DQ + ": " + DQ + "not found" + DQ + "}",
    "g_root": "{" + DQ + "error" + DQ + ": " + DQ + "not found" + DQ + "}",
    "p_404": "{" + DQ + "error" + DQ + ": " + DQ + "not found" + DQ + "}",
    "p_badjson": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "bad json" + DQ + "}}",
    "p_tools_str": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "p_auth_401": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "无效的 API key" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "m_throw": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "boom" + DQ + "}}",
    "e_throw": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "env boom" + DQ + "}}",
    "p_cl_short": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "bad json" + DQ + "}}",
    "p_badutf8": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "bad json" + DQ + "}}",
    "p_stream_empty_list": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "p_stream_zero": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "p_stream_emptystr": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "p_stream_str0": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
    "p_stream_obj": "{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
        + DQ + "tools 必须是数组" + DQ + ", " + DQ + "type" + DQ + ": "
        + DQ + "invalid_request_error" + DQ + "}}",
}
EXPECT_STATUS = {
    "g_404": 404, "p_404": 404, "p_badjson": 400, "p_tools_str": 400,
    "p_auth_401": 401, "m_throw": 500, "e_throw": 500,
    "a_diag_open": 200, "a_diag_env": 200, "a_health_open": 200,
    "h_default": 200, "m_plain": 200, "e_ok": 200,
    "p_cl_short": 400, "p_badutf8": 400,
    "p_stream_empty_list": 400, "p_stream_zero": 400,
    "p_stream_emptystr": 400, "p_stream_str0": 400, "p_stream_obj": 400,
}
#: 进入正文流程（4b-3/4b-4 才搬）⇒ status 必须是 None
EXPECT_ENTERED = ("p_ok", "p_empty", "p_no_cl", "p_tools_null", "p_tools_empty",
                   "p_astral", "p_auth_ok", "p_auth_lower", "p_auth_pad",
                   "p_cl_neg", "p_cl_big", "p_cl_pad", "p_cl_underscore")
#: Python 侧**冒异常**（`int(Content-Length)` 失败 ⇒ 连接被重置）
EXPECT_RAISED = ("p_cl_abc", "p_cl_hex", "p_cl_empty", "p_cl_float")
#: **已知偏差**（两边都要钉住形状，不许静默放过）
#: Python: json.loads 成功但不是 dict ⇒ req.get() AttributeError ⇒ 连接被重置
#: TS    : 回 400 bad json（记入 docs/TS侧待修清单-2026-12-05.md）
EXPECT_DIVERGE = ("p_nonobj_list", "p_nonobj_str", "p_nonobj_num")
EXPECT_DIVERGE_TS_STATUS = 400
EXPECT_DIVERGE_TS_BODY = ("{" + DQ + "error" + DQ + ": {" + DQ + "message" + DQ + ": "
                           + DQ + "bad json" + DQ + "}}")
EXPECT_LOG = {
    "p_tools_str": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 1},
    "p_tools_dict": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
    "p_tools_str_nostream": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
    "p_stream_empty_list": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
    "p_stream_zero": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
    "p_stream_emptystr": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
    "p_stream_str0": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 1},
    "p_stream_obj": {"status": 400, "ok": 0, "error": "tools 必须是数组", "stream": 0},
}
EXPECT_MODES = {
    "h_default": ("off", "off"),
    "h_env": ("tool-history", "always"),
    "h_bogus": ("off", "off"),
    "h_upper": ("tool-history", "agent"),
}


class _Enter(Exception):
    """哨兵：Python 侧走到了正文流程（split_model 之前都没早退）"""


class CI(dict):
    """大小写不敏感的 header 表（Python 的 HTTPMessage 就是这样）"""

    def get(self, k, d=None):
        for kk, vv in self.items():
            if kk.lower() == k.lower():
                return vv
        return d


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

    api_key = c.get("api_key", fx.get("api_key") or "")
    throw_models = c.get("throw_models", fx.get("throw_models") or False)
    throw_env = c.get("throw_env", fx.get("throw_env") or False)

    class StubGw:
        def __init__(self):
            self.cfg = types.SimpleNamespace(api_key=api_key)

        def upstream_models(self, course=""):
            if throw_models:
                raise RuntimeError(fx.get("throw_models_msg") or "boom")
            return fx["models"]

        def set_clean_time(self, ct):
            pass

        def _trace(self, *a, **k):
            pass

        def split_model(self, s):
            raise _Enter()

    captured = {}
    old_req, old_inc = LOG.request, LOG.incoming
    LOG.request = lambda **kw: captured.update(kw)
    LOG.incoming = lambda *a, **k: None
    old_fresh = PO.FRESH.freshness
    PO.FRESH.freshness = lambda pid=None: fx["freshness"]
    old_report = PO.ENV.report

    def _rep():
        if throw_env:
            raise RuntimeError(fx.get("throw_env_msg") or "env boom")
        return fx["env_report"]

    PO.ENV.report = _rep
    old_environ = dict(os.environ)
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    for k, v in (c.get("env") or {}).items():
        os.environ[k] = v

    raw_body = (bytes.fromhex(c["body_hex"]) if c.get("body_hex")
                else (c.get("body") or "").encode("utf-8"))
    h = FakeHandler(StubGw(), c["path"], CI(c.get("headers") or {}), raw_body)
    entered = False
    raised = False
    try:
        if c["method"] == "GET":
            h.do_GET()
        else:
            h.do_POST()
    except _Enter:
        entered = True
    except Exception:  # noqa: BLE001 —— Python 侧冒出去的异常（连接被重置）
        raised = True
    finally:
        LOG.request, LOG.incoming = old_req, old_inc
        PO.FRESH.freshness = old_fresh
        PO.ENV.report = old_report
        os.environ.clear()
        os.environ.update(old_environ)

    if raised:
        return {"raised": True, "status": None, "headers": [], "body_hex": "",
                "log_fields": captured or None}
    if entered:
        return {"raised": False, "status": None, "headers": [], "body_hex": "",
                "log_fields": captured or None}
    return {"raised": False, "status": h.status, "headers": [list(x) for x in h.sent],
            "body_hex": h.wfile.getvalue().hex(),
            "log_fields": captured or None}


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


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/server/handler.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("HTTP 用例 %d 条" % len(cases))

    work = "/tmp/polymas-http-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--http-cases", FIX], capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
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
            print("✗ Python 侧异常 %s: %s" % (cid, pr["_py_exc"]))
            continue
        py_raised = bool(pr.get("raised"))
        ts_raised = bool(tr.get("raised"))
        if cid in EXPECT_DIVERGE:
            # 已知偏差：两边形状都要钉死
            if not py_raised:
                bad += 1
                print("✗ %s 预期 Python 冒异常，实际没抛" % cid)
            if ts_raised or tr.get("status") != EXPECT_DIVERGE_TS_STATUS:
                bad += 1
                print("✗ %s 预期 TS 回 %d，实际 %r"
                      % (cid, EXPECT_DIVERGE_TS_STATUS, tr.get("status")))
            else:
                got = bytes.fromhex(tr.get("body_hex") or "").decode("utf-8")
                if got != EXPECT_DIVERGE_TS_BODY:
                    bad += 1
                    print("✗ %s TS 响应体不符: %r" % (cid, got))
            cover["known_divergence"] = cover.get("known_divergence", 0) + 1
            continue
        if py_raised or ts_raised:
            if py_raised != ts_raised:
                bad += 1
                print("✗ 抛异常不一致 %s: PY=%s TS=%s"
                      % (cid, py_raised, ts_raised))
            continue
        for k in ("status", "headers", "body_hex", "log_fields"):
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
        if cid in EXPECT_ENTERED and pr.get("status") is not None:
            indep_bad += 1
            print("✗ %s 应当进入正文流程（status=None），实际 %r" % (cid, pr.get("status")))
        if cid in EXPECT_BODY:
            got = bytes.fromhex(pr["body_hex"]).decode("utf-8") if pr.get("body_hex") else ""
            if got != EXPECT_BODY[cid]:
                indep_bad += 1
                print("✗ 硬编码响应体不符 %s: 期望 %r 实际 %r" % (cid, EXPECT_BODY[cid], got))
        if cid in EXPECT_LOG and pr.get("log_fields") != EXPECT_LOG[cid]:
            indep_bad += 1
            print("✗ 硬编码日志字段不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_LOG[cid], pr.get("log_fields")))
        if cid in EXPECT_MODES and pr.get("body_hex"):
            body = json.loads(bytes.fromhex(pr["body_hex"]).decode("utf-8"))
            want_lane, want_ct = EXPECT_MODES[cid]
            if (body.get("agent_lane_mode"), body.get("clean_time_mode")) != (want_lane, want_ct):
                indep_bad += 1
                print("✗ 硬编码 mode 不符 %s: 期望 %r 实际 %r"
                      % (cid, (want_lane, want_ct),
                         (body.get("agent_lane_mode"), body.get("clean_time_mode"))))
        # 所有 JSON 响应的外壳形状
        if pr.get("status") is not None and not pr.get("raised"):
            hdr = dict(pr.get("headers") or [])
            body_len = len(bytes.fromhex(pr.get("body_hex") or ""))
            if hdr.get("Content-Type") != "application/json; charset=utf-8":
                indep_bad += 1
                print("✗ Content-Type 不符 %s: %r" % (cid, hdr.get("Content-Type")))
            if hdr.get("Content-Length") != str(body_len):
                indep_bad += 1
                print("✗ Content-Length 与实际字节数不符 %s: 头 %r 实际 %d"
                      % (cid, hdr.get("Content-Length"), body_len))

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
