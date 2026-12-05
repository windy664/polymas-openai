#!/usr/bin/env python3
"""tools/upstream_harness.py —— 阶段 3a 判据共用的 Python 侧装置（**零网络**）。

⭐ 三条设计：
   ① **跑真实的 Python 函数**（_build_chat_body / _chat_events / _chat_once /
      _post_json / load_credentials / _json_or_sse / _is_auth_expired ...），
      不在判据里重写一份逻辑（否则测的是副本）。
   ② **网络绊线**：子进程里把 urlopen / subprocess.run / 所有 PO 触网入口全换成
      「立刻抛」⇒ 判据能跑完 = 全程零网络、零 ssh。
   ③ 请求形态从**真实的 urllib Request 对象**上读（capitalize 过的键名、latin-1 兜底、
      body 字节），不是我们自己拼一份。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class NetworkTripwire(RuntimeError):
    """判据期间任何触网 / ssh 企图都会变成这个异常。"""


class _Captured(Exception):
    def __init__(self, req, timeout):
        super().__init__("captured")
        self.req = req
        self.timeout = timeout


class FakeResp:
    """冒充 urlopen 的返回值：可迭代（按行）+ close()。"""

    def __init__(self, lines):
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


def lines_from_chunks(chunks):
    """把 TCP 分块还原成 readline() 语义：**只在 b"\n" 切**，残留半行留到下一块/EOF。"""
    buf = b""
    out = []
    for ch in chunks:
        buf += ch
        while True:
            i = buf.find(b"\n")
            if i < 0:
                break
            out.append(buf[: i + 1])
            buf = buf[i + 1 :]
    if buf:
        out.append(buf)
    return out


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


def patched(obj, name, value):
    return _patched(obj, name, value)


class _FakeTime:
    def __init__(self, now):
        self._now = now

    def time(self):
        return self._now

    def monotonic(self):
        return 0.0

    def sleep(self, _):
        pass


class _FakeUuidObj:
    def __init__(self, intval):
        self.int = intval


class _FakeUuid:
    def __init__(self, intval):
        self._v = _FakeUuidObj(intval)

    def uuid4(self):
        return self._v


def frozen_clock(PO, now, rand_full):
    """固定 time.time() 与 uuid.uuid4().int ⇒ 两边喂同一对值才能逐字对拍。"""
    return _Multi(
        (PO, "time", _FakeTime(now)),
        (PO, "uuid", _FakeUuid(int(rand_full))),
    )


class _Multi:
    def __init__(self, *items):
        self.items = [_patched(o, n, v) for o, n, v in items]

    def __enter__(self):
        for it in self.items:
            it.__enter__()

    def __exit__(self, *exc):
        for it in reversed(self.items):
            it.__exit__(*exc)
        return False


#: 绊线安装前的原函数（少数用例要**跑真实的** _urllib_post 才能拿到上线形态）
ORIGINALS: dict = {}


def orig(PO, name):
    if name not in ORIGINALS:
        raise AssertionError("没有 %r 的原始引用（先 install_tripwire）" % (name,))
    return ORIGINALS[name]


def make_cfg(PO):
    """Python Config() 构造期 int() 非法即抛 ValueError ⇒ 归一成 config_error。"""
    try:
        return PO.Config(), None
    except ValueError:
        return None, {"error": "config_error"}


def install_tripwire(PO):
    """把所有触网 / ssh 入口换成「立刻抛」。⚠️ 只在**子进程**里装（父进程要起 node）。"""

    def boom(*a, **kw):
        raise NetworkTripwire("NETWORK TRIPWIRE: 判据期间不许触网 / ssh")

    urllib.request.urlopen = boom
    subprocess.run = boom
    subprocess.Popen = boom
    for name in ("_urllib_post", "_urllib_get", "_urllib_post_stream",
                 "fetch_sidecar_cookies", "trigger_sidecar_session_refresh",
                 "refresh_credentials", "credentials_valid"):
        ORIGINALS[name] = getattr(PO, name)
        setattr(PO, name, boom)
    ORIGINALS["Config._fetch_school_id"] = PO.Config._fetch_school_id
    PO.Config._fetch_school_id = boom


def capture_post_request(fn):
    """跑真实的 _urllib_post，但把 urlopen 换成「捕获 Request 后立刻抛」。"""
    cap = {}

    def fake_urlopen(req, timeout=None):
        cap["req"] = req
        cap["timeout"] = timeout
        raise _Captured(req, timeout)

    with patched(urllib.request, "urlopen", fake_urlopen):
        try:
            fn()
        except _Captured:
            pass
    if "req" not in cap:
        raise AssertionError("没有捕获到 Request（_urllib_post 没走到 urlopen？）")
    return cap["req"], cap["timeout"]


# ── 各 kind 的 Python 侧实现 ───────────────────────────────────────────────


def case_body(PO, c):
    cfg, err = make_cfg(PO)
    if err:
        return err
    up = PO.Upstream(cfg)
    model = c.get("model") or PO.DEFAULT_MODEL
    clean_time = c.get("clean_time") or ""
    path = c.get("path") or "/chatim/v1/robot/chat"
    with frozen_clock(PO, int(c["now"]), c["rand_full"]):
        body = up._build_chat_body(c["app_code"], c["question"], model, clean_time)
    body_json = json.dumps(body, ensure_ascii=False)

    # stream 形态：跑**真实的** _chat_events（打桩 _urllib_post_stream 捕获参数）
    cap = {}

    def fake_stream(url, b, headers, timeout):
        cap.update(url=url, body=b, headers=headers, timeout=timeout)
        return FakeResp([])

    with patched(PO, "_urllib_post_stream", fake_stream):
        list(up._chat_events(body, c.get("timeout")))

    # post 形态：跑**真实的** _urllib_post（urlopen 打桩捕获 Request）
    real_post = orig(PO, "_urllib_post")
    req, post_timeout = capture_post_request(
        lambda: real_post(PO.CLOUD_API + path, body, up._headers(), cfg.timeout)
    )
    return {
        "body": body_json,
        "stream_url": cap["url"],
        "stream_headers": [[k, v] for k, v in cap["headers"].items()],
        "stream_timeout": cap["timeout"],
        "post_url": req.full_url,
        "post_method": req.method,
        "post_data": req.data.decode("utf-8") if req.data is not None else None,
        "post_headers": [[k, v] for k, v in req.headers.items()],
        "post_timeout": post_timeout,
    }


def _sse_lines(c):
    return lines_from_chunks([bytes.fromhex(h) for h in (c.get("chunks_hex") or [])])


def case_sse(PO, c):
    cfg, err = make_cfg(PO)
    if err:
        return err
    up = PO.Upstream(cfg)
    lines = _sse_lines(c)

    def fake_stream(url, body, headers, timeout):
        return FakeResp(lines)

    with patched(PO, "_urllib_post_stream", fake_stream):
        try:
            evs = list(up._chat_events({}, c.get("timeout")))
        except AttributeError:
            return {"error": "non_dict_payload"}
    return {"events": [[k, t] for k, t in evs]}


def case_chat_once(PO, c):
    cfg, err = make_cfg(PO)
    if err:
        return err
    up = PO.Upstream(cfg)
    lines = _sse_lines(c)

    def fake_stream(url, body, headers, timeout):
        return FakeResp(lines)

    with patched(PO, "_urllib_post_stream", fake_stream):
        try:
            answer, reasoning, events = up._chat_once({}, c.get("timeout"))
        except AttributeError:
            return {"error": "non_dict_payload"}
    return {"answer": answer, "reasoning": reasoning, "events": events}


def case_decode(PO, c):
    return {"text": bytes.fromhex(c["bytes_hex"]).decode("utf-8", "replace")}


def case_splitlines(PO, c):
    return {"lines": c["text"].splitlines()}


def case_unquote(PO, c):
    return {"text": urllib.parse.unquote(c["text"])}


def case_sysprompt(PO, c):
    return {"text": PO._system_prompt()}


def case_timeout(PO, c):
    cfg, err = make_cfg(PO)
    if err:
        return err
    return {"timeouts": [cfg.timeout_for(n) for n in (c.get("prompt_chars") or [])]}


def case_cookie_file(PO, c, tmp):
    m = PO.load_cookie_file(os.path.join(tmp, c["cookie_file"]))
    return {"mapping": json.dumps(m, ensure_ascii=False)}


def case_cookie_value(PO, c):
    return {"value": PO._cookie_value(c["cookie"], c["name"])}


def case_jwt_field(PO, c):
    return {"value": PO._jwt_field(c["token"], c["field"])}


def case_uinfo_field(PO, c):
    try:
        return {"value": PO._uinfo_field(c["uinfo"], c["field"])}
    except AttributeError:
        return {"error": "non_dict_payload"}


def case_auth_expired(PO, c):
    d = json.loads(c["obj_json"])
    return {"expired": PO._is_auth_expired(d)}


def case_json_or_sse(PO, c):
    raw = bytes.fromhex(c["raw_hex"]) if "raw_hex" in c else c.get("raw")
    return {"obj": json.dumps(PO._json_or_sse(raw), ensure_ascii=False)}


def case_post_json(PO, c):
    cfg, err = make_cfg(PO)
    if err:
        return err
    up = PO.Upstream(cfg)
    body = json.loads(c["body_json"])
    queue = [{"status": r["status"], "raw": bytes.fromhex(r["raw_hex"])}
             for r in (c.get("responses") or [])]
    calls = {"n": 0, "refresh": 0}

    def fake_post(url, b, headers, timeout, raw=False):
        i = min(calls["n"], len(queue) - 1) if queue else None
        calls["n"] += 1
        if i is None:
            return (0, {}, b"")
        return (queue[i]["status"], {}, queue[i]["raw"])

    def fake_refresh(self):
        calls["refresh"] += 1
        return bool(c.get("refresh"))

    with patched(PO, "_urllib_post", fake_post), \
            patched(PO.Upstream, "_refresh_credentials", fake_refresh):
        d = up._post_json(c["path"], body)
    return {"result": json.dumps(d, ensure_ascii=False),
            "calls": calls["n"], "refresh_calls": calls["refresh"]}


def case_creds(PO, c, tmp):
    cfg, err = make_cfg(PO)
    if err:
        return err
    sidecar_args = []

    def fake_sidecar(ssh, container):
        sidecar_args.extend([ssh, container])
        return dict(c.get("sidecar") or {})

    # ⚠️ Python 的 load_credentials 自己会写 cookie 文件 ⇒ 必须确认落在合成临时目录
    if c.get("write_cookie_file") and not cfg.cookie_file.startswith(tmp):
        raise AssertionError("拒绝写非合成目录的 cookie 文件: %s" % cfg.cookie_file)

    def _call():
        try:
            msg = cfg.load_credentials()
        except SystemExit as e:
            return {"error": str(e), "error_kind": "credentials_missing"}
        except AttributeError:
            return {"error": "non_dict_payload"}
        return {
            "message": msg,
            "cred_source": cfg.cred_source,
            "cookie": cfg.cookie,
            "token": cfg.token,
            "zhsuid": cfg.zhsuid,
            "user_nid": cfg.user_nid,
            "cas_token": cfg.cas_token,
            "school_id": cfg.school_id,
            "sidecar_args": sidecar_args,
        }

    with patched(PO, "fetch_sidecar_cookies", fake_sidecar):
        if c.get("fetch_school_id"):
            with patched(PO.Config, "_fetch_school_id",
                         lambda self: c["fetch_school_id"]):
                return _call()
        return _call()


def run_case(PO, c, tmp):
    kind = c["kind"]
    if kind == "body":
        return case_body(PO, c)
    if kind == "sse":
        return case_sse(PO, c)
    if kind == "chat_once":
        return case_chat_once(PO, c)
    if kind == "decode":
        return case_decode(PO, c)
    if kind == "splitlines":
        return case_splitlines(PO, c)
    if kind == "unquote":
        return case_unquote(PO, c)
    if kind == "sysprompt":
        return case_sysprompt(PO, c)
    if kind == "timeout":
        return case_timeout(PO, c)
    if kind == "cookie_file":
        return case_cookie_file(PO, c, tmp)
    if kind == "cookie_value":
        return case_cookie_value(PO, c)
    if kind == "jwt_field":
        return case_jwt_field(PO, c)
    if kind == "uinfo_field":
        return case_uinfo_field(PO, c)
    if kind == "auth_expired":
        return case_auth_expired(PO, c)
    if kind == "json_or_sse":
        return case_json_or_sse(PO, c)
    if kind == "post_json":
        return case_post_json(PO, c)
    if kind == "creds":
        return case_creds(PO, c, tmp)
    raise AssertionError("未知用例 kind: %r" % (kind,))


def import_gateway():
    """纪律②：先 isolate_state，再导 polymas_openai（导它会连带导一堆模块）。"""
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import isolate_state  # noqa: F401
    sys.path.insert(0, REPO)
    import polymas_openai as PO  # noqa: E402
    return PO
