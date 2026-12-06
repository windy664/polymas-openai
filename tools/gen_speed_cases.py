#!/usr/bin/env python3
"""tools/gen_speed_cases.py —— 生成 tools/fixtures/speed_cases.json（阶段 5 速度统计）。

⭐ 每个用例把**时钟 / 随机源 / env / 磁盘初值 / 构造参数 / 操作序列**全部写死
   ⇒ Python 与 TS 拿同一份输入，逐项对拍：
   · 每个 op 的返回值（或「抛不抛 + Python 异常类名」）
   · 落盘文件（**按语义比对**：Python 的 `set(a)|set(b)` 迭代序随哈希随机化，
     顶层/桶键序不可复现 ⇒ 不比字节；另用硬编码断言钉住**统计项的键序**）
   · random() / randint() 的调用记录（次数 + 入参）

⚠️ fixture 里会出现裸 NaN / Infinity（Python json 能写能读；TS 侧用 pyLoadsAllowNan 读）。
"""
from __future__ import annotations

import io
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "tools", "fixtures", "speed_cases.json")

cases = []


def add(cid, covers, ops, ctor=None, env=None, disk=None,
        now_seq=None, random_seq=None, randint_seq=None):
    c = {
        "id": cid, "covers": covers,
        "ctor": ctor or {"min_samples": 3, "explore": 0.15,
                         "success_floor": 0.8, "tool_floor": 0.0},
        "env": env or {},
        "disk": disk or {},
        "now_seq": now_seq or [1700000000.5 + 0.25 * i for i in range(64)],
        "random_seq": random_seq or [0.99],
        "randint_seq": randint_seq or [0],
        "ops": ops,
    }
    cases.append(c)


NOW = [1700000000.5 + 0.25 * i for i in range(64)]

# ── ① bucket_of / bucket_label（纯函数）────────────────────────────────
for v, want in [(0, 0), (9999, 0), (10000, 1), (59999, 1), (60000, 2),
                (149999, 2), (150000, 3), (10 ** 9, 3), (-5, 0), (10000.9, 1),
                (59999.9, 1), (60000.0, 2)]:
    add("bo_%s" % str(v).replace(".", "_").replace("-", "neg"),
        ["bucket_of", "edge"], [["bucket_of", v]])

add("bo_none", ["bucket_of", "falsy"], [["bucket_of", None]])
add("bo_true", ["bucket_of", "bool"], [["bucket_of", True]])
add("bo_false", ["bucket_of", "bool"], [["bucket_of", False]])
add("bo_empty_str", ["bucket_of", "falsy"], [["bucket_of", ""]])
add("bo_str_num", ["bucket_of", "str"], [["bucket_of", "20000"]])
add("bo_str_ws", ["bucket_of", "str"], [["bucket_of", "  20000  "]])
add("bo_str_underscore", ["bucket_of", "str"], [["bucket_of", "20_000"]])
add("bo_str_bad", ["bucket_of", "str", "err"], [["bucket_of", "abc"]])
add("bo_str_float", ["bucket_of", "str", "err"], [["bucket_of", "1.5"]])
add("bo_list_empty", ["bucket_of", "falsy"], [["bucket_of", []]])
add("bo_list", ["bucket_of", "err"], [["bucket_of", [1]]])
add("bo_dict", ["bucket_of", "err"], [["bucket_of", {"a": 1}]])

for v in [0, 1, 2, 3]:
    add("bl_%d" % v, ["bucket_label"], [["bucket_label", v]])
add("bl_neg1", ["bucket_label", "neg_index"], [["bucket_label", -1]])
add("bl_neg4", ["bucket_label", "neg_index"], [["bucket_label", -4]])
add("bl_neg5", ["bucket_label", "err"], [["bucket_label", -5]])
add("bl_4", ["bucket_label", "err"], [["bucket_label", 4]])
add("bl_str", ["bucket_label", "str"], [["bucket_label", "2"]])
add("bl_float", ["bucket_label", "float"], [["bucket_label", 1.9]])
add("bl_bad", ["bucket_label", "err"], [["bucket_label", "x"]])
add("bl_none", ["bucket_label", "err"], [["bucket_label", None]])
add("bl_true", ["bucket_label", "bool"], [["bucket_label", True]])

