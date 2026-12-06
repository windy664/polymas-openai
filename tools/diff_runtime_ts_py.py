#!/usr/bin/env python3
"""tools/diff_runtime_ts_py.py —— 阶段 5d-1「Gateway 运行时层」的对拍。

⭐ Python 侧是**黄金标准**：用 Gateway.__new__ 造半构造网关，
   时钟（time.time）/ TRACE_MAX_BYTES / cfg / up 全部注入，
   **不打上游、不碰 8402、不读凭证**。
⭐ trace 用**真目录**（临时根目录，逐用例一个子目录，两边各自 seed）——
   比 mock open 更能抓到「文件已创建但为空」这类细节。
⭐ 异常**只比类名**（两边文案不同是正常的）。
⭐ 比**序列化后的文本**（不是解析后的对象）⇒ dict 键序差异也能抓到。
"""
from __future__ import annotations

import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tools", "fixtures", "runtime_cases.json")
sys.path.insert(0, REPO)

import polymas_openai as G  # noqa: E402

SEEDED = set()
TMP = ""


class MockUp:
    """_forward_clean_time 眼里的上游客户端（只有 set_clean_time 是可选的）"""

    def __init__(self, mode, state):
        self.state = state
        if mode == "ok":
            self.set_clean_time = self._ok
        elif mode == "notcallable":
            self.set_clean_time = "x"
        elif mode == "raises":
            self.set_clean_time = self._raise
        # "missing" ⇒ 不定义 set_clean_time

    def _ok(self, v):
        self.state["calls"].append(v)

    def _raise(self, _v):
        raise RuntimeError("up 炸了")


def make_cfg(spec):
    spec = spec or {}
    c = G.Config.__new__(G.Config)
    mode = spec.get("mode", "real")
    if mode == "real":
        c.timeout = spec.get("timeout", 120)
        c.timeout_long = spec.get("timeout_long", 600)
        c.timeout_long_chars = spec.get("timeout_long_chars", 60000)
    elif mode == "ret":
        v = spec.get("value")
        c.timeout_for = lambda _x: v
        c.timeout_long_chars = spec.get("timeout_long_chars", 60000)
    elif mode == "raise":
        def _boom(_x):
            raise RuntimeError("cfg 炸了")
        c.timeout_for = _boom
        c.timeout_long_chars = spec.get("timeout_long_chars", 60000)
    else:
        raise ValueError("未知 cfg mode: %r" % (mode,))
    return c


def make_gw(w, state):
    gw = G.Gateway.__new__(G.Gateway)
    gw._up_fails = 0
    gw._up_timeouts = 0
    gw._up_fail_at = 0.0
    gw._trace_lock = threading.Lock()
    gw._agents = {}
    gw._course_models = {}
    gw.cfg = make_cfg(w.get("cfg"))
    if (w.get("tls_init") or "none") == "empty":
        gw._tls = threading.local()
    mode = w.get("up_setter") or "no_up"
    if mode != "no_up":
        gw.up = MockUp(mode, state)
    return gw


def trace_root(cid, w):
    d = ((w.get("trace") or {}).get("dir")) or ""
    return os.path.join(TMP, cid, d)


def seed(cid, w):
    if cid in SEEDED:
        return
    SEEDED.add(cid)
    tr = w.get("trace") or {}
    case_root = os.path.join(TMP, cid)
    shutil.rmtree(case_root, ignore_errors=True)
    os.makedirs(case_root, exist_ok=True)
    root = os.path.join(case_root, tr.get("dir") or "")
    if tr.get("dir_is_file"):
        with io.open(root, "w", encoding="utf-8") as f:
            f.write("我是个文件，不是目录")
        return
    # ⚠️ **只有要预置文件时才建 trace 目录** —— 否则 os.makedirs 的作用会被 seed 掩盖
    #    （2026-12-06 变异测试：tw_no_makedirs 因此逃逸）
    seed_dirs = tr.get("seed_dirs") or []
    seed_files = tr.get("seed") or {}
    if not seed_dirs and not seed_files:
        return
    os.makedirs(root, exist_ok=True)
    for n in seed_dirs:
        os.makedirs(os.path.join(root, n), exist_ok=True)
    for n, t in seed_files.items():
        with io.open(os.path.join(root, n), "w", encoding="utf-8") as f:
            f.write(t)


