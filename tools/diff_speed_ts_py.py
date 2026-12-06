#!/usr/bin/env python3
"""tools/diff_speed_ts_py.py —— 阶段 5 **速度统计**对拍。

⭐ 不起真服务器、不碰真实 speed.json：每个用例一个临时目录，
   时钟 / 随机源 / env / 磁盘初值 / 构造参数 / 操作序列**全部写死**。
   逐项对拍：每个 op 的返回值（或「抛不抛 + Python 异常类名」）/
   random() 与 randint() 的调用记录 / 落盘文件。

⚠️ 落盘文件按**语义**比对（json.loads 后深度相等），不逐字节：
   Python `_merge` 用 `set(a) | set(b)` 迭代 ⇒ 顶层与桶的键序随**哈希随机化**变化，
   字节级比对不可能稳定通过。统计项**内部**的键序另用硬编码断言钉住。

⚠️ 异常只比「抛不抛 + 类名」，不比文案（TS 侧没有 Python 的异常文案体系）。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time as _real_time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tools", "fixtures", "speed_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_FILE = os.path.join(REPO, "src", "catalog", "speed.ts")

# ── 独立硬编码期望（**不引用被测模块**）──────────────────────────────────
EXPECT_BUCKET = {
    "bo_0": 0, "bo_9999": 0, "bo_10000": 1, "bo_59999": 1, "bo_60000": 2,
    "bo_149999": 2, "bo_150000": 3, "bo_1000000000": 3, "bo_neg5": 0,
    "bo_10000_9": 1, "bo_59999_9": 1, "bo_60000_0": 2,
    "bo_none": 0, "bo_true": 0, "bo_false": 0, "bo_empty_str": 0,
    # ⚠️ 20000 落在「1-6 万字」= 桶 1（2026-12-06 首跑我算错成 2）
    "bo_str_num": 1, "bo_str_ws": 1, "bo_str_underscore": 1,
    "bo_str_bad": 0, "bo_str_float": 0, "bo_list_empty": 0,
    "bo_list": 0, "bo_dict": 0,
}
EXPECT_LABEL = {
    "bl_0": "<1万字", "bl_1": "1-6万字", "bl_2": "6-15万字", "bl_3": "≥15万字",
    "bl_neg1": "≥15万字", "bl_neg4": "<1万字", "bl_neg5": "-5", "bl_4": "4",
    "bl_str": "6-15万字", "bl_float": "1-6万字", "bl_bad": "x",
    "bl_none": "None", "bl_true": "1-6万字",
}
EXPECT_ENABLED = {
    "en_off": False, "en_zero": False, "en_zero_ws": False,
    "en_one": True, "en_ws": True, "en_empty": False, "en_other": True,
}
EXPECT_RANK_FIRST = {
    "rank_basic": "fast", "rank_cold": "slow", "rank_bucket_fallback": "slow",
    "rank_no_prompt_chars": "fast", "rank_dedupe": "fast",
    "rank_static_not_in_codes": "fast", "rank_tiebreak": "a",
    "rank_success_floor": "slow", "rank_min_samples": "slow",
    "rank_tool_floor": "slow", "rank_tool_floor_off": "fast",
    "rank_floor_exact": "fast", "rank_tool_floor_exact": "fast",
    "rank_rest_order": "m1",
    # ⭐ 2026-12-06 变异测试第二轮补的边界
    "rank_min_samples_exact": "m1",   # n 恰为 min_samples ⇒ 实测说了算
    "rank_floor_conflict": "fast",    # 成功率门槛优先于工具率门槛
    "rank_ema_decides": "z_fast",     # ema 优先于名字
    # ⭐ min_samples=0 ⇒ m1（空统计项）走 max(1,0)=1 / trate=0 ⇒ tbad=1；
    #   m2 的 tbad=0 ⇒ m2 排第一（把 max(1,·) 改成不取 max 会让 m1 反超）
    "rank_min_samples_zero": "m2",
}
EXPECT_PICK = {
    "pick_explore_off": "fast", "pick_no_explore": "fast",
    "pick_explore_unknown": "slow", "pick_explore_unknown_idx2": "u3",
    "pick_explore_all_measured": "fast", "pick_cold": "slow",
    "pick_single": "fast", "pick_empty": "", "pick_tool_floor_arg": "slow",
    "pmod_off": "slow", "pmod_on": "fast", "pmod_off_nomatch": "fast",
    "pmod_off_empty": "",
    "pick_explore_unknown_idx3": "u1", "pick_explore_boundary": "fast",
    # ⭐ 2026-12-06 变异测试第二轮补的边界
    "pick_min_samples_exact": "fast",
    "pick_single_measured": "fast",
    "pick_explore_one_unknown": "u1",
    "pmod_off_nomatch2": "a",
}
EXPECT_RAISED = {"disk_missing_ema", "disk_buckets_not_dict"}
EXPECT_RANK_EMPTY = {"rank_empty_codes"}
#: 一定会落盘的用例（record 真的写进去了）
EXPECT_FILE = {
    "rec_basic", "rec_ema_first", "rec_buckets", "rec_model_ws", "rec_model_num",
    "rec_seconds_str", "rec_seconds_int", "rec_seconds_str_ws", "rec_seconds_nan",
    "rec_seconds_inf", "rec_seconds_ninf", "rec_tool_ok_none", "rec_ok_truthy",
    "rec_prompt_chars_bad", "merge_disk", "merge_disk_newer", "merge_bucket",
    "save_nested_dir",
}
#: 一定**不**落盘的用例（record 是 no-op：空模型名 / 非法秒数）
EXPECT_NO_FILE = {"rec_model_blank", "rec_model_none", "rec_seconds_bad",
                  "rec_seconds_none"}
#: 统计项的键序（Python _new_stats() 逐字；落盘后必须保持）
STAT_KEYS = ["n", "ok", "tool_ok", "ema", "last", "last_ok",
             "last_tool_ok", "ts", "buckets"]


def _seq_pick(seq, i):
    return seq[min(i, len(seq) - 1)]


def run_one(PS, fx, c, tmp):
    d = os.path.join(tmp, c["id"])
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d, exist_ok=True)
    for name, content in (c.get("disk") or {}).items():
        fp = os.path.join(d, name)
        os.makedirs(os.path.dirname(fp) or d, exist_ok=True)
        io.open(fp, "w", encoding="utf-8").write(content)

    ctor = c["ctor"]
    path = os.path.join(d, ctor.get("path") or "speed.json")
    st = {"i": 0, "j": 0, "k": 0, "randint_calls": [], "random_calls": 0}
    now_seq, rseq, iseq = c["now_seq"], c["random_seq"], c["randint_seq"]

    class FakeTime:
        def time(self):
            v = _seq_pick(now_seq, st["i"])
            st["i"] += 1
            return v

        def __getattr__(self, name):
            return getattr(_real_time, name)

    class FakeRandom:
        def random(self):
            st["random_calls"] += 1
            v = _seq_pick(rseq, st["j"])
            st["j"] += 1
            return v

        def randint(self, a, b):
            st["randint_calls"].append([a, b])
            v = int(_seq_pick(iseq, st["k"]))
            st["k"] += 1
            m = b - a + 1
            return a + (v % m)

    old_time, old_random, old_reg = PS.time, PS.random, PS.REGISTRY
    PS.time, PS.random = FakeTime(), FakeRandom()
    old_environ = dict(os.environ)
    for k in ("POLYMAS_SPEED_FILE", "POLYMAS_AUTO_SPEED"):
        os.environ.pop(k, None)
    for k, v in (c.get("env") or {}).items():
        os.environ[k] = v
    # ⚠️ default_path() 走 expanduser("~") ⇒ 必须把 HOME 指到用例目录
    os.environ["HOME"] = d

    def mk():
        return PS.SpeedRegistry(
            path=path, min_samples=ctor["min_samples"], explore=ctor["explore"],
            success_floor=ctor["success_floor"], tool_floor=ctor["tool_floor"])

    ops_out = []
    try:
        reg = mk()
        for op in c["ops"]:
            name, args = op[0], op[1:]
            try:
                if name == "bucket_of":
                    v = PS.bucket_of(args[0])
                elif name == "bucket_label":
                    v = PS.bucket_label(args[0])
                elif name == "enabled":
                    v = PS.enabled()
                elif name == "default_path":
                    v = PS.default_path()
                elif name == "record":
                    reg.record(*args)
                    v = None
                elif name == "rank":
                    v = reg.rank(*args)
                elif name == "pick":
                    v = reg.pick(*args)
                elif name == "pick_module":
                    PS.REGISTRY = reg
                    v = PS.pick(*args)
                elif name == "snapshot":
                    v = reg.snapshot()
                elif name == "bucket_stats":
                    v = reg.bucket_stats()
                elif name == "reload":
                    reg = mk()
                    v = None
                elif name == "write_disk":
                    # ⚠️ 模拟「另一个进程在 save() 之前写了盘」
                    io.open(path, "w", encoding="utf-8").write(args[0])
                    v = None
                else:
                    raise AssertionError("未知 op: " + name)
                ops_out.append(v)
            except Exception as e:  # noqa: BLE001
                ops_out.append({"__err__": {"py": type(e).__name__,
                                            "msg": str(e)}})
    finally:
        PS.time, PS.random, PS.REGISTRY = old_time, old_random, old_reg
        os.environ.clear()
        os.environ.update(old_environ)

    ftext = None
    if os.path.exists(path):
        ftext = io.open(path, encoding="utf-8").read()
    return {
        "ops": ops_out,
        "randint_calls": st["randint_calls"],
        "random_calls": st["random_calls"],
        "file_exists": os.path.exists(path),
        "file_text": ftext,
        "tmp_left": os.path.exists(path + ".tmp"),
    }


def py_side(out_path: str, tmp: str) -> int:
    sys.path.insert(0, REPO)
    import polymas_speed as PS
    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        try:
            out[c["id"]] = run_one(PS, fx, c, tmp)
        except Exception as e:  # noqa: BLE001
            out[c["id"]] = {"_py_exc": "%s: %s" % (type(e).__name__, e)}
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
    return 0


def _strip_msg(v):
    """异常只比类名，不比文案。"""
    if isinstance(v, dict) and "__err__" in v:
        return {"__err__": {"py": v["__err__"].get("py")}}
    if isinstance(v, list):
        return [_strip_msg(x) for x in v]
    if isinstance(v, dict):
        return {k: _strip_msg(x) for k, x in v.items()}
    return v


def _parse(text):
    if text is None:
        return None
    try:
        return json.loads(text)
    except Exception:
        return {"__raw__": text}


def _disk_shape(c):
    """⇒ (present, ordered)：磁盘初值里 stats 的模型集合 / 其中「9 键齐全且顺序正确」的。"""
    present, ordered = set(), set()
    raw = (c.get("disk") or {}).get(c["ctor"].get("path") or "speed.json")
    if raw is None:
        return present, ordered
    try:
        j = json.loads(raw)
    except Exception:  # noqa: BLE001
        return present, ordered
    if not isinstance(j, dict) or not isinstance(j.get("stats"), dict):
        return present, ordered
    for m, v in j["stats"].items():
        present.add(m)
        if isinstance(v, dict) and list(v.keys()) == STAT_KEYS:
            ordered.add(m)
    return present, ordered


def _stat_key_order_bad(obj, c):
    """落盘对象里统计项的键序必须是 STAT_KEYS；返回违规描述列表。

    ⚠️ 只在两种情况查：
      · 磁盘初值里**没有**这个模型 ⇒ 它是全新的 `_new_stats()`
      · 磁盘初值里它**本来就 9 键齐全且有序** ⇒ apply / merge 只覆盖已有键，顺序不变
    磁盘里键不全的（缺 ts / 缺 ema 等故意构造的坏输入）⇒ Python 自己就是
    「磁盘序 + 追加」⇒ 顺序本来就不可比，跳过。
    """
    bad = []
    if not isinstance(obj, dict):
        return bad
    stats = obj.get("stats")
    if not isinstance(stats, dict):
        return bad
    present, ordered = _disk_shape(c)

    def chk(where, st, must):
        if not isinstance(st, dict):
            return
        if must and set(st.keys()) == set(STAT_KEYS) and list(st.keys()) != STAT_KEYS:
            bad.append("%s 键序 %r" % (where, list(st.keys())))
        bk = st.get("buckets")
        if isinstance(bk, dict):
            for k, v in bk.items():
                if not isinstance(k, str) or not k.isdigit():
                    bad.append("%s.buckets 键 %r 不是桶号" % (where, k))
                chk("%s.buckets[%s]" % (where, k), v, must)

    for m, st in stats.items():
        must = (m not in present) or (m in ordered)
        chk("stats[%s]" % m, st, must)
    return bad


#: 必须写成 **int** 字面量的键（Python _new_stats 里是 int）
_INT_KEYS = ("n", "ok", "tool_ok")
#: 必须写成 **float** 字面量的键（Python repr(float) 必带 . / e / NaN / Infinity）
_FLOAT_KEYS = ("ema", "last", "ts", "saved_at")
_RE_NUM = re.compile(r'"(%s)": ([^,\n}\]]+)'
                      % "|".join(_INT_KEYS + _FLOAT_KEYS))


def _num_type_bad(text):
    """⭐ 语义比对看不见 int / float 的区别（json.loads 后 1 == 1.0）⇒
    这里按**落盘文本**硬编码钉住：n/ok/tool_ok 必须是 int，ema/last/ts 必须是 float。"""
    bad = []
    for k, v in _RE_NUM.findall(text):
        v = v.strip()
        is_int = re.fullmatch(r"-?\d+", v) is not None
        if k in _INT_KEYS and not is_int:
            bad.append("%s 应当是 int 字面量，实际 %r" % (k, v))
        if k in _FLOAT_KEYS and is_int:
            bad.append("%s 应当是 float 字面量，实际 %r" % (k, v))
    return bad


#: 空容器必须写成 `{}` / `[]`（Python json.dumps(indent=n) 不给空容器换行）
_RE_EMPTY = re.compile(r"([{\[])\s+([}\]])")


def _empty_container_bad(text):
    """⭐ 语义比对看不见 `{}` vs `{\n\n}` ⇒ 按落盘文本硬编码钉住。"""
    bad = []
    for a, b in _RE_EMPTY.findall(text):
        if (a == "{" and b == "}") or (a == "[" and b == "]"):
            bad.append("空容器被写成了 %s…%s（中间有空白）" % (a, b))
    return bad


def _reserialize_bad(text):
    """⭐⭐ 最强的一条：落盘文本必须**逐字**等于
    `json.dumps(json.loads(text), ensure_ascii=False, indent=2)`。

    ⚠️ 判据独立于被测模块：这里用的是 Python 自己的 json，
       而 polymas_speed.save() 正是 `json.dump(..., ensure_ascii=False, indent=2)`。
       ⇒ 缩进层级 / 分隔符 / int-float 区分 / 空容器写法 一条全部兜住。"""
    try:
        obj = json.loads(text)
    except Exception as e:  # noqa: BLE001
        return ["落盘文本不是合法 JSON：%s" % e]
    try:
        again = json.dumps(obj, ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        return ["重序列化失败：%s" % e]
    if again != text:
        return ["落盘文本 ≠ json.dumps(indent=2) 重序列化（缩进/分隔符/数值类型/空容器）"]
    return []


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1], argv[2])

    if not os.path.isfile(TS_FILE) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/catalog/speed.ts 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("speed 用例 %d 条" % len(cases))

    work = "/tmp/polymas-speed-diff"
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__),
                           "--py-side", pyo, work],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    env = dict(os.environ)
    env["SPEED_DIFF_TMP"] = work
    proc = subprocess.run(["node", TS_CLI, "--speed-cases", FIX],
                          capture_output=True, cwd=REPO, env=env)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:6000])
        return 1
    ts = json.loads(proc.stdout.decode("utf-8"))

    bad, indep_bad, cover = 0, 0, {}
    indent_checked = []
    saw_empty_ok = 0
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

        for k in ("randint_calls", "random_calls", "file_exists", "tmp_left"):
            if pr.get(k) != tr.get(k):
                bad += 1
                print("✗ TS≠PY %s 字段 %s" % (cid, k))
                print("   PY=%r" % (pr.get(k),))
                print("   TS=%r" % (tr.get(k),))

        po, to = pr.get("ops") or [], tr.get("ops") or []
        if len(po) != len(to):
            bad += 1
            print("✗ op 数不一致 %s: PY=%d TS=%d" % (cid, len(po), len(to)))
            continue
        for i, (a, b) in enumerate(zip(po, to)):
            if _strip_msg(a) != _strip_msg(b):
                bad += 1
                print("✗ TS≠PY %s op#%d %s" % (cid, i, c["ops"][i][0]))
                print("   PY=%r" % (a,))
                print("   TS=%r" % (b,))

        pf, tf = _parse(pr.get("file_text")), _parse(tr.get("file_text"))
        if pf != tf:
            bad += 1
            print("✗ TS≠PY %s 落盘文件（语义）" % cid)
            print("   PY=%r" % (pf,))
            print("   TS=%r" % (tf,))
        ft = tr.get("file_text")
        # ⚠️ 语义比对看不见缩进 ⇒ 用硬编码钉住 indent=2 与「无结尾换行」。
        #    但**只能对真由 save() 写出来的文件**断言：
        #    disk_* 那批用例的 record 是 no-op / 抛异常 ⇒ file_text 是用例自己
        #    塞进去的坏 JSON（磁盘初值），不是 save() 的产物。
        #    判据：file_text 与磁盘初值**不同**才算「被 save() 写过」。
        init = (c.get("disk") or {}).get(c["ctor"].get("path") or "speed.json")
        written = isinstance(ft, str) and ft != init
        if written:
            indent_checked.append(cid)
            if not ft.startswith('{\n  "saved_at": '):
                indep_bad += 1
                print("✗ %s 落盘文本不是 indent=2：%r" % (cid, ft[:40]))
            if '\n  "stats": {' not in ft:
                indep_bad += 1
                print("✗ %s 落盘文本缺 stats 段（缩进不对）：%r" % (cid, ft[:60]))
            if ft.endswith("\n"):
                indep_bad += 1
                print("✗ %s 落盘文本不应当有结尾换行" % cid)
            for msg in _num_type_bad(ft):
                indep_bad += 1
                print("✗ %s 落盘数值类型违规：%s" % (cid, msg))
            for msg in _empty_container_bad(ft):
                indep_bad += 1
                print("✗ %s 落盘空容器违规：%s" % (cid, msg))
            if '"buckets": {}' in ft:
                saw_empty_ok += 1
            for msg in _reserialize_bad(ft):
                indep_bad += 1
                print("✗ %s %s" % (cid, msg))
        for msg in _stat_key_order_bad(tf, c):
            indep_bad += 1
            print("✗ %s 落盘统计项键序违规：%s" % (cid, msg))

        # ── ② 独立硬编码期望 ──
        if cid in EXPECT_BUCKET:
            got = po[0] if po else None
            if got != EXPECT_BUCKET[cid]:
                indep_bad += 1
                print("✗ 硬编码 bucket_of 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_BUCKET[cid], got))
        if cid in EXPECT_LABEL:
            got = po[0] if po else None
            if got != EXPECT_LABEL[cid]:
                indep_bad += 1
                print("✗ 硬编码 bucket_label 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_LABEL[cid], got))
        if cid in EXPECT_ENABLED:
            got = po[0] if po else None
            if got != EXPECT_ENABLED[cid]:
                indep_bad += 1
                print("✗ 硬编码 enabled 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_ENABLED[cid], got))
        if cid in EXPECT_RANK_FIRST:
            got = po[-1] if po else None
            if not isinstance(got, list) or not got or got[0] != EXPECT_RANK_FIRST[cid]:
                indep_bad += 1
                print("✗ 硬编码 rank 首项不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_RANK_FIRST[cid], got))
        if cid in EXPECT_RANK_EMPTY:
            got = po[-1] if po else None
            if got != []:
                indep_bad += 1
                print("✗ 硬编码 rank 应为空 %s: 实际 %r" % (cid, got))
        if cid in EXPECT_PICK:
            # ⚠️ 取**最后一个 pick / pick_module** op 的结果（不是 po[-1]：
            #    有的用例在 pick 之后还跟了 rank）
            idx = [i for i, op in enumerate(c["ops"])
                   if op[0] in ("pick", "pick_module")]
            got = po[idx[-1]] if idx else None
            if got != EXPECT_PICK[cid]:
                indep_bad += 1
                print("✗ 硬编码 pick 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_PICK[cid], got))
        if cid in EXPECT_RAISED:
            if not any(isinstance(x, dict) and "__err__" in x for x in po):
                indep_bad += 1
                print("✗ 硬编码预期抛异常 %s，实际没抛" % cid)
        if tr.get("tmp_left"):
            indep_bad += 1
            print("✗ %s 落盘后残留 .tmp 文件" % cid)
        if cid in EXPECT_FILE and not tr.get("file_exists"):
            indep_bad += 1
            print("✗ %s 应当落盘" % cid)
        if cid in EXPECT_NO_FILE and tr.get("file_exists"):
            indep_bad += 1
            print("✗ %s 是 no-op，不应当落盘" % cid)

    # ⚠️ 防「断言根本没跑」的假绿：EXPECT_FILE 里的每条都必须真的过了缩进断言
    for cid in sorted(EXPECT_FILE):
        if cid not in indent_checked:
            indep_bad += 1
            print("✗ %s 在 EXPECT_FILE 里但没走缩进断言（没落盘？）" % cid)
    # ⚠️ 防「断言根本没跑」的假绿：空容器断言必须真的见过 `"buckets": {}`
    if saw_empty_ok == 0:
        indep_bad += 1
        print("✗ 没有任何落盘文件出现 \"buckets\": {} ⇒ 空容器断言没牙齿")
    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个 | 缩进断言 %d 条"
          % (len(cases), bad, indep_bad, len(cover), len(indent_checked)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