# ── ② enabled / default_path ─────────────────────────────────────────
add("en_off", ["enabled"], [["enabled"]])
add("en_zero", ["enabled"], [["enabled"]], env={"POLYMAS_AUTO_SPEED": "0"})
add("en_zero_ws", ["enabled"], [["enabled"]], env={"POLYMAS_AUTO_SPEED": " 0 "})
add("en_one", ["enabled"], [["enabled"]], env={"POLYMAS_AUTO_SPEED": "1"})
add("en_ws", ["enabled"], [["enabled"]], env={"POLYMAS_AUTO_SPEED": "  on  "})
add("en_empty", ["enabled"], [["enabled"]], env={"POLYMAS_AUTO_SPEED": ""})
add("en_other", ["enabled", "not_in_set"], [["enabled"]],
    env={"POLYMAS_AUTO_SPEED": "off"})

add("dp_env", ["default_path"], [["default_path"]],
    env={"POLYMAS_SPEED_FILE": "/tmp/x-speed.json"})
add("dp_env_ws", ["default_path", "strip"], [["default_path"]],
    env={"POLYMAS_SPEED_FILE": "  /tmp/y-speed.json  "})
add("dp_env_empty", ["default_path", "home"], [["default_path"]],
    env={"POLYMAS_SPEED_FILE": ""})
add("dp_none", ["default_path", "home"], [["default_path"]])

# ── ③ record + 落盘 ──────────────────────────────────────────────────
R = lambda *a: ["record", *a]
add("rec_basic", ["record", "ema", "save"],
    [R("m1", 2.0, True, True, 5000), R("m1", 4.0, True, False, 5000),
     R("m2", 9.0, False, False, 5000), ["snapshot"], ["bucket_stats"]])

add("rec_ema_first", ["record", "ema_first"],
    [R("m1", 10.0, True, True, 0), ["snapshot"]])

add("rec_buckets", ["record", "buckets"],
    [R("m1", 1.0, True, True, 5000), R("m1", 2.0, True, True, 20000),
     R("m1", 3.0, True, True, 80000), R("m1", 4.0, True, True, 200000),
     ["snapshot"], ["bucket_stats"]])

add("rec_model_blank", ["record", "noop"],
    [R("", 1.0, True, True, 0), R("   ", 1.0, True, True, 0), ["snapshot"]])
add("rec_model_ws", ["record", "strip"],
    [R("  m1  ", 1.0, True, True, 0), ["snapshot"]])
add("rec_model_none", ["record", "noop"],
    [R(None, 1.0, True, True, 0), ["snapshot"]])
add("rec_model_num", ["record", "str_model"],
    [R(123, 1.0, True, True, 0), ["snapshot"]])

add("rec_seconds_bad", ["record", "noop"],
    [R("m1", "abc", True, True, 0), ["snapshot"]])
add("rec_seconds_str", ["record", "str"],
    [R("m1", "2.5", True, True, 0), ["snapshot"]])
add("rec_seconds_int", ["record", "int_to_float"],
    [R("m1", 3, True, True, 0), ["snapshot"]])
add("rec_seconds_str_ws", ["record", "str"],
    [R("m1", "  2.5  ", True, True, 0), ["snapshot"]])
add("rec_seconds_none", ["record", "noop"],
    [R("m1", None, True, True, 0), ["snapshot"]])
add("rec_seconds_nan", ["record", "nan"],
    [R("m1", float("nan"), True, True, 0), ["snapshot"], ["reload"], ["snapshot"]])
add("rec_seconds_inf", ["record", "inf"],
    [R("m1", float("inf"), True, True, 0), ["snapshot"], ["reload"], ["snapshot"]])
add("rec_seconds_ninf", ["record", "inf"],
    [R("m1", float("-inf"), True, True, 0), ["snapshot"], ["reload"], ["snapshot"]])

add("rec_tool_ok_none", ["record", "tool_ok_default"],
    [R("m1", 1.0, True, None, 0), R("m2", 1.0, False, None, 0), ["snapshot"]])
add("rec_ok_truthy", ["record", "truthy"],
    [R("m1", 1.0, 1, 1, 0), R("m2", 1.0, 0, 0, 0), ["snapshot"]])