def list_dir(root):
    out = {}
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for n in names:
        f = os.path.join(root, n)
        if os.path.isdir(f):
            out[n] = "!DIR"
            continue
        try:
            with io.open(f, encoding="utf-8") as fh:
                out[n] = fh.read()
        except Exception:
            out[n] = "!UNREADABLE"
    return out


def run_op(gw, name, arg, w, cid, state):
    if name == "breaker_fail":
        to, soft, now = arg
        real = G.time.time
        G.time.time = lambda: float(now)
        try:
            gw._breaker_fail(timeout=to, soft=soft)
        finally:
            G.time.time = real
        return None
    if name == "breaker_open":
        real = G.time.time
        G.time.time = lambda: float(arg)
        try:
            return gw._breaker_open()
        finally:
            G.time.time = real
    if name == "breaker_ok":
        gw._breaker_ok()
        return None
    if name == "breaker_error":
        e = gw._breaker_error()
        return {"cls": type(e).__name__, "msg": str(e)}
    if name == "breaker_state":
        return {"fails": gw._up_fails, "timeouts": gw._up_timeouts,
                "fail_at": gw._up_fail_at}
    if name == "timeout_for":
        return gw._timeout_for(arg)
    if name == "cfg_timeout_for":
        return gw.cfg.timeout_for(arg)
    if name == "long_ctx":
        return gw._long_ctx(arg)
    if name == "trace_max_bytes":
        # ⚠️ 判据侧照抄 Python 那一行表达式（TRACE_MAX_BYTES 是 import 期常量，
        #    没法在不改模块的前提下按用例重算）
        return int(arg or 256 * 1024 * 1024)
    if name == "set_clean_time":
        gw.set_clean_time(arg)
        return None
    if name == "take_clean_time":
        return gw._take_clean_time()
    if name == "forward_clean_time":
        state["calls"] = []
        gw._forward_clean_time(arg)
        return list(state["calls"])
    if name == "reset_stream_events":
        gw._reset_stream_events()
        return None
    if name == "note_stream_event":
        kind, text = arg
        gw._note_stream_event(kind, text)
        return None
    if name == "take_stream_events":
        return [list(t) for t in gw.take_stream_events()]
    if name == "trace":
        kind, text, now = arg[0], arg[1], arg[2]
        extra = arg[3] if len(arg) > 3 else None
        seed(cid, w)
        tr = w.get("trace") or {}
        d = tr.get("dir") or ""
        gw.cfg.trace_dir = os.path.join(TMP, cid, d) if d else ""
        G.TRACE_MAX_BYTES = tr.get("max_bytes", 256 * 1024 * 1024)
        real = G.time.time
        G.time.time = lambda: float(now)
        try:
            gw._trace(kind, text, extra)
        finally:
            G.time.time = real
        return list_dir(trace_root(cid, w))
    raise ValueError("未知 op: %s" % name)


def norm(v):
    """异常只留类名（两边文案不同是正常的）。"""
    if isinstance(v, dict) and "__err__" in v:
        inner = v["__err__"]
        py = inner.get("py") if isinstance(inner, dict) else str(inner)
        return {"__err__": {"py": py}}
    return v


REQUIRED_TAGS = [
    "breaker", "fails_threshold", "timeouts_threshold", "mixed", "truthy",
    "ok_keeps_fail_at", "refresh_cooldown",
    "timeout", "to_real", "threshold_zero", "threshold_neg", "threshold_one",
    "to_nan", "to_inf", "cfg_bool_cmp", "nan_truthy",
    "cfg_nonint",
    "cfg_bad_cmp", "cfg_none_cmp", "cfg_list_cmp", "cfg_float_cmp",
    "to_ret", "to_raise",
    "long_ctx", "lc_real", "lc_small", "lc_cfg", "lc_cfg_bool",
    "trace_max_bytes",
    "clean_time", "ct_basic", "ct_tls_empty", "ct_falsy", "ct_nonstr",
    "forward_ok", "forward_missing", "forward_notcallable",
    "forward_raises", "forward_no_up",
    "stream_events", "ev_basic", "ev_truncate", "ev_kind_nonstr",
    "ev_text_nonstr", "ev_reset", "ev_ws_python",
    "trace", "tr_off", "tr_basic", "tr_append", "tr_rotate",
    "tr_rotate_exact", "tr_rotate_over", "tr_rotate_overwrite", "tr_extra",
    "tr_extra_empty", "tr_extra_none", "tr_extra_nondict", "tr_text_nonstr",
    "tr_kind_nonstr", "tr_ts", "tr_unicode_ctrl", "tr_lone_surrogate",
    "tr_dir_is_file", "tr_rotate_dir",
]


