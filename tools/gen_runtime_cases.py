#!/usr/bin/env python3
"""tools/gen_runtime_cases.py —— 阶段 5d-1「Gateway 运行时层」判据的用例生成器。

范围：熔断状态机 / 超时分档 / cleanTime 一次性传递 / 上游非答复事件 / trace 记录与轮转。
⛔ 不含：锁 / stale-while-revalidate / 后台刷新 / 真打上游（那些留给阶段 6 影子对拍）。

world 字段：
  cfg        超时相关：{mode: real|ret|raise, timeout, timeout_long, timeout_long_chars, value}
  up_setter  ok | missing | notcallable | raises | no_up（_forward_clean_time 用）
  tls_init   none（默认，_tls 属性不存在）| empty（已建但空）
  trace      {dir, seed, seed_dirs, dir_is_file, max_bytes}（trace op 用）
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "runtime_cases.json")

CASES = []


def case(cid, ops, tags, world=None):
    CASES.append({"id": cid, "tags": tags, "world": dict(world or {}), "ops": ops})


REAL_CFG = {"mode": "real", "timeout": 120, "timeout_long": 600,
            "timeout_long_chars": 60000}

NAN = float("nan")

# ── A. 熔断 ────────────────────────────────────────────────────────
case("br_fails_threshold", [
    ["breaker_state", None],
    ["breaker_open", 1000],
    ["breaker_fail", [False, False, 1000]],
    ["breaker_open", 1000],
    ["breaker_state", None],
    ["breaker_fail", [False, False, 1001]],
    ["breaker_open", 1001],
    ["breaker_fail", [False, False, 1002]],
    ["breaker_open", 1002],
    ["breaker_open", 1061],
    ["breaker_open", 1062],
    ["breaker_open", 1063],
    ["breaker_state", None],
    ["breaker_error", None],
], ["breaker", "fails_threshold"])

case("br_timeouts_threshold", [
    ["breaker_fail", [True, True, 2000]],
    ["breaker_fail", [True, True, 2001]],
    ["breaker_fail", [True, True, 2002]],
    ["breaker_fail", [True, True, 2003]],
    ["breaker_fail", [True, True, 2004]],
    ["breaker_open", 2004],
    ["breaker_state", None],
    ["breaker_fail", [True, True, 2005]],
    ["breaker_open", 2005],
    ["breaker_open", 2064],
    ["breaker_open", 2065],
    ["breaker_state", None],
    ["breaker_error", None],
], ["breaker", "timeouts_threshold"])

# ⚠️ 只有「超时 **且** 长上下文」才记超时；其余一律记硬失败
case("br_mixed", [
    ["breaker_fail", [True, False, 1]],
    ["breaker_state", None],
    ["breaker_fail", [False, True, 2]],
    ["breaker_state", None],
    ["breaker_fail", [True, True, 3]],
    ["breaker_state", None],
    ["breaker_fail", [False, False, 4]],
    ["breaker_state", None],
], ["breaker", "mixed"])

# ⚠️ timeout / soft 是**真值判定**（不是 is True）
case("br_truthy", [
    ["breaker_fail", [1, "x", 1]],
    ["breaker_state", None],
    ["breaker_fail", [0, 1, 2]],
    ["breaker_state", None],
    ["breaker_fail", [[], 1, 3]],
    ["breaker_state", None],
    ["breaker_fail", [1, [], 4]],
    ["breaker_state", None],
    ["breaker_fail", [None, None, 5]],
    ["breaker_state", None],
    ["breaker_fail", [{}, {}, 6]],
    ["breaker_state", None],
], ["breaker", "truthy"])

# ⚠️ _breaker_ok 只清两个计数，**不重置 _up_fail_at**
case("br_ok_keeps_fail_at", [
    ["breaker_fail", [False, False, 3000]],
    ["breaker_fail", [False, False, 3001]],
    ["breaker_fail", [False, False, 3002]],
    ["breaker_open", 3002],
    ["breaker_ok", None],
    ["breaker_state", None],
    ["breaker_open", 3002],
    ["breaker_open", 3100],
    ["breaker_error", None],
], ["breaker", "ok_keeps_fail_at"])

# ⚠️ 开闸后再失败会**刷新** _up_fail_at（冷却重新计时）
case("br_refresh_cooldown", [
    ["breaker_fail", [False, False, 4000]],
    ["breaker_fail", [False, False, 4001]],
    ["breaker_fail", [False, False, 4002]],
    ["breaker_open", 4050],
    ["breaker_fail", [False, False, 4050]],
    ["breaker_state", None],
    ["breaker_open", 4050],
    ["breaker_open", 4109],
    ["breaker_open", 4110],
], ["breaker", "refresh_cooldown"])

# ── B. 超时分档 ────────────────────────────────────────────────────
TO_ARGS = [
    0, 1, 59999, 60000, 60001, -1, -60000,
    "60000", " 60000 ", "6_0000", "1__2", "1_", "_1", "abc", "",
    "60000.0", "+60000", "-0",
    None, True, False, 1.5, -1.5, 59999.9, 60000.0,
    [], ["a"], {}, {"a": 1},
]
case("to_real",
     [["cfg_timeout_for", v] for v in TO_ARGS]
     + [["timeout_for", v] for v in TO_ARGS],
     ["timeout", "to_real"], {"cfg": REAL_CFG})

# ⚠️ 门槛是 >=：阈值 0 ⇒ 什么都走长档；阈值 -1 ⇒ 同理
case("to_threshold_zero",
     [["cfg_timeout_for", v] for v in [0, -1, 1]]
     + [["timeout_for", v] for v in [0, -1, 1]],
     ["timeout", "threshold_zero"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 0}})
case("to_threshold_neg",
     [["cfg_timeout_for", v] for v in [0, -5]]
     + [["timeout_for", v] for v in [0, -5]],
     ["timeout", "threshold_neg"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": -1}})

# ⚠️ cfg 的三个字段可以是**任意值**：Config 层原样返回，网关层再 int()
case("to_cfg_nonint",
     [["cfg_timeout_for", 0], ["cfg_timeout_for", 60000],
      ["timeout_for", 0], ["timeout_for", 60000]],
     ["timeout", "cfg_nonint"],
     {"cfg": {"mode": "real", "timeout": "120", "timeout_long": 600.9,
              "timeout_long_chars": 60000}})

# ⚠️ n >= timeout_long_chars 若是「int vs 非数字」⇒ **Config 层抛**，网关层兜成 120
case("to_cfg_bad_cmp",
     [["cfg_timeout_for", 0], ["timeout_for", 0]],
     ["timeout", "cfg_bad_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": "60000"}})
case("to_cfg_none_cmp",
     [["cfg_timeout_for", 0], ["timeout_for", 0]],
     ["timeout", "cfg_none_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": None}})
case("to_cfg_list_cmp",
     [["cfg_timeout_for", 0], ["timeout_for", 0]],
     ["timeout", "cfg_list_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": [1]}})
# ⚠️ 阈值 1 才能看出「int() 失败时 n 兜成 0 还是 1」
case("to_threshold_one",
     [["cfg_timeout_for", v] for v in ["abc", 0, 1]]
     + [["timeout_for", v] for v in ["abc", 0, 1]],
     ["timeout", "threshold_one"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 1}})
# ⚠️ timeout_long_chars 是 **bool** ⇒ Python 的 n >= True 是「int vs bool」比较
#    （bool 是 int 子类）⇒ 专杀 pyGeInt 里 ge_bool_true / ge_bool_false 两个分支
case("to_cfg_bool_cmp",
     [["cfg_timeout_for", 0], ["cfg_timeout_for", 1],
      ["timeout_for", 0], ["timeout_for", 1]],
     ["timeout", "cfg_bool_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": True}})
case("to_cfg_bool_false_cmp",
     [["cfg_timeout_for", 0], ["cfg_timeout_for", 1],
      ["timeout_for", 0], ["timeout_for", 1]],
     ["timeout", "cfg_bool_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": False}})
case("to_cfg_float_cmp",
     [["cfg_timeout_for", 60000], ["cfg_timeout_for", 59999],
      ["timeout_for", 60000], ["timeout_for", 59999]],
     ["timeout", "cfg_float_cmp"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 59999.5}})

# ⚠️ 桩 cfg：timeout_for 直接返回固定值 / 抛异常
RET_VALUES = [5, "600", None, 120.9, [1], True, {"a": 1}]
for i, val in enumerate(RET_VALUES):
    case("to_ret_%d" % i,
         [["cfg_timeout_for", 0], ["timeout_for", 0]],
         ["timeout", "to_ret"],
         {"cfg": {"mode": "ret", "value": val, "timeout_long_chars": 60000}})
case("to_raise",
     [["cfg_timeout_for", 0], ["timeout_for", 0]],
     ["timeout", "to_raise"],
     {"cfg": {"mode": "raise", "timeout_long_chars": 60000}})

# ── C. 长上下文判定 ────────────────────────────────────────────────
LC_ARGS = [
    "", "abc", "x" * 59999, "x" * 60000, "x" * 60001,
    None, 0, False, [], {}, ["a", "b"], 5, True, 1.5,
]
case("lc_real", [["long_ctx", v] for v in LC_ARGS],
     ["long_ctx", "lc_real"], {"cfg": REAL_CFG})

# ⚠️ 小阈值才能看出 len() 对 list / dict 也生效
case("lc_small",
     [["long_ctx", v] for v in ["", "ab", "abc", "abcd", ["a", "b", "c"],
                                {"a": 1, "b": 2, "c": 3}, 5, None]],
     ["long_ctx", "lc_small"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 3}})

# ⚠️ int(cfg.timeout_long_chars) 非法 ⇒ 整个 _long_ctx 兜成 False
for i, tlc in enumerate(["3", "abc", None, 3.9, True, [1], "", " 4 "]):
    case("lc_cfg_%d" % i, [["long_ctx", "abc"], ["long_ctx", "abcd"]],
         ["long_ctx", "lc_cfg"],
         {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
                  "timeout_long_chars": tlc}})

# ⚠️ NaN / Infinity：int() 分别抛 ValueError / OverflowError ⇒ n 兜成 0
#    阈值 0 才能看出 NaN（NaN >= 0 恒假）与 n=0 的差别；阈值 1 才能看出 Infinity
case("to_nan",
     [["cfg_timeout_for", float("nan")], ["timeout_for", float("nan")]],
     ["timeout", "to_nan"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 0}})
case("to_inf",
     [["cfg_timeout_for", float("inf")], ["cfg_timeout_for", float("-inf")],
      ["timeout_for", float("inf")], ["timeout_for", float("-inf")]],
     ["timeout", "to_inf"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": 1}})

# ⚠️ timeout_long_chars 是 bool ⇒ int(True)=1 / int(False)=0（门槛 0/1 要靠空串区分）
case("lc_cfg_bool", [["long_ctx", ""], ["long_ctx", "a"]],
     ["long_ctx", "lc_cfg_bool"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": True}})
case("lc_cfg_bool_false", [["long_ctx", ""], ["long_ctx", "a"]],
     ["long_ctx", "lc_cfg_bool"],
     {"cfg": {"mode": "real", "timeout": 120, "timeout_long": 600,
              "timeout_long_chars": False}})

# ── D. TRACE_MAX_BYTES ─────────────────────────────────────────────
TMB_ARGS = [None, "", "5", " 7 ", "1_0", "abc", "1__2", "5.0", "-1", "0",
            "268435456"]
case("tmb_all", [["trace_max_bytes", v] for v in TMB_ARGS],
     ["trace_max_bytes"], {})

# ── E. cleanTime 一次性传递 ────────────────────────────────────────
case("ct_basic", [
    ["take_clean_time", None],
    ["set_clean_time", "CT1"],
    ["take_clean_time", None],
    ["take_clean_time", None],
    ["set_clean_time", "CT2"],
    ["take_clean_time", None],
], ["clean_time", "ct_basic"], {"tls_init": "none"})

case("ct_tls_empty", [
    ["take_clean_time", None],
    ["set_clean_time", "CT"],
    ["take_clean_time", None],
    ["take_clean_time", None],
], ["clean_time", "ct_tls_empty"], {"tls_init": "empty"})

CT_FALSY = [None, "", 0, False, [], {}, 0.0]
case("ct_falsy",
     sum([[["set_clean_time", v], ["take_clean_time", None]] for v in CT_FALSY], []),
     ["clean_time", "ct_falsy"], {"tls_init": "none"})

CT_NONSTR = [7, 1.5, ["a"], {"a": 1}, True, "0"]
case("ct_nonstr",
     sum([[["set_clean_time", v], ["take_clean_time", None],
           ["take_clean_time", None]] for v in CT_NONSTR], []),
     ["clean_time", "ct_nonstr"], {"tls_init": "none"})

# ⚠️ 即使空串也要转（set("") ⇒ 顺手清掉上游那边可能残留的旧游标）
FWD_ARGS = ["", None, "X", 0, 7, [], False]
case("ct_forward_ok",
     [["forward_clean_time", v] for v in FWD_ARGS],
     ["clean_time", "forward_ok"], {"up_setter": "ok"})
for mode in ("missing", "notcallable", "raises", "no_up"):
    case("ct_forward_%s" % mode,
         [["forward_clean_time", v] for v in FWD_ARGS],
         ["clean_time", "forward_" + mode], {"up_setter": mode})

# ── F. 上游「非答复」事件 ──────────────────────────────────────────
case("ev_basic", [
    ["take_stream_events", None],
    ["note_stream_event", ["error", "  a\tb\n c  "]],
    ["note_stream_event", ["OUT_COMPLETE", None]],
    ["note_stream_event", ["", ""]],
    ["take_stream_events", None],
    ["take_stream_events", None],
], ["stream_events", "ev_basic"], {"tls_init": "none"})

case("ev_truncate", [
    ["note_stream_event", ["k", "x" * 100]],
    ["note_stream_event", ["k", "y" * 80]],
    ["note_stream_event", ["k", "z" * 79]],
    # ⭐ [:80] 按**码点**切：80 个 emoji = 160 个 UTF-16 码元
    ["note_stream_event", ["k", "\U0001F600" * 100]],
    ["note_stream_event", ["k", "\U0001F600" * 80]],
    ["take_stream_events", None],
], ["stream_events", "ev_truncate"], {"tls_init": "none"})

EV_KINDS = [5, None, True, False, 1.5, ["a"], {"a": 1}, "", "err"]
case("ev_kind_nonstr",
     [["note_stream_event", [k, "t"]] for k in EV_KINDS]
     + [["take_stream_events", None]],
     ["stream_events", "ev_kind_nonstr"], {"tls_init": "none"})

# ⚠️ text 不是字符串 ⇒ (text or "").split() 抛 AttributeError（**不吞**）
case("ev_text_nonstr", [
    ["note_stream_event", ["k", "先记一条"]],
    ["note_stream_event", ["k", 5]],
    ["take_stream_events", None],
    ["note_stream_event", ["k", ["a"]]],
    ["take_stream_events", None],
    ["note_stream_event", ["k", {"a": 1}]],
    ["take_stream_events", None],
], ["stream_events", "ev_text_nonstr"], {"tls_init": "none"})

case("ev_reset", [
    ["note_stream_event", ["a", "1"]],
    ["note_stream_event", ["b", "2"]],
    ["reset_stream_events", None],
    ["take_stream_events", None],
    ["note_stream_event", ["c", "3"]],
    ["take_stream_events", None],
], ["stream_events", "ev_reset"], {"tls_init": "none"})

# ⭐ Python 的 str.split() 空白集合 **不是** JS 的 \s：
#    Python 认 \x1c-\x1f 与 \x85，**不认** \ufeff
PY_ONLY_WS = "\x1c\x1d\x1e\x1f\x85\u00a0\u1680\u2000\u2028\u2029\u202f\u205f\u3000"
case("ev_ws_python", [
    ["note_stream_event", ["k", "a" + PY_ONLY_WS + "b"]],
    ["note_stream_event", ["k", "a\ufeffb"]],
    ["note_stream_event", ["k", "a\u200bb"]],
    ["note_stream_event", ["k", "  \t\n\v\f\r  "]],
    ["take_stream_events", None],
], ["stream_events", "ev_ws_python"], {"tls_init": "none"})

# ⭐⭐ **NaN 的真值**：Python bool(float("nan")) 是 **True**，而 pystr.pyTruthy 返回 false。
#     ⇒ 每一个 `x or ""` / `if x:` 的位置都要覆盖（2026-12-06 变异测试抓到真 bug）
case("nan_truthy", [
    ["breaker_fail", [NAN, NAN, 1]],
    ["breaker_state", None],
    ["set_clean_time", NAN],
    ["take_clean_time", None],
    ["forward_clean_time", NAN],
    ["note_stream_event", ["k", NAN]],
    ["take_stream_events", None],
], ["breaker", "clean_time", "stream_events", "nan_truthy"],
     {"tls_init": "none", "up_setter": "ok"})
case("nan_extra", [["trace", ["chat", "t", 1.5, NAN]]],
     ["trace", "nan_truthy"], {"trace": {"dir": "tr", "max_bytes": 100000}})

# ── G. trace ───────────────────────────────────────────────────────
case("tr_off", [["trace", ["chat", "t", 1.5, None]]],
     ["trace", "tr_off"], {"trace": {"dir": "", "max_bytes": 10}})

case("tr_basic", [
    ["trace", ["chat", "你好\U0001F600", 1700000000, None]],
], ["trace", "tr_basic"], {"trace": {"dir": "tr", "max_bytes": 10}})

case("tr_append", [
    ["trace", ["a", "第一行", 1.0, None]],
    ["trace", ["b", "第二行", 2.0, None]],
], ["trace", "tr_append"],
     {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "旧内容\n"},
                "max_bytes": 100000}})

case("tr_rotate", [
    ["trace", ["a", "新行", 1.0, None]],
], ["trace", "tr_rotate"],
     {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "旧内容\n"},
                "max_bytes": 1}})

# ⚠️ 轮转条件是 **严格大于**（size == max_bytes 不转）
case("tr_rotate_exact", [
    ["trace", ["a", "新行", 1.0, None]],
], ["trace", "tr_rotate_exact"],
     {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "12345"},
                "max_bytes": 5}})
case("tr_rotate_over", [
    ["trace", ["a", "新行", 1.0, None]],
], ["trace", "tr_rotate_over"],
     {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "123456"},
                "max_bytes": 5}})

# ⚠️ os.replace 会**覆盖**已有的 .1（只留一代）
case("tr_rotate_overwrite", [
    ["trace", ["a", "新行", 1.0, None]],
], ["trace", "tr_rotate_overwrite"],
     {"trace": {"dir": "tr",
                "seed": {"upstream.jsonl": "当前\n", "upstream.jsonl.1": "更旧\n"},
                "max_bytes": 1}})

# ⚠️ extra 是 dict ⇒ rec.update(...)：已存在的键**覆盖值但保持原位置**
case("tr_extra", [
    ["trace", ["chat", "t", 1.5,
               {"kind": "覆盖值", "zz": 1, "ts": "覆盖ts", "new": [1, 2]}]],
], ["trace", "tr_extra"], {"trace": {"dir": "tr", "max_bytes": 10}})
case("tr_extra_empty", [
    ["trace", ["chat", "t", 1.5, {}]],
], ["trace", "tr_extra_empty"], {"trace": {"dir": "tr", "max_bytes": 10}})
case("tr_extra_none", [
    ["trace", ["chat", "t", 1.5, None]],
], ["trace", "tr_extra_none"], {"trace": {"dir": "tr", "max_bytes": 10}})

# ⚠️ extra 是**非 dict 的真值** ⇒ .items() AttributeError ⇒ 整个 trace 被吞掉 ⇒ 什么都不写
for i, ex in enumerate([["a"], "x", 5, True, {"a": 1}]):
    case("tr_extra_%d" % i, [["trace", ["chat", "t", 1.5, ex]]],
         ["trace", "tr_extra_nondict"],
         {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "旧\n"},
                    "max_bytes": 100000}})

# ⚠️ len(text) 对非字符串抛 ⇒ 什么都不写
for i, tx in enumerate([5, None, ["a"], {"a": 1}, True]):
    case("tr_text_%d" % i, [["trace", ["chat", tx, 1.5, None]]],
         ["trace", "tr_text_nonstr"],
         {"trace": {"dir": "tr", "seed": {"upstream.jsonl": "旧\n"},
                    "max_bytes": 100000}})

case("tr_kind_nonstr", [
    ["trace", [5, "t", 1.5, None]],
    ["trace", [None, "t", 1.5, None]],
    ["trace", [["a"], "t", 1.5, None]],
], ["trace", "tr_kind_nonstr"], {"trace": {"dir": "tr", "max_bytes": 100000}})

# ⭐ ts 必须是 **float**（time.time()）：整数时刻也要打成 1700000000.0
case("tr_ts", [
    ["trace", ["k", "t", 1700000000, None]],
    ["trace", ["k", "t", 0, None]],
    ["trace", ["k", "t", 1.5, None]],
    ["trace", ["k", "t", 1e16, None]],
    ["trace", ["k", "t", 1e-5, None]],
], ["trace", "tr_ts"], {"trace": {"dir": "tr", "max_bytes": 100000}})

case("tr_unicode_ctrl", [
    ["trace", ["k", "引号\" 反斜杠\\ 换行\n 制表\t 退格\b 换页\f 铃\x07 del\x7f", 1.5, None]],
], ["trace", "tr_unicode_ctrl"], {"trace": {"dir": "tr", "max_bytes": 100000}})

# ⚠️ 孤立代理对：json.dumps 成功，但 open(encoding="utf-8").write 抛
#    ⇒ **文件已创建但为空**（不是「文件不存在」）
case("tr_lone_surrogate", [
    ["trace", ["k", "a\ud800b", 1.5, None]],
], ["trace", "tr_lone_surrogate"], {"trace": {"dir": "tr", "max_bytes": 100000}})

# ⚠️ trace_dir 是个**文件** ⇒ os.makedirs 抛 FileExistsError ⇒ 什么都不写
case("tr_dir_is_file", [
    ["trace", ["k", "t", 1.5, None]],
], ["trace", "tr_dir_is_file"],
     {"trace": {"dir": "tr", "dir_is_file": True, "max_bytes": 10}})

# ⚠️ 轮转把一个**目录**当成 upstream.jsonl：exists 真、getsize 给目录大小、replace 照样做
case("tr_rotate_dir", [
    ["trace", ["a", "新行", 1.0, None]],
], ["trace", "tr_rotate_dir"],
     {"trace": {"dir": "tr", "seed_dirs": ["upstream.jsonl"], "max_bytes": 1}})


def main() -> int:
    n_ops = sum(len(c["ops"]) for c in CASES)
    # ⚠️ ensure_ascii=True：fixture 里有孤立代理对，ensure_ascii=False 写文件会炸
    with io.open(OUT, "w", encoding="utf-8") as f:
        json.dump({"cases": CASES}, f, ensure_ascii=True, indent=1)
        f.write("\n")
    print("已写 %s：%d 条用例 / %d 个 op" % (OUT, len(CASES), n_ops))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