add("rec_prompt_chars_bad", ["record", "prompt_chars"],
    [R("m1", 1.0, True, True, "abc"), R("m1", 1.0, True, True, "20000"),
     ["snapshot"]])

# ── ④ rank / pick ────────────────────────────────────────────────────
FAST = [R("fast", 1.0, True, True, 5000) for _ in range(3)]
SLOW = [R("slow", 9.0, True, True, 5000) for _ in range(3)]

add("rank_basic", ["rank", "measured"],
    FAST + SLOW + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])
add("rank_cold", ["rank", "cold_start"],
    [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])
add("rank_bucket_fallback", ["rank", "bucket_fallback"],
    FAST + [["rank", ["fast", "slow"], ["slow", "fast"], 200000]])
add("rank_no_prompt_chars", ["rank", "global"],
    FAST + SLOW + [["rank", ["fast", "slow"], ["slow", "fast"], None]])
add("rank_dedupe", ["rank", "dedupe"],
    FAST + [["rank", ["fast", "slow"], ["fast", "fast", "slow"], 5000]])
add("rank_static_not_in_codes", ["rank", "filter"],
    [["rank", ["fast"], ["ghost", "fast"], 5000]])
add("rank_empty_codes", ["rank", "empty"],
    [["rank", [], ["fast"], 5000]])
add("rank_codes_ws", ["rank", "strip"],
    FAST + [["rank", ["  fast  "], ["  fast  "], 5000]])
add("rank_tiebreak", ["rank", "tiebreak"],
    [R("b", 2.0, True, True, 5000) for _ in range(3)]
     + [R("a", 2.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["a", "b"], ["b", "a"], 5000]])
add("rank_success_floor", ["rank", "success_floor"],
    [R("fast", 1.0, True, True, 5000) for _ in range(2)]
     + [R("fast", 1.0, False, False, 5000)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])
add("rank_min_samples", ["rank", "min_samples"],
    [R("fast", 1.0, True, True, 5000) for _ in range(2)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])
add("rank_tool_floor", ["rank", "tool_floor"],
    [R("fast", 1.0, True, False, 5000) for _ in range(3)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]],
    ctor={"min_samples": 3, "explore": 0.15, "success_floor": 0.8,
          "tool_floor": 0.5})
add("rank_tool_floor_off", ["rank", "tool_floor_off"],
    [R("fast", 1.0, True, False, 5000) for _ in range(3)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])