# ── 独立硬编码期望（纪律①：**不引用**被测模块的任何常量表）─────────────
#    结构：{用例 id: {op 下标: 期望值}}。值是 2026-12-06 按 Python 源码逐条推出来的，
#    **不是**从被测模块或对拍输出里取的。
BRK_MSG_3_0 = ("上游暂时不可用（连续失败 3 次 / 超时 0 次，60s 内不再重试）。"
               "这是 polymas 侧的网络/服务问题，不是请求本身的问题；"
               "稍等一会儿再试，或先用 aixueban 那个网关。")
BRK_MSG_0_6 = ("上游暂时不可用（连续失败 0 次 / 超时 6 次，60s 内不再重试）。"
               "这是 polymas 侧的网络/服务问题，不是请求本身的问题；"
               "稍等一会儿再试，或先用 aixueban 那个网关。")
BRK_MSG_0_0 = ("上游暂时不可用（连续失败 0 次 / 超时 0 次，60s 内不再重试）。"
               "这是 polymas 侧的网络/服务问题，不是请求本身的问题；"
               "稍等一会儿再试，或先用 aixueban 那个网关。")

EXPECT_RUNTIME = {
    # ── 熔断 ──
    "br_fails_threshold": {
        0: {"fails": 0, "timeouts": 0, "fail_at": 0.0},
        1: False, 3: False, 6: False,
        4: {"fails": 1, "timeouts": 0, "fail_at": 1000.0},
        8: True, 9: True, 10: False, 11: False,
        12: {"fails": 3, "timeouts": 0, "fail_at": 1002.0},
        13: {"cls": "RuntimeError", "msg": BRK_MSG_3_0},
    },
    "br_timeouts_threshold": {
        5: False,
        6: {"fails": 0, "timeouts": 5, "fail_at": 2004.0},
        8: True, 9: True, 10: False,
        11: {"fails": 0, "timeouts": 6, "fail_at": 2005.0},
        12: {"cls": "RuntimeError", "msg": BRK_MSG_0_6},
    },
    "br_mixed": {
        1: {"fails": 1, "timeouts": 0, "fail_at": 1.0},
        3: {"fails": 2, "timeouts": 0, "fail_at": 2.0},
        5: {"fails": 2, "timeouts": 1, "fail_at": 3.0},
        7: {"fails": 3, "timeouts": 1, "fail_at": 4.0},
    },
    "br_truthy": {
        1: {"fails": 0, "timeouts": 1, "fail_at": 1.0},
        3: {"fails": 1, "timeouts": 1, "fail_at": 2.0},
        5: {"fails": 2, "timeouts": 1, "fail_at": 3.0},
        7: {"fails": 3, "timeouts": 1, "fail_at": 4.0},
        9: {"fails": 4, "timeouts": 1, "fail_at": 5.0},
        11: {"fails": 5, "timeouts": 1, "fail_at": 6.0},
    },
    "br_ok_keeps_fail_at": {
        3: True,
        5: {"fails": 0, "timeouts": 0, "fail_at": 3002.0},
        6: False, 7: False,
        8: {"cls": "RuntimeError", "msg": BRK_MSG_0_0},
    },
    "br_refresh_cooldown": {
        3: True,
        5: {"fails": 4, "timeouts": 0, "fail_at": 4050.0},
        6: True, 7: True, 8: False,
    },
    # ── 超时分档 ──
    "to_real": {
        0: 120, 2: 120, 3: 600, 4: 600, 5: 120, 6: 120,
        7: 600, 8: 600, 9: 600, 10: 120, 11: 120, 12: 120,
        13: 120, 14: 120, 15: 120, 16: 600, 17: 120, 18: 120,
        19: 120, 20: 120, 21: 120, 22: 120, 23: 120, 24: 600,
        25: 120, 26: 120, 27: 120, 28: 120,
        29: 120, 32: 600, 36: 600, 38: 600, 45: 600, 53: 600,
    },
    # ⚠️ 2026-12-06 首跑抓到我自己的算术错：n 是**负数**时 n >= 0 / n >= -1 为假
    #    ⇒ 走短档 120（Python 是对的，TS 与 Python 一致）
    "to_threshold_zero": {0: 600, 1: 120, 2: 600, 3: 600, 4: 120, 5: 600},
    "to_threshold_neg": {0: 600, 1: 120, 2: 600, 3: 120},
    "to_cfg_nonint": {0: "120", 1: 600.9, 2: 120, 3: 600},
    "to_cfg_bad_cmp": {
        0: {"__err__": {"py": "TypeError"}},
        1: 120,
    },
    "to_cfg_none_cmp": {
        0: {"__err__": {"py": "TypeError"}},
        1: 120,
    },
    "to_cfg_list_cmp": {
        0: {"__err__": {"py": "TypeError"}},
        1: 120,
    },
    "to_threshold_one": {0: 120, 1: 120, 2: 600, 3: 120, 4: 120, 5: 600},
    "to_cfg_bool_cmp": {0: 120, 1: 600, 2: 120, 3: 600},
    "to_cfg_bool_false_cmp": {0: 600, 1: 600, 2: 600, 3: 600},
    "to_cfg_float_cmp": {0: 600, 1: 120, 2: 600, 3: 120},
    "to_ret_0": {0: 5, 1: 5},
    "to_ret_1": {0: "600", 1: 600},
    "to_ret_2": {0: None, 1: 120},
    "to_ret_3": {0: 120.9, 1: 120},
    "to_ret_4": {0: [1], 1: 120},
    "to_ret_5": {0: True, 1: 1},
    "to_ret_6": {0: {"a": 1}, 1: 120},
    "to_raise": {
        0: {"__err__": {"py": "RuntimeError"}},
        1: 120,
    },
    # ── 长上下文 ──
    "lc_real": {
        0: False, 1: False, 2: False, 3: True, 4: True,
        5: False, 6: False, 7: False, 8: False, 9: False,
        10: False, 11: False, 12: False, 13: False,
    },
    "lc_small": {
        0: False, 1: False, 2: True, 3: True, 4: True, 5: True,
        6: False, 7: False,
    },
    "lc_cfg_0": {0: True, 1: True},
    "lc_cfg_1": {0: False, 1: False},
    "lc_cfg_2": {0: False, 1: False},
    "lc_cfg_3": {0: True, 1: True},
    "lc_cfg_4": {0: True, 1: True},
    "lc_cfg_5": {0: False, 1: False},
    "lc_cfg_6": {0: False, 1: False},
    "lc_cfg_7": {0: False, 1: True},
    "to_nan": {0: 600, 1: 600},
    "to_inf": {0: 120, 1: 120, 2: 120, 3: 120},
    "lc_cfg_bool": {0: False, 1: True},
    "lc_cfg_bool_false": {0: True, 1: True},
    # ── TRACE_MAX_BYTES ──
    "tmb_all": {
        0: 268435456, 1: 268435456, 2: 5, 3: 7, 4: 10,
        5: {"__err__": {"py": "ValueError"}},
        6: {"__err__": {"py": "ValueError"}},
        7: {"__err__": {"py": "ValueError"}},
        8: -1, 9: 0, 10: 268435456,
    },
    # ── cleanTime ──
    "ct_basic": {0: "", 2: "CT1", 3: "", 5: "CT2"},
    "ct_tls_empty": {0: "", 2: "CT", 3: ""},
    "ct_falsy": {1: "", 3: "", 5: "", 7: "", 9: "", 11: "", 13: ""},
    "ct_nonstr": {
        1: 7, 2: "", 4: 1.5, 5: "", 7: ["a"], 8: "",
        10: {"a": 1}, 11: "", 13: True, 14: "", 16: "0", 17: "",
    },
    "ct_forward_ok": {
        0: [""], 1: [""], 2: ["X"], 3: [""], 4: [7], 5: [""], 6: [""],
    },
    "ct_forward_missing": {0: [], 1: [], 2: [], 3: [], 4: [], 5: [], 6: []},
    "ct_forward_notcallable": {0: [], 1: [], 2: [], 3: [], 4: [], 5: [], 6: []},
    "ct_forward_raises": {0: [], 1: [], 2: [], 3: [], 4: [], 5: [], 6: []},
    "ct_forward_no_up": {0: [], 1: [], 2: [], 3: [], 4: [], 5: [], 6: []},
    # ── 流事件 ──
    "ev_basic": {
        0: [],
        4: [["error", "a b c"], ["OUT_COMPLETE", ""], ["", ""]],
        5: [],
    },
    "ev_truncate": {
        5: [["k", "x" * 80], ["k", "y" * 80], ["k", "z" * 79],
            ["k", "\U0001F600" * 80], ["k", "\U0001F600" * 80]],
    },
    "ev_kind_nonstr": {
        9: [["5", "t"], ["None", "t"], ["True", "t"], ["False", "t"],
            ["1.5", "t"], ["['a']", "t"], ["{'a': 1}", "t"],
            ["", "t"], ["err", "t"]],
    },
    "ev_text_nonstr": {
        1: {"__err__": {"py": "AttributeError"}},
        2: [["k", "先记一条"]],
        3: {"__err__": {"py": "AttributeError"}},
        4: [],
        5: {"__err__": {"py": "AttributeError"}},
        6: [],
    },
    "ev_reset": {3: [], 5: [["c", "3"]]},
    "ev_ws_python": {
        4: [["k", "a b"], ["k", "a\ufeffb"], ["k", "a\u200bb"], ["k", ""]],
    },
    # ── trace ──
    "tr_off": {0: {}},
    "tr_basic": {
        0: {"upstream.jsonl":
            "{\"ts\": 1700000000.0, \"kind\": \"chat\", \"len\": 3, "
            "\"text\": \"你好\U0001F600\"}\n"},
    },
    "tr_rotate": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.0, \"kind\": \"a\", \"len\": 2, \"text\": \"新行\"}\n",
            "upstream.jsonl.1": "旧内容\n"},
    },
    "tr_rotate_exact": {
        0: {"upstream.jsonl":
            "12345{\"ts\": 1.0, \"kind\": \"a\", \"len\": 2, \"text\": \"新行\"}\n"},
    },
    "tr_rotate_over": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.0, \"kind\": \"a\", \"len\": 2, \"text\": \"新行\"}\n",
            "upstream.jsonl.1": "123456"},
    },
    "tr_rotate_overwrite": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.0, \"kind\": \"a\", \"len\": 2, \"text\": \"新行\"}\n",
            "upstream.jsonl.1": "当前\n"},
    },
    "tr_extra": {
        0: {"upstream.jsonl":
            "{\"ts\": \"覆盖ts\", \"kind\": \"覆盖值\", \"len\": 1, "
            "\"text\": \"t\", \"zz\": 1, \"new\": [1, 2]}\n"},
    },
    "tr_extra_empty": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.5, \"kind\": \"chat\", \"len\": 1, \"text\": \"t\"}\n"},
    },
    "tr_extra_none": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.5, \"kind\": \"chat\", \"len\": 1, \"text\": \"t\"}\n"},
    },
    "tr_extra_0": {0: {"upstream.jsonl": "旧\n"}},
    "tr_extra_1": {0: {"upstream.jsonl": "旧\n"}},
    "tr_extra_2": {0: {"upstream.jsonl": "旧\n"}},
    "tr_extra_3": {0: {"upstream.jsonl": "旧\n"}},
    "tr_extra_4": {
        0: {"upstream.jsonl":
            "旧\n{\"ts\": 1.5, \"kind\": \"chat\", \"len\": 1, "
            "\"text\": \"t\", \"a\": 1}\n"},
    },
    "tr_text_0": {0: {"upstream.jsonl": "旧\n"}},
    "tr_text_1": {0: {"upstream.jsonl": "旧\n"}},
    "tr_text_2": {
        0: {"upstream.jsonl":
            "旧\n{\"ts\": 1.5, \"kind\": \"chat\", \"len\": 1, "
            "\"text\": [\"a\"]}\n"},
    },
    "tr_text_3": {
        0: {"upstream.jsonl":
            "旧\n{\"ts\": 1.5, \"kind\": \"chat\", \"len\": 1, "
            "\"text\": {\"a\": 1}}\n"},
    },
    "tr_text_4": {0: {"upstream.jsonl": "旧\n"}},
    "tr_lone_surrogate": {0: {"upstream.jsonl": ""}},
    "tr_dir_is_file": {0: {}},
    # ⭐ NaN 的真值（Python bool(nan) 是 True）
    "nan_truthy": {
        1: {"fails": 0, "timeouts": 1, "fail_at": 1.0},
        3: float("nan"),
        4: [float("nan")],
        5: {"__err__": {"py": "AttributeError"}},
        6: [],
    },
    "nan_extra": {0: {}},
    "tr_rotate_dir": {
        0: {"upstream.jsonl":
            "{\"ts\": 1.0, \"kind\": \"a\", \"len\": 2, \"text\": \"新行\"}\n",
            "upstream.jsonl.1": "!DIR"},
    },
}


