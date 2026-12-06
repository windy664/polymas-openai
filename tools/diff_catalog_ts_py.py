#!/usr/bin/env python3
"""tools/diff_catalog_ts_py.py —— 阶段 5b **课程目录 / 模型清单**对拍。

⭐ 不起真服务器、不落任何真实文件：档位文件走用例里的**虚拟文件系统**（vfs）。
   每个 op 的返回值（或「抛不抛 + Python 异常类名」）逐项对拍，
   另加 `tier_cache`（档位缓存状态）整体对拍。

⚠️ 异常只比「抛不抛 + 类名」，不比文案（TS 侧没有 Python 的异常文案体系）。
⚠️ 独立硬编码期望**不引用被测模块**（纪律①）；期望值来源见各处注释。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tools", "fixtures", "catalog_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")

B = chr(92)
UNIT_PAT = "^" + B + "$u(" + B + "d+)$"

# ── 独立硬编码期望（**不引用被测模块**）──────────────────────────────
#: 拼音首字母。来源：① 参照字表本身（阿/八/擦…）② 常用课名的规范拼音
#:    ③ 边界事实：啊(区位 1601) 落在第一个边界 1602 之前 ⇒ 二分结果 -1 ⇒ 空串
EXPECT_PIN_INITIAL = {
    "阿": "A", "八": "B", "擦": "C", "搭": "D", "蛾": "E", "发": "F",
    "噶": "G", "哈": "H", "击": "J", "喀": "K", "垃": "L", "妈": "M",
    "拿": "N", "哦": "O", "啪": "P", "期": "Q", "然": "R", "撒": "S",
    "塌": "T", "挖": "W", "昔": "X", "压": "Y", "匝": "Z",
    "啊": "", "芭": "A",
    "网": "W", "间": "J", "论": "L", "安": "A", "全": "Q", "导": "D",
    "空": "K", "络": "L", "程": "C", "序": "X", "设": "S", "计": "J",
    "基": "J", "础": "C", "高": "G", "等": "D", "数": "S", "学": "X",
    "思": "S", "想": "X", "道": "D", "德": "D", "与": "Y", "法": "F",
    "治": "Z", "国": "G", "家": "J", "教": "J", "育": "Y", "职": "Z",
    "业": "Y", "生": "S", "涯": "Y", "规": "G", "划": "H", "形": "X",
    "势": "S", "政": "Z", "策": "C",
    "A": "A", "a": "A", "z": "Z", "0": "0", "9": "9",
    "_": "", "-": "", " ": "", "": "", "ab": "AB", "a1": "A1",
    "0a": "0A", "a0": "A0",
}
#: 整串拼音首字母（按规范拼音逐字推）
EXPECT_PIN_INITIALS = {
    "网络空间安全导论": "wlkjaqdl",
    "程序设计基础": "cxsjjc",
    "高等数学I(理)": "gdsxil",
    "思想道德与法治": "sxddyfz",
    "国家安全教育": "gjaqjy",
    "职业生涯规划": "zysygh",
    "形势与政策": "xsyzc",
    "": "", "abc": "abc", "ABC123": "abc123", "a-b": "ab",
    "2026": "2026", "-": "",
}
#: 剥学期。⚠️ 「整串被剥光」⇒ 空串是 falsy ⇒ 回退到**原名**（Python `or`）
EXPECT_STRIP = {
    "程序设计基础2026年秋冬学期": "程序设计基础",
    "高等数学I(理)2026年秋冬学期": "高等数学I(理)",
    "26-27-1思想道德与法治": "思想道德与法治",
    "形势与政策-2026-2027-1": "形势与政策",
    "网络空间安全导论": "网络空间安全导论",
    "2026年秋冬学期": "2026年秋冬学期",
    "2026-2027-1": "2026-2027-1",
    "2026/2027": "2026/2027",
    "2026": "2026",
    # ⚠️ 整串被剥光 ⇒ 空串 falsy ⇒ 回退到**原名**（Python `or`）
    "": "", "   ": "", "-": "-",
    "  程序设计基础  ": "程序设计基础",
    "x2026年秋冬学期": "x",
    "2026年秋冬学": "2026年秋冬学",
    "26-27-1": "26-27-1",
    "26-27": "26-27",
    "12-34": "12-34",
    "12-34-5": "12-34-5",
    "1-2": "1-2",
    "26-27--1x": "1x",
    "26-27(1)思想道德与法治": "思想道德与法治",
    "26-27思想道德与法治": "思想道德与法治",
    "26 - 27 思想道德与法治": "思想道德与法治",
    "课程-2026-2027-1-尾": "课程",
    "课程\n2026年秋冬学期": "课程",
}
EXPECT_CSK = {
    "程序设计基础2026年秋冬学期": "cxsjjc",
    "程序设计基础2027年秋冬学期": "cxsjjc",
    "高等数学I(理)2026年秋冬学期": "gdsxil",
    "26-27-1思想道德与法治": "sxddyfz",
    "网络空间安全导论": "wlkjaqdl",
    "国家安全教育": "gjaqjy",
    "职业生涯规划": "zysygh",
    "形势与政策-2026-2027-1": "xsyzc",
    "": "cda39a3",          # sha1("") = da39a3ee5e6b…
    "   ": "cda39a3",
    "English Course 101": "englishcourse101",
    "CS101": "cs101",
    "123": "123",
    "a-b_c": "abc",
    "ABC": "abc",
    "abc def": "abcdef",
    "课程ABC123": "kcabc123",
    "2026年秋冬学期": "2026nqdxq",
    "2026": "2026",
    "26-27-1": "26271",
    "x2026年秋冬学期": "x",
}
#: 必须落到 sha1 兜底（形状断言：^c[0-9a-f]{6}$）
EXPECT_CSK_SHA1 = {"ＡＢＣ", "🎉", "🎉🎉"}
EXPECT_SMC = {
    "glm-5.3-flash": ["glm", "5.3", "flash"],
    "qwen3.8-max": ["qwen", "3.8", "max"],
    "Doubao-Seed-2.1-pro": ["doubao", "2.1", "pro"],
    "deepseek-v4.1-flash": ["deepseek", "4.1", "flash"],
    "": ["", "", ""],
    "glm": ["glm", "", ""],
    "glm-": ["glm", "", ""],
    "qwen3.8": ["qwen", "3.8", ""],
    "qwen3.8-": ["qwen", "3.8", ""],
    "v1.5": ["v", "1.5", ""],
    "1.5": ["1.5", "", ""],
    "-glm": ["-glm", "", ""],
    "GLM-5.3": ["glm", "5.3", ""],
    "a1b2": ["a", "", "1b2"],
    "a1-b2": ["a", "1", "b2"],
    "a1": ["a", "1", ""],
    "v": ["v", "", ""],
    "vv": ["vv", "", ""],
    "vv1": ["vv", "1", ""],
    "a.b": ["a", "", ".b"],
    "5.": ["5.", "", ""],
    "1.2.3": ["1.2.3", "", ""],
    "seed-": ["", "", ""],
    "-seed-": ["-", "", ""],
    "qwen3-max": ["qwen", "3", "max"],
    "qwen-3.8-max": ["qwen", "3.8", "max"],
    "qwen3.8-1": ["qwen", "3.8", "1"],
    "qwen3.8-max-extra": ["qwen", "3.8", "max-extra"],
    "qwen3.8.1-max": ["qwen", "", "3.8.1-max"],
    "qwen3--max": ["qwen", "3", "-max"],
    "doubao-seed-seed-2.1": ["doubao", "2.1", ""],
    "a_b_c": ["a", "", "b-c"],
    "Seed_2": ["seed", "2", ""],
    "SEED-2": ["2", "", ""],
    "doubao_seed_2.1_pro": ["doubao", "", "seed-2.1-pro"],
}
#: _selftest 的 10 个模型码 ⇒ 完整短名表（按 Python 的插入序）
EXPECT_MA_SELFTEST = {
    "glm": "glm-5.3",
    "qwen": "qwen3.8-max",
    "doubao": "Doubao-Seed-2.1-pro",
    "deepseek": "deepseek-v4.1-flash",
    "qwen-flash": "qwen3.8-flash",
    "qwen-max": "qwen3.7-max",
    "doubao-mini": "Doubao-Seed-2.0-mini",
    "doubao-evolving": "doubao-seed-evolving",
    "doubao-turbo": "Doubao-Seed-2.1-turbo",
    "glm-flash": "glm-5.3-flash",
}
EXPECT_MA_ORDER = ["glm", "qwen", "doubao", "deepseek", "qwen-flash",
                   "qwen-max", "doubao-mini", "doubao-evolving",
                   "doubao-turbo", "glm-flash"]
EXPECT_COMBINED = {
    "cxsjjc": "程序设计基础2026年秋冬学期",
    "glm": "glm-5.3",
    "qwen": "qwen3.8-max",
    "doubao": "Doubao-Seed-2.1-pro",
    "sxddyfz": "26-27-1思想道德与法治",
    "wlkjaqdl-glm": "网络空间安全导论/glm-5.3",
    "gjaqjy-glm": "国家安全教育/glm-5.3",
    "zysygh-glm": "职业生涯规划/glm-5.3",
}
#: 一定**不**在合并别名表里的键 / 值
EXPECT_COMBINED_ABSENT_KEYS = {"cxsjjc-glm", "gdsxil-glm"}
EXPECT_COMBINED_ABSENT_VALUES = {"26-27（1）思想道德与法治", "形势与政策-2026-2027-1"}
EXPECT_PICK = {
    "pick_model#0": "deepseek-v4.1-flash",   # MODEL_PRIORITY 里第一个存在的
    "pick_model#1": "brand-new-model",
    "pick_model#2": "",
    "pick_model#4": "qwen3.8-max",
    "pick_model#5": "GLM-5.3",
}
EXPECT_FLAGSHIP = {
    "pick_flagship#0": "glm-5.3",
    "pick_flagship#1": "GLM-5.3",
    "pick_flagship#2": "",
    "pick_flagship#3": "",
    # ⚠️ #4 是 pick_flagship(None) ⇒ Python 抛 TypeError（2026-12-06 我第一版期望写错）
    "pick_flagship#5": "glm-5.3",
    "pick_flagship#8": "glm-5.3",
}
EXPECT_ISDIGIT = {
    "": False, "0": True, "12": True, "a": False, "1a": False, "a1": False,
    "①": True, "²": True, "³": True, "¹": True, "①1": True, "1①": True,
    " ": False, "-": False, "１": True, "𝟎": True, "🎉": False, "٠": True,
}
#: 档位：TS 侧专属的「吞掉的异常次数」（Python 是 except: pass ⇒ 无从对拍）
#: 裸 number 的 bool()（TS truthy 的 JS number 分支）—— Python bool(float(spec))
#: ⚠️ 期望值**独立硬编码**，不引用被测模块的任何常量（纪律①）
EXPECT_BOOL_NUM = {
    "nan": True, "Infinity": True, "-Infinity": True,
    "0": False, "-0": False, "1": True, "-1": True, "0.5": True,
}

EXPECT_TIER_SWALLOWED = {
    "tier_default": 0,
    "tier_file_ok": 0,
    "tier_file_smart_only": 0,
    "tier_file_fast_only": 0,
    "tier_file_empty_dict": 0,
    "tier_file_not_dict": 0,
    "tier_file_smart_not_list": 0,
    "tier_file_null": 0,
    "tier_file_num": 0,
    "tier_file_str": 0,
    "tier_file_nan": 0,
    "tier_file_nested": 0,
    "tier_file_dupkey": 0,
    "tier_file_smart_null": 0,
    "tier_file_smart_empty": 0,
    "tier_file_fast_nested": 0,
    "tier_file_crlf": 0,
    "tier_file_cr": 0,
    "tier_file_bad_json": 1,
    "tier_file_trailing": 1,
    "tier_file_empty": 1,
    "tier_file_ws": 1,
    "tier_file_bom2": 1,
    "tier_file_bad_utf8": 1,
    "tier_cache_hit": 0,
    "tier_cache_mtime_changed": 0,
    "tier_cache_same_mtime": 0,
    "tier_cache_reset": 0,
    "tier_cache_file_gone": 0,
    "tier_cache_file_appears": 0,
    "tier_cache_twice_changed": 0,
    "tier_cache_bad_then_good": 1,
    "tier_real_fs": 0,
    "tier_real_fs_bom": 1,
    "tier_real_fs_missing": 0,
}
EXPECT_TIER_PATH = {
    "tier_path": "/fake/home/.config/polymas-openai/model_tiers.json",
    "tier_path_env": "/fake/tiers.json",
    "tier_path_env_ws": "/fake/tiers.json",
    "tier_path_env_blank": "/fake/home/.config/polymas-openai/model_tiers.json",
    "tier_path_env_tab": "/fake/tiers.json",
    "tier_path_home_empty": "/.config/polymas-openai/model_tiers.json",
    "tier_path_home_rel": "rel/home/.config/polymas-openai/model_tiers.json",
}
EXPECT_TIER_DEFAULT = [["glm-5.3", "deepseek-v4.1-flash"], []]
#: 真实文件系统用例（端到端验 realCatalogIo）
EXPECT_TIER_REAL = {
    "tier_real_fs": [["a"], ["b"]],
    # ⚠️ 带 BOM ⇒ Python json.load 抛 JSONDecodeError ⇒ 落回默认档
    "tier_real_fs_bom": [["glm-5.3", "deepseek-v4.1-flash"], []],
    "tier_real_fs_missing": [["glm-5.3", "deepseek-v4.1-flash"], []],
}
EXPECT_TIER_OK_SMART = "qwen3.8-max"
EXPECT_TIER_OK_FAST = "glm-5.3"
EXPECT_MODEL_TIER = {
    "model_tier#0": "smart",   # glm-5.3
    "model_tier#1": "smart",   # deepseek-v4.1-flash
    "model_tier#2": "fast",    # qwen3.8-max
    "model_tier#3": "fast",    # ""
}
EXPECT_GB = {
    "gb_code#0": None,          # 啊 不在采样首位 ⇒ 下面按名字查
}
EXPECT_GB_CODE = {
    "网": 4588, "间": 2868, "论": 3459, "阿": 1602, "八": 1643, "擦": 1833,
    "啊": 1601, "芭": 1637, "匝": 5249,
    "A": None, "z": None, "0": None, " ": None, "": None,
}
EXPECT_GB_MULTI = {
    "网网": None, "ab": -6362, "a网": None, "网a": None,
}
EXPECT_TABLE_LEN = 7445
EXPECT_SCAN_LEN = 7445


def expand(x, units):
    if isinstance(x, str):
        m = re.match(UNIT_PAT, x)
        if m:
            return "".join(chr(n) for n in units[int(m.group(1))])
    return x


def _gb_all():
    """Python 侧独立扫全码点（**不**用 TS 的位图）⇒ {字符: 区位码}"""
    tbl = {}
    for cp in range(0x110000):
        b = chr(cp).encode("gb2312", errors="ignore")
        if len(b) == 2:
            tbl[chr(cp)] = (b[0] - 0xA0) * 100 + (b[1] - 0xA0)
    return tbl


_GB_ALL = None


def gb_all():
    global _GB_ALL
    if _GB_ALL is None:
        _GB_ALL = _gb_all()
    return _GB_ALL


def do_op(CAT, name, a, st):
    if name == "gb_code":
        return CAT._gb_code(a[0])
    if name == "gb_table_dump":
        tbl = gb_all()
        return sorted([[ch, code] for ch, code in tbl.items()], key=lambda x: x[1])
    if name == "gb_scan":
        frm, to = int(a[0]), int(a[1])
        out = []
        for cp in range(frm, to):
            b = chr(cp).encode("gb2312", errors="ignore")
            if len(b) == 2:
                out.append([cp, (b[0] - 0xA0) * 100 + (b[1] - 0xA0)])
        return out
    if name == "pinyin_initial":
        return CAT.pinyin_initial(a[0])
    if name == "bool_of_num":
        return bool(float(a[0]))
    if name == "pinyin_initials":
        return CAT.pinyin_initials(a[0])
    if name == "strip_term":
        return CAT.strip_term(a[0])
    if name == "course_stable_key":
        return CAT.course_stable_key(a[0])
    if name == "course_items":
        return CAT._course_items(a[0])
    if name == "build_course_aliases":
        return CAT.build_course_aliases(a[0])
    if name == "build_course_index":
        return CAT.build_course_index(a[0])
    if name == "split_model_code":
        return list(CAT._split_model_code(a[0]))
    if name == "build_model_aliases":
        return CAT.build_model_aliases(a[0])
    if name == "build_combined_aliases":
        return CAT.build_combined_aliases(a[0], a[1])
    if name == "tier_file_path":
        return CAT.tier_file_path()
    if name == "load_tiers":
        return list(CAT.load_tiers())
    if name == "model_tier":
        return CAT.model_tier(a[0])
    if name == "split_by_tier":
        return list(CAT.split_by_tier(a[0]))
    if name == "pick_model":
        return CAT.pick_model(a[0], a[1] if len(a) > 1 else None)
    if name == "pick_flagship":
        return CAT.pick_flagship(a[0])
    if name == "py_isdigit":
        return a[0].isdigit()
    if name == "vfs_set":
        st["vfs"][a[0]] = [float(a[1]), (a[2] or "").encode("utf-8")]
        return None
    if name == "vfs_del":
        st["vfs"].pop(a[0], None)
        return None
    if name == "reset_tier_cache":
        CAT._TIER_CACHE.update({"mtime": 0.0, "smart": None, "fast": None})
        return None
    if name == "tier_cache":
        return {"mtime": CAT._TIER_CACHE["mtime"],
                "smart": CAT._TIER_CACHE["smart"],
                "fast": CAT._TIER_CACHE["fast"]}
    if name == "real_load_tiers":
        return list(CAT.load_tiers())
    if name == "real_tier_cache":
        return {"mtime": CAT._TIER_CACHE["mtime"],
                "smart": CAT._TIER_CACHE["smart"],
                "fast": CAT._TIER_CACHE["fast"]}
    raise ValueError("未知 op: %s" % name)


def run_one(CAT, c):
    units = c.get("units") or []
    vfs = {}
    for p, e in (c.get("vfs") or {}).items():
        if "b64" in e:
            raw = base64.b64decode(e["b64"])
        else:
            raw = (e.get("text") or "").encode("utf-8")
        vfs[p] = [float(e.get("mtime", 0)), raw]
    st = {"vfs": vfs}

    def fake_getmtime(path):
        if path not in st["vfs"]:
            raise OSError(2, "No such file or directory", path)
        return st["vfs"][path][0]

    def fake_open(path, *a, **kw):
        if path not in st["vfs"]:
            raise FileNotFoundError(2, "No such file or directory", path)
        # ⚠️ newline=None ⇒ universal newlines（与 Python open() 默认一致）
        return io.TextIOWrapper(io.BytesIO(st["vfs"][path][1]),
                                 encoding=kw.get("encoding", "utf-8"),
                                 newline=None)

    CAT._TIER_CACHE.update({"mtime": 0.0, "smart": None, "fast": None})
    ops_out = []
    tmp = os.environ.get("CATALOG_DIFF_TMP", "")
    env = {}
    for k, v in (c.get("env") or {}).items():
        env[k] = v.replace("$TMP", tmp) if isinstance(v, str) else v

    p_env = mock.patch.dict(os.environ, env, clear=True)
    p_mt = mock.patch.object(CAT.os.path, "getmtime", side_effect=fake_getmtime)
    p_op = mock.patch("builtins.open", side_effect=fake_open)
    p_env.start()
    p_mt.start()
    p_op.start()
    try:
        for op in c["ops"]:
            name = op[0]
            a = [expand(x, units) for x in op[1:]]
            # ⚠️ real_* op 必须**摘掉** getmtime / open 补丁 ⇒ 走真实文件系统
            real = name.startswith("real_")
            if real:
                p_op.stop()
                p_mt.stop()
            try:
                ops_out.append(do_op(CAT, name, a, st))
            except Exception as e:      # noqa: BLE001 —— 判据要记类名
                ops_out.append({"__err__": {"py": type(e).__name__,
                                            "msg": str(e)}})
            finally:
                if real:
                    p_mt.start()
                    p_op.start()
    except Exception as e:                  # noqa: BLE001
        return {"_py_exc": "%s: %s" % (type(e).__name__, e)}
    finally:
        for p in (p_op, p_mt, p_env):
            try:
                p.stop()
            except Exception:               # noqa: BLE001
                pass
    return {"ops": ops_out,
            "tier_cache": {"mtime": CAT._TIER_CACHE["mtime"],
                           "smart": CAT._TIER_CACHE["smart"],
                           "fast": CAT._TIER_CACHE["fast"]}}


def py_side(out_path):
    sys.path.insert(0, REPO)
    import polymas_catalog as CAT
    with io.open(FIX, encoding="utf-8") as f:
        fx = json.load(f)
    res = {}
    for c in fx["cases"]:
        res[c["id"]] = run_one(CAT, c)
    with io.open(out_path, "w", encoding="ascii") as f:
        json.dump(res, f, ensure_ascii=True)
    return 0


def strip_msg(x):
    if isinstance(x, dict) and "__err__" in x:
        return {"__err__": {"py": x["__err__"].get("py")}}
    return x


def norm(x, cid):
    """⚠️ 真实文件系统用例的 mtime 是**环境值**：Python 秒 / Node 毫秒换算后
    末位浮点不可能逐位相同 ⇒ 只比语义（smart/fast 逐字 + mtime 同秒）。"""
    if cid.startswith("tier_real_") and isinstance(x, dict) and "mtime" in x:
        y = dict(x)
        y["mtime"] = "ENV"
        return y
    return x


def main(argv):
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    with io.open(FIX, encoding="utf-8") as f:
        fx = json.load(f)
    cases = fx["cases"]

    work = tempfile.mkdtemp(prefix="catdiff-")
    try:
        return run_all(cases, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def run_all(cases, work):
    # ⚠️ 真实文件系统用例要用的两个档位文件（一个带 BOM）
    real = os.path.join(work, "real")
    os.makedirs(real, exist_ok=True)
    plain = b'{"smart": ["a"], "fast": ["b"]}'
    with open(os.path.join(real, "tiers.json"), "wb") as f:
        f.write(plain)
    with open(os.path.join(real, "tiers_bom.json"), "wb") as f:
        f.write(bytes([0xEF, 0xBB, 0xBF]) + plain)

    pyo = os.path.join(work, "py.json")
    pyenv = dict(os.environ)
    pyenv["CATALOG_DIFF_TMP"] = work
    proc = subprocess.run([sys.executable, os.path.abspath(__file__),
                           "--py-side", pyo], capture_output=True, cwd=REPO,
                          env=pyenv)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="ascii").read())

    if shutil.which("node") is None:
        print("SKIP：找不到 node（TS 侧缺席）")
        return 3
    env = dict(os.environ)
    env["CATALOG_DIFF_TMP"] = work
    proc = subprocess.run(["node", TS_CLI, "--catalog-cases", FIX],
                          capture_output=True, cwd=REPO, env=env)
    if proc.returncode != 0:
        print("✗ TS 侧运行失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:6000])
        return 1
    ts = json.loads(proc.stdout.decode("ascii"))

    bad, indep_bad = 0, 0
    cover = {}
    n_ops = 0
    pin_seen, init_seen, strip_seen, csk_seen = {}, {}, {}, {}
    smc_seen, gb_seen, isdigit_seen = {}, {}, {}
    boolnum_seen = {}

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

        if norm(pr.get("tier_cache"), cid) != norm(tr.get("tier_cache"), cid):
            bad += 1
            print("✗ TS≠PY %s tier_cache" % cid)
            print("   PY=%r" % (pr.get("tier_cache"),))
            print("   TS=%r" % (tr.get("tier_cache"),))
        if cid.startswith("tier_real_"):
            pm = (pr.get("tier_cache") or {}).get("mtime")
            tm = (tr.get("tier_cache") or {}).get("mtime")
            # ⚠️ 不要求 > 0：文件不存在时两边都重置成 0.0。
            #    单位错（毫秒 vs 秒）时差值 ~1.7e9 ⇒ 照样抓得到。
            if not (isinstance(pm, (int, float)) and isinstance(tm, (int, float))
                    and abs(pm - tm) < 1.0):
                bad += 1
                print("✗ %s 真实 mtime 不同秒或非法: PY=%r TS=%r" % (cid, pm, tm))

        po, to = pr.get("ops") or [], tr.get("ops") or []
        if len(po) != len(to):
            bad += 1
            print("✗ op 数不一致 %s: PY=%d TS=%d" % (cid, len(po), len(to)))
            continue
        n_ops += len(po)
        for i, (a, b) in enumerate(zip(po, to)):
            if strip_msg(norm(a, cid)) != strip_msg(norm(b, cid)):
                bad += 1
                print("✗ TS≠PY %s op#%d %s" % (cid, i, c["ops"][i][0]))
                print("   PY=%r" % (a,))
                print("   TS=%r" % (b,))

        # ── 收集「输入 ⇒ 输出」供独立期望核对 ──
        for i, op in enumerate(c["ops"]):
            nm = op[0]
            arg = op[1] if len(op) > 1 else None
            got = po[i]
            if nm == "pinyin_initial" and isinstance(arg, str):
                pin_seen[arg] = got
            elif nm == "pinyin_initials" and isinstance(arg, str):
                init_seen[arg] = got
            elif nm == "strip_term" and isinstance(arg, str):
                strip_seen[arg] = got
            elif nm == "course_stable_key" and isinstance(arg, str):
                csk_seen[arg] = got
            elif nm == "split_model_code" and isinstance(arg, str):
                smc_seen[arg] = got
            elif nm == "gb_code" and isinstance(arg, str):
                gb_seen[arg] = got
            elif nm == "py_isdigit" and isinstance(arg, str):
                isdigit_seen[arg] = got
            elif nm == "bool_of_num" and isinstance(arg, str):
                boolnum_seen[arg] = got

        # ── 独立硬编码期望 ──
        if cid in EXPECT_TIER_PATH:
            if po and po[0] != EXPECT_TIER_PATH[cid]:
                indep_bad += 1
                print("✗ 硬编码 tier_file_path 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_TIER_PATH[cid], po[0]))
        if cid == "tier_default":
            if not po or po[0] != EXPECT_TIER_DEFAULT:
                indep_bad += 1
                print("✗ 硬编码 load_tiers 默认档不符: %r" % (po[0] if po else None,))
            for k, want in EXPECT_MODEL_TIER.items():
                idx = int(k.split("#")[1]) + 2
                if idx >= len(po) or po[idx] != want:
                    indep_bad += 1
                    print("✗ 硬编码 model_tier 不符 %s: 期望 %r 实际 %r"
                          % (k, want, po[idx] if idx < len(po) else None))
        if cid == "tier_file_ok":
            if not po or po[0] != [[EXPECT_TIER_OK_SMART], [EXPECT_TIER_OK_FAST]]:
                indep_bad += 1
                print("✗ 硬编码 tier_file_ok 档位不符: %r" % (po[0] if po else None,))
        if cid in EXPECT_TIER_REAL:
            if not po or po[0] != EXPECT_TIER_REAL[cid]:
                indep_bad += 1
                print("✗ 硬编码 %s 不符: 期望 %r 实际 %r"
                      % (cid, EXPECT_TIER_REAL[cid], po[0] if po else None))
        if cid in EXPECT_TIER_SWALLOWED:
            got = tr.get("tier_swallowed")
            if got != EXPECT_TIER_SWALLOWED[cid]:
                indep_bad += 1
                print("✗ 硬编码 tier_swallowed 不符 %s: 期望 %d 实际 %r"
                      % (cid, EXPECT_TIER_SWALLOWED[cid], got))
        if cid == "ma_selftest":
            got = po[0] if po else None
            if got != EXPECT_MA_SELFTEST:
                indep_bad += 1
                print("✗ 硬编码 build_model_aliases 不符")
                print("   期望 %r" % (EXPECT_MA_SELFTEST,))
                print("   实际 %r" % (got,))
            elif list(got.keys()) != EXPECT_MA_ORDER:
                indep_bad += 1
                print("✗ 硬编码 build_model_aliases 键序不符: %r" % (list(got.keys()),))
        if cid == "combined_selftest":
            got = po[0] if po else None
            if not isinstance(got, dict):
                indep_bad += 1
                print("✗ combined_selftest 应返回 dict: %r" % (got,))
            else:
                for k, want in EXPECT_COMBINED.items():
                    if got.get(k) != want:
                        indep_bad += 1
                        print("✗ 硬编码合并别名不符 %s: 期望 %r 实际 %r"
                              % (k, want, got.get(k)))
                for k in EXPECT_COMBINED_ABSENT_KEYS:
                    if k in got:
                        indep_bad += 1
                        print("✗ 图谱课不该有组合别名 %s" % k)
                vals = set(got.values())
                for v in EXPECT_COMBINED_ABSENT_VALUES:
                    if v in vals:
                        indep_bad += 1
                        print("✗ 翻转课不该出现在合并别名表的值里: %s" % v)
        if cid == "gb_table_all":
            if not po or len(po[0]) != EXPECT_TABLE_LEN:
                indep_bad += 1
                print("✗ 硬编码 GB2312 表长不符: %r" % (len(po[0]) if po else None,))
        if cid == "gb_scan_all":
            if not po or len(po[0]) != EXPECT_SCAN_LEN:
                indep_bad += 1
                print("✗ 硬编码 GB2312 扫描数不符: %r" % (len(po[0]) if po else None,))
        if cid in ("pick_model", "pick_flagship"):
            table = EXPECT_PICK if cid == "pick_model" else EXPECT_FLAGSHIP
            for k, want in table.items():
                idx = int(k.split("#")[1])
                if idx >= len(po) or po[idx] != want:
                    indep_bad += 1
                    print("✗ 硬编码 %s 不符 %s: 期望 %r 实际 %r"
                          % (cid, k, want, po[idx] if idx < len(po) else None))

    # ── 跨用例的独立期望 ──
    for ch, want in EXPECT_PIN_INITIAL.items():
        if ch in pin_seen and pin_seen[ch] != want:
            indep_bad += 1
            print("✗ 硬编码 pinyin_initial(%r) 不符: 期望 %r 实际 %r"
                  % (ch, want, pin_seen[ch]))
    for s, want in EXPECT_PIN_INITIALS.items():
        if s in init_seen and init_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 pinyin_initials(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, init_seen[s]))
    for s, want in EXPECT_STRIP.items():
        if s in strip_seen and strip_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 strip_term(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, strip_seen[s]))
    for s, want in EXPECT_CSK.items():
        if s in csk_seen and csk_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 course_stable_key(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, csk_seen[s]))
    for s in EXPECT_CSK_SHA1:
        got = csk_seen.get(s)
        if got is not None and not re.match("^c[0-9a-f]{6}$", str(got)):
            indep_bad += 1
            print("✗ %r 应落到 sha1 兜底（^c[0-9a-f]{6}$），实际 %r" % (s, got))
    for s, want in EXPECT_SMC.items():
        if s in smc_seen and smc_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 split_model_code(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, smc_seen[s]))
    for s, want in EXPECT_GB_CODE.items():
        if s in gb_seen and gb_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 gb_code(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, gb_seen[s]))
    for s, want in EXPECT_GB_MULTI.items():
        if s in gb_seen and gb_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 gb_code 多字符(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, gb_seen[s]))
    for s, want in EXPECT_ISDIGIT.items():
        if s in isdigit_seen and isdigit_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 isdigit(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, isdigit_seen[s]))
    for s, want in EXPECT_BOOL_NUM.items():
        if s in boolnum_seen and boolnum_seen[s] != want:
            indep_bad += 1
            print("✗ 硬编码 bool_of_num(%r) 不符: 期望 %r 实际 %r"
                  % (s, want, boolnum_seen[s]))

    # ⚠️ 防「断言根本没跑」的假绿：每张期望表都必须真的命中过至少一条
    for label, table, seen in (
            ("EXPECT_PIN_INITIAL", EXPECT_PIN_INITIAL, pin_seen),
            ("EXPECT_PIN_INITIALS", EXPECT_PIN_INITIALS, init_seen),
            ("EXPECT_STRIP", EXPECT_STRIP, strip_seen),
            ("EXPECT_CSK", EXPECT_CSK, csk_seen),
            ("EXPECT_SMC", EXPECT_SMC, smc_seen),
            ("EXPECT_GB_CODE", EXPECT_GB_CODE, gb_seen),
            ("EXPECT_ISDIGIT", EXPECT_ISDIGIT, isdigit_seen),
            ("EXPECT_BOOL_NUM", EXPECT_BOOL_NUM, boolnum_seen)):
        hit = sum(1 for k in table if k in seen)
        if hit == 0:
            indep_bad += 1
            print("✗ %s 一条都没命中 ⇒ 判据没牙齿" % label)

    print()
    print("对拍 %d 条 / %d 个 op | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), n_ops, bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