add("pick_explore_off", ["pick", "explore_off"],
    FAST + SLOW + [["pick", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    ctor={"min_samples": 3, "explore": 0.0, "success_floor": 0.8,
          "tool_floor": 0.0})
add("pick_no_explore", ["pick", "no_explore"],
    FAST + SLOW + [["pick", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    random_seq=[0.99])
add("pick_explore_unknown", ["pick", "explore_unknown"],
    FAST + [["pick", ["fast", "slow", "third"], ["slow", "fast", "third"], 5000, None]],
    random_seq=[0.01], randint_seq=[0])
add("pick_explore_unknown_idx2", ["pick", "explore_unknown", "randint"],
    FAST + [["pick", ["fast", "u1", "u2", "u3"], ["u1", "u2", "u3", "fast"], 5000, None]],
    random_seq=[0.01], randint_seq=[2])
add("pick_explore_all_measured", ["pick", "explore_none_unknown"],
    FAST + SLOW + [["pick", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    random_seq=[0.01])
add("pick_cold", ["pick", "cold_start"],
    [["pick", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    random_seq=[0.01])
add("pick_single", ["pick", "single"],
    [["pick", ["fast"], ["fast"], 5000, None]], random_seq=[0.01])
add("pick_empty", ["pick", "empty"], [["pick", [], [], 5000, None]])
add("pick_tool_floor_arg", ["pick", "tool_floor_arg"],
    [R("fast", 1.0, True, False, 5000) for _ in range(3)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["pick", ["fast", "slow"], ["slow", "fast"], 5000, 0.5],
        ["rank", ["fast", "slow"], ["slow", "fast"], 5000]],
    random_seq=[0.99])

# ── ⑤ 模块级 pick（开关）─────────────────────────────────────────────
add("pmod_off", ["pick_module", "switch_off"],
    FAST + SLOW + [["pick_module", ["fast", "slow"], ["slow", "fast"], 5000, None]])
add("pmod_on", ["pick_module", "switch_on"],
    FAST + SLOW + [["pick_module", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    env={"POLYMAS_AUTO_SPEED": "1"}, random_seq=[0.99])
add("pmod_off_nomatch", ["pick_module", "fallback"],
    [["pick_module", ["fast"], ["ghost"], 5000, None]])
add("pmod_off_empty", ["pick_module", "empty"],
    [["pick_module", [], ["ghost"], 5000, None]])

# ── ⑥ 持久化 / 合并 ──────────────────────────────────────────────────
add("merge_disk", ["save", "merge"],
    # ⚠️ reload 之前先 snapshot 一次 ⇒ 才能看见「save 之后内存里有没有并进磁盘独有的 m2」
    [R("m1", 1.0, True, True, 5000), ["snapshot"], ["reload"], ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 9, "ok": 9, "tool_ok": 9, "ema": 5.0, "last": 5.0,
               "last_ok": True, "last_tool_ok": True, "ts": 999.0, "buckets": {}},
        "m2": {"n": 1, "ok": 1, "tool_ok": 1, "ema": 1.0, "last": 1.0,
               "last_ok": True, "last_tool_ok": True, "ts": 1.0, "buckets": {}}}})})

add("merge_disk_newer", ["save", "merge", "ts"],
    [R("m1", 1.0, True, True, 5000), ["reload"], ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 1, "ok": 1, "tool_ok": 1, "ema": 5.0, "last": 5.0,
               "last_ok": True, "last_tool_ok": True, "ts": 999.0, "buckets": {}}}})})

add("merge_bucket", ["save", "merge", "buckets"],
    [R("m1", 1.0, True, True, 200000), ["reload"], ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 1, "ok": 1, "tool_ok": 1, "ema": 5.0, "last": 5.0,
               "last_ok": True, "last_tool_ok": True, "ts": 999.0,
               "buckets": {"0": {"n": 7, "ok": 7, "tool_ok": 7, "ema": 1.0,
                                 "last": 1.0, "last_ok": True,
                                 "last_tool_ok": True, "ts": 5.0,
                                 "buckets": {}}}}}})})

add("disk_missing", ["load", "missing"], [["snapshot"], ["bucket_stats"]])
add("disk_bad_json", ["load", "bad_json"], [["snapshot"]],
    disk={"speed.json": "{ not json"})
add("disk_list", ["load", "non_dict"], [["snapshot"]],
    disk={"speed.json": "[1,2]"})
add("disk_no_stats", ["load", "no_stats"], [["snapshot"]],
    disk={"speed.json": "{\"saved_at\": 1.0}"})
add("disk_stats_non_dict", ["load", "filter"], [["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 1, "ok": 1, "tool_ok": 1, "ema": 1.0, "last": 1.0,
               "last_ok": True, "last_tool_ok": True, "ts": 1.0, "buckets": {}},
        "m2": "nope", "m3": [1]}})})
add("disk_nan", ["load", "nan"], [["snapshot"], ["rank", ["m1"], ["m1"], 5000]],
    disk={"speed.json": '{"saved_at": 1.0, "stats": {"m1": {"n": 5, "ok": 5,' +
                     ' "tool_ok": 5, "ema": NaN, "last": NaN, "last_ok": true,' +
                     ' "last_tool_ok": true, "ts": 1.0, "buckets": {}}}}'})
add("disk_inf", ["load", "inf"], [["snapshot"]],
    disk={"speed.json": '{"saved_at": 1.0, "stats": {"m1": {"n": 5, "ok": 5,' +
                     ' "tool_ok": 5, "ema": Infinity, "last": -Infinity,' +
                     ' "last_ok": true, "last_tool_ok": true, "ts": 1.0,' +
                     ' "buckets": {}}}}'})
add("disk_missing_ema", ["load", "keyerror"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 5, "ok": 5, "tool_ok": 5, "last": 1.0,
               "last_ok": True, "last_tool_ok": True, "ts": 1.0,
               "buckets": {}}}})})