def main(argv):
    global TMP
    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]

    TMP = tempfile.mkdtemp(prefix="polymas-rt-")
    try:
        return _main(cases, argv)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)


def _main(cases, argv):
    env = dict(os.environ)
    env["RUNTIME_DIFF_TMP"] = TMP
    proc = subprocess.run(["node", "src/cli.ts", "--runtime-cases", FIX],
                          cwd=REPO, capture_output=True, env=env)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:3000])
        return 1
    try:
        ts = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception as e:
        print("✗ TS 侧输出不是合法 JSON: %s" % e)
        print(proc.stdout.decode("utf-8", "replace")[:1500])
        return 1

    bad = 0
    indep_bad = 0
    n_ops = 0
    cover = set()
    case_out = {}
    case_ops = {c["id"]: c["ops"] for c in cases}
    real_tmb = G.TRACE_MAX_BYTES
    for c in cases:
        cid = c["id"]
        w = c.get("world") or {}
        state = {"calls": []}
        gw = make_gw(w, state)
        outs = []
        for op in c["ops"]:
            name = op[0]
            arg = op[1] if len(op) > 1 else None
            n_ops += 1
            try:
                outs.append(norm(run_op(gw, name, arg, w, cid, state)))
            except Exception as e:
                outs.append({"__err__": {"py": type(e).__name__}})
        for t in c.get("tags", []):
            cover.add(t)
        case_out[cid] = outs

        ts_ops = (ts.get(cid) or {}).get("ops")
        if ts_ops is None:
            bad += 1
            print("✗ TS 侧缺用例 %s" % cid)
            continue
        if len(ts_ops) != len(outs):
            bad += 1
            print("✗ op 数不符 %s: PY=%d TS=%d" % (cid, len(outs), len(ts_ops)))
            continue
        for i, (a, b) in enumerate(zip(outs, ts_ops)):
            ta = json.dumps(a, ensure_ascii=True)
            tb = json.dumps(norm(b), ensure_ascii=True)
            if ta != tb:
                bad += 1
                print("✗ 不一致 %s op#%d (%s)" % (cid, i, c["ops"][i][0]))
                print("   PY=%s" % ta[:600])
                print("   TS=%s" % tb[:600])
    G.TRACE_MAX_BYTES = real_tmb

    for t in REQUIRED_TAGS:
        if t not in cover:
            bad += 1
            print("✗ 覆盖标签缺失: %s" % t)

    # ── 独立硬编码期望 ──
    hits = 0
    for cid, table in EXPECT_RUNTIME.items():
        outs_ = case_out.get(cid)
        if outs_ is None:
            indep_bad += 1
            print("✗ 硬编码期望指向不存在的用例 %s" % cid)
            continue
        for idx, want in table.items():
            if idx >= len(outs_):
                indep_bad += 1
                print("✗ 硬编码期望 %s op#%d 越界（共 %d 个 op）" % (cid, idx, len(outs_)))
                continue
            hits += 1
            got = outs_[idx]
            ta = json.dumps(got, ensure_ascii=True)
            tw = json.dumps(want, ensure_ascii=True)
            if ta != tw:
                indep_bad += 1
                print("✗ 硬编码期望不符 %s op#%d" % (cid, idx))
                print("   期望 %s" % tw[:400])
                print("   实际 %s" % ta[:400])
    if hits == 0:
        indep_bad += 1
        print("✗ 硬编码期望一条都没命中 ⇒ 判据没牙齿")

    print()
    print("对拍 %d 条 / %d 个 op | TS≠PY %d | 独立期望不符 %d | 硬编码命中 %d | 覆盖标签 %d 个"
          % (len(cases), n_ops, bad, indep_bad, hits, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