add("disk_buckets_not_dict", ["load", "err"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {"n": 5, "ok": 5, "tool_ok": 5, "ema": 1.0, "last": 1.0,
               "last_ok": True, "last_tool_ok": True, "ts": 1.0,
               "buckets": "nope"}}})})
add("disk_stat_not_dict", ["load", "err"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": 7}})})

add("save_nested_dir", ["save", "mkdir"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    ctor={"min_samples": 3, "explore": 0.15, "success_floor": 0.8,
          "tool_floor": 0.0, "path": "a/b/c/speed.json"})


# ── ⑦ 变异测试抓出来的边界用例（2026-12-06）────────────────────────
# ① 成功率**恰好**等于门槛 0.8（`>=` 与 `>` 的分界）
add("rank_floor_exact", ["rank", "success_floor", "boundary"],
    [R("fast", 1.0, True, True, 5000) for _ in range(4)]
     + [R("fast", 1.0, False, False, 5000)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]])

# ② 工具调用率**恰好**等于 tool_floor 0.5（`<` 与 `<=` 的分界）
add("rank_tool_floor_exact", ["rank", "tool_floor", "boundary"],
    [R("fast", 1.0, True, True, 5000) for _ in range(2)]
     + [R("fast", 1.0, True, False, 5000) for _ in range(2)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]],
    ctor={"min_samples": 3, "explore": 0.15, "success_floor": 0.8,
          "tool_floor": 0.5})

# ③ 两个「没测过」的候选 ⇒ 验 rest 段的顺序
add("rank_rest_order", ["rank", "rest_order"],
    [R("m1", 1.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["m1", "m2", "m3"], ["m3", "m2", "m1"], 5000]])

# ④ 四个「没测过」的候选 ⇒ 验 randint 的上界是 min(2, len-1)
add("pick_explore_unknown_idx3", ["pick", "explore_unknown", "randint"],
    FAST + [["pick", ["fast", "u1", "u2", "u3", "u4"],
             ["u1", "u2", "u3", "u4", "fast"], 5000, None]],
    random_seq=[0.01], randint_seq=[3])

# ⑤ random() **恰好**等于 explore（`<` 与 `<=` 的分界）
add("pick_explore_boundary", ["pick", "explore", "boundary"],
    FAST + [["pick", ["fast", "u1"], ["u1", "fast"], 5000, None]],
    random_seq=[0.15])
# ⑥ 变异测试**第二轮**抓出来的盲区（2026-12-06）
# ⚠️ 每一条都是为了「某个变异必须能红」而加的；不是凑数。

# ⑥-1 n **恰好**等于 min_samples ⇒ `>=` 与 `>` 的分界（rank 侧）
add("rank_min_samples_exact", ["rank", "min_samples", "boundary"],
    [R("m1", 1.0, True, True, 5000) for _ in range(3)]
     + [R("m2", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["m1", "m2"], ["m2", "m1"], 5000]])

# ⑥-2 同上（pick 侧）⇒ 靠 random() 调用次数区分
add("pick_min_samples_exact", ["pick", "min_samples", "boundary"],
    [R("fast", 1.0, True, True, 5000) for _ in range(3)]
     + [R("slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["pick", ["fast", "slow"], ["slow", "fast"], 5000, None]],
    random_seq=[0.01], randint_seq=[0])

# ⑥-3 成功率门槛与工具率门槛**方向相反** ⇒ 钉住元组里两位的先后
add("rank_floor_conflict", ["rank", "success_floor", "tool_floor", "precedence"],
    [R("fast", 1.0, True, False, 5000) for _ in range(3)]
     + [R("slow", 9.0, False, True, 5000) for _ in range(3)]
     + [["rank", ["fast", "slow"], ["slow", "fast"], 5000]],
    ctor={"min_samples": 3, "explore": 0.15, "success_floor": 0.8,
          "tool_floor": 0.5})

# ⑥-4 ema 决定顺序（名字顺序**故意相反**）⇒ 钉住「比较到第 3 项」
add("rank_ema_decides", ["rank", "ema_order"],
    [R("z_fast", 1.0, True, True, 5000) for _ in range(3)]
     + [R("a_slow", 9.0, True, True, 5000) for _ in range(3)]
     + [["rank", ["z_fast", "a_slow"], ["a_slow", "z_fast"], 5000]])

# ⑥-5 只有一个候选**但已实测** ⇒ 钉住 `ranked.length === 1` 短路（靠 random 次数）
add("pick_single_measured", ["pick", "single", "measured"],
    FAST + [["pick", ["fast"], ["fast"], 5000, None]], random_seq=[0.01])

# ⑥-6 恰好**一个**未实测候选 ⇒ 钉住 `unknown.length > 0`
add("pick_explore_one_unknown", ["pick", "explore_unknown", "one"],
    FAST + [["pick", ["fast", "u1"], ["u1", "fast"], 5000, None]],
    random_seq=[0.01], randint_seq=[0])

# ⑥-7 开关关 + 静态表全不匹配 + codes 有两个 ⇒ 钉住兜底取 codes[0]
add("pmod_off_nomatch2", ["pick_module", "fallback"],
    [["pick_module", ["a", "b"], ["ghost"], 5000, None]])

# ⑥-8 字符串**里**的 NaN 不能被当成字面量（maskNonFinite 必须跳过字符串）
add("disk_nan_in_string", ["load", "nan", "in_string"], [["snapshot"]],
    disk={"speed.json": '{"saved_at": 1.0, "stats": {"m1": {"n": 1, "ok": 1,'
                     ' "tool_ok": 1, "ema": 1.0, "last": 1.0, "last_ok": true,'
                     ' "last_tool_ok": true, "ts": 1.0, "buckets": {},'
                     ' "note": "NaN is not a number"}}}}'})

# ⑥-9 数组里的 NaN 要被 unmask 走进去（unmask 必须递归 list）
add("disk_nan_in_list", ["load", "nan", "in_list"], [["snapshot"]],
    disk={"speed.json": '{"saved_at": 1.0, "stats": {"m1": {"n": 1, "ok": 1,'
                     ' "tool_ok": 1, "ema": 1.0, "last": 1.0, "last_ok": true,'
                     ' "last_tool_ok": true, "ts": 1.0, "buckets": {},'
                     ' "extra": [1, NaN, 2]}}}}'})

# ⑥-10 ⛔ 已删除（2026-12-06）：原为「占位串撞车 ⇒ 必须加盐」。
#      那层掩码本身就是死代码（pyLoads 本来就认 NaN / Infinity），已从 speed.ts 删除，
#      这条用例的前提不成立了。

# ⑥-11 同一个桶**两边都有** ⇒ 钉住桶级 (n, ts) 比较的方向
add("merge_bucket_conflict", ["save", "merge", "buckets", "conflict"],
    [R("m1", 1.0, True, True, 5000), ["reload"], ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": {
        "n": 1, "ok": 1, "tool_ok": 1, "ema": 5.0, "last": 5.0,
        "last_ok": True, "last_tool_ok": True, "ts": 999.0,
        "buckets": {"0": {"n": 7, "ok": 7, "tool_ok": 7, "ema": 1.0,
                          "last": 1.0, "last_ok": True,
                          "last_tool_ok": True, "ts": 5.0,
                          "buckets": {}}}}}})})

# ⑥-12 (n, ts) **完全相等** ⇒ 钉住 tupleGe 的尾部 `return true`（取 b）
#      ⚠️ 靠 write_disk 模拟「另一个进程在 save() 之前写了盘」——这正是 save() 存在的理由
_tie_disk = json.dumps({"saved_at": 1.0, "stats": {"m1": {
    "n": 1, "ok": 1, "tool_ok": 1, "ema": 777.0, "last": 777.0,
    "last_ok": True, "last_tool_ok": True, "ts": 100.0,
    "buckets": {"0": {"n": 1, "ok": 1, "tool_ok": 1, "ema": 888.0,
                      "last": 888.0, "last_ok": True, "last_tool_ok": True,
                      "ts": 200.0, "buckets": {}}}}}})
add("merge_tie", ["save", "merge", "tie"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"],
     ["write_disk", _tie_disk],
     R("m2", 1.0, True, True, 5000), ["snapshot"]],
    now_seq=[100.0, 200.0, 300.0, 400.0, 500.0, 600.0, 700.0, 800.0])

# ⑥-13 落盘文件里带**数组** ⇒ 覆盖 pyDumpIndent 的 list 分支（否则它完全没被落盘覆盖）
add("save_with_list", ["save", "list"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": {
        "n": 1, "ok": 1, "tool_ok": 1, "ema": 5.0, "last": 5.0,
        "last_ok": True, "last_tool_ok": True, "ts": 999.0,
        "buckets": {}, "extra": [1, 2, {"k": "v"}], "empty": []}}})})

# ⑥-14 磁盘上的统计项 **n / ts 是 null**（falsy）⇒ 钉住 intOr0 / floatOr0 的 falsy 短路
#      （否则 Python 的 `int(x or 0)` / `float(x or 0.0)` 语义没人验；
#        TS 侧不短路会抛 TypeError ⇒ save() 静默不落盘）
#      ⚠️ 键必须齐全且顺序照旧：缺键会让 Python 自己的键序就不是 STAT_KEYS，
#         与键序断言冲突（2026-12-06 首版就是这么踩的）
add("merge_missing_nts", ["save", "merge", "falsy_fields"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": {
        "n": None, "ok": 0, "tool_ok": 0, "ema": 0.0, "last": 0.0,
        "last_ok": False, "last_tool_ok": False, "ts": None,
        "buckets": {}}}})})

# ⑥-15 磁盘上的统计项**根本没有 ts 键** ⇒ 钉住 floatGet0 的 `.get(k, 0.0)` 缺省
#      （与 ⑥-14「ts 是 null ⇒ TypeError」正好是一对：一个是缺省、一个是抛）
add("merge_absent_ts", ["save", "merge", "absent_field"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": {
        "n": 1, "ok": 1, "tool_ok": 1, "ema": 5.0, "last": 5.0,
        "last_ok": True, "last_tool_ok": True,
        "buckets": {}}}})})

# ⑥-16 磁盘上的统计项 **ema 键存在但值是 null**，且 n>1 ⇒
#      Python: `(1-EMA_ALPHA) * st["ema"]` = `0.7 * None` ⇒ **TypeError**
#      （不是 KeyError！KeyError 只发生在「键不存在」时）
#      ⚠️ 2026-12-06 变异测试第二轮抓到的分歧：TS 侧原来对「ema 是 null」也抛 KeyError。
add("disk_ema_null", ["load", "ema_null"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {"m1": {
        "n": 5, "ok": 5, "tool_ok": 5, "ema": None, "last": 1.0,
        "last_ok": True, "last_tool_ok": True, "ts": 1.0,
        "buckets": {}}}})})

# ⑥-17~19 rank 里「数值字段是 null / 数字串」⇒ Python 走的是**算术**（`max` / `/` /
#        元组比较），不是 int()/float() ⇒ TS 侧必须照搬算术语义，否则错得静悄悄。
def _st(**kw):
    d = {"n": 5, "ok": 5, "tool_ok": 5, "ema": 1.0, "last": 1.0,
         "last_ok": True, "last_tool_ok": True, "ts": 1.0, "buckets": {}}
    d.update(kw)
    return d

# ⚠️ prompt_chars 必须给 **None** ⇒ 走全局视图；给了数字会读「桶」视图
#    （磁盘里桶是空的 ⇒ 顶层那些 null / 数字串根本读不到，首版就是这么白跑的）

# ok 是 null ⇒ Python `rate = st.get("ok", 0) / n` = `None / 5` ⇒ TypeError
add("rank_ok_null", ["rank", "null_field"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(ok=None)}})})

# ema 是 null 且前两位打平 ⇒ Python 元组比较 `None < 1.0` ⇒ TypeError
# ⚠️ 只有**两个**实测候选才会真的比较（单候选 sort 不比 ⇒ 不抛）
add("rank_ema_null", ["rank", "null_field", "tuple_cmp"],
    [["rank", ["m1", "m2"], ["m2", "m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": _st(ema=None), "m2": _st(ema=1.0)}})})

# ema 是 null 但**只有一个**实测候选 ⇒ sort 不比较 ⇒ **不抛**（钉住「不能提前抛」）
add("rank_ema_null_single", ["rank", "null_field", "no_cmp"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(ema=None)}})})

# n 是**数字串** "5" ⇒ `int("5" or 0)` = 5 够门槛 ⇒ 但 `max(1, "5")` ⇒ TypeError
add("rank_n_str", ["rank", "str_field"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(n="5")}})})

# tool_ok 是 null ⇒ `trate = st.get("tool_ok", 0) / n` = `None / 5` ⇒ TypeError
add("rank_tool_ok_null", ["rank", "null_field"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(tool_ok=None)}})})

# ⑥-20 ema 是 NaN 且两个实测候选 ⇒ 钉住 Python 元组比较的 NaN 行为：
#      `nan == 1.0` 为假 ⇒ 落到 `<`，而 `nan < 1.0` 也为假 ⇒ 双向都「不小于」
#      ⇒ 稳定排序下**保持原序**（⚠️ 旧注释「NaN 落到下一项」是错的，且无用例覆盖）
add("rank_ema_nan", ["rank", "nan", "tuple_cmp"],
    [["rank", ["m1", "m2"], ["m2", "m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": _st(ema=float("nan")), "m2": _st(ema=1.0)}})})

# ⑥-21 n 是 NaN ⇒ Python `max(1, nan)`：`nan > 1` 为假 ⇒ 返回 **1**（不是 NaN）
#      ⇒ 钉住 `Math.max(1, NaN) === NaN` 这个 JS/Python 差异
add("rank_n_nan", ["rank", "nan", "max1"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(n=float("nan"))}})})

# ⑥-22 磁盘统计项 n 是 NaN + record ⇒ apply 里 `int(st.get("n", 0) or 0)` ⇒
#      `nan or 0` = nan（**truthy**）⇒ `int(nan)` ⇒ **ValueError**
add("rec_n_nan", ["record", "nan", "int_nan"],
    [R("m1", 1.0, True, True, 5000), ["snapshot"]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(n=float("nan"))}})})

# ⑥-23 ok 是 NaN ⇒ Python `bool(nan)` = **True**（钉住 pyTruthy 的 NaN 分歧）
add("rec_ok_nan", ["record", "nan", "truthy"],
    [R("m1", 1.0, float("nan"), float("nan"), 0), ["snapshot"]])

# ⑥-24 磁盘统计项**没有 ema 键**（另一个有）⇒ 钉住 `st.get("ema", 0.0)` 的缺省
#      ⚠️ `.get(k)` 分不出「键不存在」与「键是 null」⇒ TS 必须用 `has(k)`
add("rank_ema_absent", ["rank", "absent_field"],
    [["rank", ["m1", "m2"], ["m2", "m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {k: v for k, v in _st().items() if k != "ema"},
        "m2": _st(ema=1.0)}})})

# ⑥-25 n 是 Infinity ⇒ Python `int(inf or 0)` = `int(inf)` ⇒ **OverflowError**
add("rank_n_inf", ["rank", "inf", "int_inf"],
    [["rank", ["m1"], ["m1"], None]],
    disk={"speed.json": json.dumps({"saved_at": 1.0,
        "stats": {"m1": _st(n=float("inf"))}})})

# ⑥-26 ⭐ min_samples = **0** ⇒ 所有候选都进 `measured` ⇒ 才走得到 score 里的
#      `max(1, n)` 与 `st.get(k, 缺省)` 分支（min_samples=3 时 `n<3` 会被
#      measured 过滤挡在外面 ⇒ 那两处代码在默认配置下**根本不可达**，
#      变异测试第 3 轮抓到的盲区）
#      m1 的统计项是**空 dict** ⇒ n/ok/tool_ok/ema 全部走缺省
add("rank_min_samples_zero", ["rank", "min_samples", "zero", "defaults"],
    [["rank", ["m1", "m2"], ["m2", "m1"], None]],
    ctor={"min_samples": 0, "explore": 0.15, "success_floor": 0.8,
          "tool_floor": 0.5},
    disk={"speed.json": json.dumps({"saved_at": 1.0, "stats": {
        "m1": {},
        "m2": _st(n=5, ok=0, tool_ok=5, ema=1.0)}})})

FIX = {"cases": cases}
io.open(OUT, "w", encoding="utf-8").write(json.dumps(FIX, ensure_ascii=False, indent=1))
print("生成 %d 条 speed 用例 -> %s" % (len(cases), OUT))
