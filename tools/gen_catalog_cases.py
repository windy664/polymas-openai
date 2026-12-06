#!/usr/bin/env python3
"""gen_catalog_cases.py —— 生成阶段 5b（课程目录 / 模型清单）的对拍用例。

用法：python3 -u tools/gen_catalog_cases.py
产物：tools/fixtures/catalog_cases.json

⭐ 档位文件走**虚拟文件系统**（vfs）⇒ 判据零落盘，不污染任何真实文件。
⚠️ 孤立代理对**不能**写进 fixture：json.dump(ensure_ascii=False) 写不出去，
   Node 读回来还会被替换成 U+FFFD ⇒ 用例里写 `$uN` 占位，两侧运行时按
   用例的 `units` 表（UTF-16 码元列表）拼出字符串。
"""
from __future__ import annotations

import base64
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tools", "fixtures", "catalog_cases.json")

NL = chr(10)
CR = chr(13)
FW_SPACE = chr(0x3000)
FW_HYPHEN = chr(0xFF0D)
FW_LPAR = chr(0xFF08)
FW_RPAR = chr(0xFF09)
FW_DIGITS = chr(0xFF12) + chr(0xFF10) + chr(0xFF12) + chr(0xFF16)   # ２０２６
ALPHA = chr(0x391)
SIGMA = chr(0x3A3)
EMOJI = chr(0x1F600)
PARTY = chr(0x1F389)
BULLET = chr(0x30FB)      # ・（GB2312 a1a4）
EMDASH = chr(0x2015)      # ―（GB2312 a1aa）
MIDDOT = chr(0xB7)        # ·（GBK 解出来的，不是 Python gb2312 的）
EMDASH2 = chr(0x2014)     # —（GBK 解出来的）
EURO = chr(0x20AC)
CIRCLED1 = chr(0x2460)
FW1 = chr(0xFF11)
MATHBOLD0 = chr(0x1D7CE)

CASES: list[dict] = []


def case(cid, ops, covers=(), env=None, vfs=None, units=None):
    d = {"id": cid, "ops": ops, "covers": list(covers),
         # ⚠️ HOME 必须给：Python expanduser 的 pwd 回退与 Node homedir() 不可对拍
         "env": env if env is not None else {"HOME": "/fake/home"}}
    if vfs is not None:
        d["vfs"] = vfs
    if units is not None:
        d["units"] = units
    CASES.append(d)


# ── A. GB2312 区位码 ────────────────────────────────────────────────
case("gb_table_all", [["gb_table_dump", None]], ["gb_table"])
case("gb_scan_all", [["gb_scan", 0, 0x110000]], ["gb_scan"])

GB_SAMPLES = [
    "啊", "阿", "八", "擦", "搭", "蛾", "发", "噶", "哈", "击", "喀", "垃", "妈",
    "拿", "哦", "啪", "期", "然", "撒", "塌", "挖", "昔", "压", "匝",
    "网", "间", "论", "安", "全", "导", "空", "络", "程", "序", "设", "计",
    "基", "础", "高", "等", "数", "学", "思", "想", "道", "德", "与", "法", "治",
    "国", "家", "教", "育", "职", "业", "生", "涯", "规", "划", "形", "势", "政", "策",
    "芭", "匕", "一", chr(0x9FFF), BULLET, EMDASH, MIDDOT, EMDASH2, "中",
    chr(0x9FA5), chr(0x9F84),
    "A", "z", "0", " ", "", EURO, EMOJI, CIRCLED1, FW1, MATHBOLD0,
]
case("gb_code_samples", [["gb_code", c] for c in GB_SAMPLES], ["gb_code"])

case("gb_code_multi",
     [["gb_code", "网网"], ["gb_code", "网" + EMOJI], ["gb_code", "ab"],
      ["gb_code", "a网"], ["gb_code", "网a"], ["gb_code", "网 "],
      ["gb_code", " 网"], ["gb_code", EURO + "网"], ["gb_code", "网" + EURO],
      ["gb_code", "啊阿"], ["gb_code", "$u0"], ["gb_code", "$u1"],
      ["gb_code", "$u2"]],
     ["gb_code", "gb_multi"],
     units=[[0xD800], [0x7F51, 0xD800], [0x7F51, 0x7F51]])

# ── B. 拼音首字母 ──────────────────────────────────────────────────
PIN_SINGLE = [
    "啊", "阿", "八", "擦", "搭", "蛾", "发", "噶", "哈", "击", "喀", "垃", "妈",
    "拿", "哦", "啪", "期", "然", "撒", "塌", "挖", "昔", "压", "匝",
    "网", "间", "论", "安", "全", "导", "空", "络", "芭", "一", chr(0x9FFF),
    BULLET, EMDASH, MIDDOT, EMDASH2, EURO, EMOJI, CIRCLED1, "中",
    chr(0x9FA5), chr(0x9F84), FW1, MATHBOLD0,
]
case("pin_single", [["pinyin_initial", c] for c in PIN_SINGLE], ["pinyin_initial"])

case("pin_ascii",
     [["pinyin_initial", c] for c in
      ["A", "a", "z", "Z", "0", "9", "_", "-", " ", "", "ab", "a1", "a b",
       "A-B", chr(9), NL, "~", "@", "[", "]", "{", "}", "0a", "a0"]],
     ["pinyin_initial", "pin_ascii"])

case("pin_initials",
     [["pinyin_initials", s] for s in
      ["网络空间安全导论", "程序设计基础", "高等数学I(理)", "思想道德与法治",
       "国家安全教育", "职业生涯规划", "形势与政策", "", "abc", "ABC123", "a-b",
       "网络 空间", "网络" + EMOJI + "空间", ALPHA + SIGMA, "啊", "阿八",
       "2026", "-", "课程2026年秋冬学期"]],
     ["pinyin_initials"])

# ── C. strip_term ──────────────────────────────────────────────────
STRIP = [
    "程序设计基础2026年秋冬学期",
    "高等数学I(理)2026年秋冬学期",
    "26-27-1思想道德与法治",
    "形势与政策-2026-2027-1",
    "网络空间安全导论",
    "26-27" + FW_LPAR + "1" + FW_RPAR + "思想道德与法治",
    "26-27(1)思想道德与法治",
    "26-27思想道德与法治",
    "26 - 27 思想道德与法治",
    "26" + FW_HYPHEN + "27" + FW_HYPHEN + "1 思想道德与法治",
    "2026/2027 形势与政策",
    "2026年 秋冬 学期 课程",
    "2026年秋冬学期",
    "2026年秋冬学期abc",
    "x2026年秋冬学期",
    "2026年秋冬学",
    "2026-2027-1",
    "2026-2027",
    "2026/2027",
    "2026",
    "  程序设计基础  ",
    "程序设计基础 2026年秋冬学期  ",
    "-" + FW_HYPHEN + "程序设计基础" + FW_HYPHEN + "-",
    "",
    "   ",
    "-",
    FW_HYPHEN,
    " - " + FW_HYPHEN + " ",
    "2026年秋冬学期2027年秋冬学期",
    "26-27-1 26-28-1 课程",
    "课程2026年秋冬学期" + NL + "第二行",
    "课程" + NL + "2026年秋冬学期",
    "课程" + CR + "2026年秋冬学期",
    "课程" + NL,
    "课程" + NL + NL,
    FW_DIGITS + "年秋冬学期",
    "2026年秋冬学期" + FW_SPACE + "全角空格",
    "课程-2026-2027-1-尾",
    "26-27-1",
    "26-27-1-",
    "26-27--1x",
    "12-34-5",
    "12-34",
    "1-2",
    "26-27" + NL + "课程",
    "2026年" + NL + "秋冬学期",
    "  26-27-1  ",
    FW_HYPHEN + FW_HYPHEN + "课程",
    "课程" + FW_HYPHEN,
    "课程 2026 / 2027 尾",
    "课程" + chr(9) + "2026年秋冬学期",
    "课程" + chr(11) + "2026年秋冬学期",
    "课程" + chr(0x85) + "2026年秋冬学期",
    "课程" + chr(0x1C) + "2026年秋冬学期",
    "课程" + chr(0xA0) + "2026年秋冬学期",
    # ⚠️ 全角空格夹在「年…学期」中间 ⇒ 测 [\s一-鿿]* 里的 \u3000
    "2026年" + FW_SPACE + "秋冬" + FW_SPACE + "学期",
    "课程" + FW_SPACE + "2026年" + FW_SPACE + "秋冬学期",
    # ⚠️ 非 ASCII 数字（Unicode Nd）：必须能被剥掉，且**不能**落到「整串剥光 ⇒ 回退原名」。
    #    否则把 Nd 换成 [0-9] 的变异不可观测 —— 变异测试实测抓到过这个盲区。
    "课程２０２６年秋冬学期",
    "课程٢٠٢٦年秋冬学期",
    "２０-２１(1)课程",
    "课程" + chr(0xFF11) + chr(0xFF12) + chr(0xFF13) + "年秋冬学期",
]
case("strip_all", [["strip_term", s] for s in STRIP], ["strip_term"])

case("strip_nonstr",
     [["strip_term", None], ["strip_term", 0], ["strip_term", 123],
      ["strip_term", True], ["strip_term", False], ["strip_term", []],
      ["strip_term", {}], ["strip_term", ["a"]], ["strip_term", {"a": 1}],
      ["strip_term", 1.5]],
     ["strip_term", "strip_nonstr"])

case("strip_units",
     [["strip_term", "$u0"], ["strip_term", "$u1"], ["strip_term", "$u2"]],
     ["strip_term", "strip_units"],
     units=[[0xD800], [0x7F51, 0xD800], [0xD800, 0x41]])

# ⚠️ 裸 JS number 的 truthy（NaN / ±Infinity 在 Python 是 True）—— 变异测试抓到的盲区
case("bool_num",
     [["bool_of_num", s] for s in
      ["nan", "Infinity", "-Infinity", "0", "-0", "1", "-1", "0.5"]],
     ["bool_of_num"])

# ── D. course_stable_key ───────────────────────────────────────────
case("csk_all",
     [["course_stable_key", s] for s in
      ["程序设计基础2026年秋冬学期", "程序设计基础2027年秋冬学期",
       "高等数学I(理)2026年秋冬学期", "26-27-1思想道德与法治", "网络空间安全导论",
       "国家安全教育", "职业生涯规划", "形势与政策-2026-2027-1", "", "   ",
       "-" + FW_HYPHEN, "2026年秋冬学期", "English Course 101", "CS101", "123",
       "a-b_c", "ABC", "abc def", "课程ABC123", chr(0xFF21) + chr(0xFF22) + chr(0xFF23),
       PARTY, PARTY + PARTY, "2026", "26-27-1", "x2026年秋冬学期",
       "课程２０２６年秋冬学期", "２０-２１(1)课程", "课程٢٠٢٦年秋冬学期"]],
     ["course_stable_key"])

case("csk_units",
     [["course_stable_key", "$u0"], ["course_stable_key", "$u1"],
      ["course_stable_key", "$u2"]],
     ["course_stable_key", "sha1_encode"],
     units=[[0xD800], [0x41, 0xD800], [0xD800, 0x41]])

# ── E. 课程项 / 别名 / 索引 ────────────────────────────────────────
COURSES_SELFTEST = [
    {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
    {"courseName": "高等数学I(理)2026年秋冬学期", "courseType": "mapCourse", "courseId": "2"},
    {"courseName": "26-27-1思想道德与法治", "courseType": "hikeAiCourse", "courseId": "3"},
    {"courseName": "国家安全教育", "courseType": "hikeAiCourse", "courseId": "4"},
    {"courseName": "网络空间安全导论", "courseType": "hikeAiCourse", "courseId": "5"},
    {"courseName": "职业生涯规划", "courseType": "hikeAiCourse", "courseId": "6"},
    {"courseName": "26-27（1）思想道德与法治", "courseType": "spocCourse", "courseId": "7"},
    {"courseName": "形势与政策-2026-2027-1", "courseType": "spocCourse", "courseId": "8"},
]
CODES_SELFTEST = [
    "deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
    "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini", "doubao-seed-evolving",
    "Doubao-Seed-2.1-turbo", "glm-5.3-flash", "glm-5.3", "qwen3.7-max",
]

case("items_selftest", [["course_items", COURSES_SELFTEST]], ["course_items"])
case("aliases_selftest",
     [["build_course_aliases", COURSES_SELFTEST],
      ["build_course_index", COURSES_SELFTEST]],
     ["build_course_aliases", "build_course_index"])

case("items_filter",
     [["course_items", [
         {"courseName": "A", "courseType": "hikeAiCourse", "courseId": "1"},
         {"courseName": "B", "courseType": "spocCourse", "courseId": "2"},
         {"courseName": "", "courseType": "hikeAiCourse", "courseId": "3"},
         {"courseType": "hikeAiCourse", "courseId": "4"},
         {"courseName": "C", "courseId": "5"},
         {"courseName": "D", "courseType": "mapCourse"},
         {"courseName": "E", "courseType": "hikeAiCourse", "appCode": "app-6"},
         {"name": "F", "courseType": "hikeAiCourse", "courseId": "7"},
         {"courseName": "G", "name": "G2", "courseType": "hikeAiCourse", "courseId": "8"},
         {"courseName": "H", "courseType": "hikeAiCourse", "courseId": 0},
         {"courseName": "I", "courseType": "hikeAiCourse", "courseId": ""},
         {"courseName": 123, "courseType": "hikeAiCourse", "courseId": "9"},
         {"courseName": "J", "courseType": "hikeAiCourse", "courseId": ["x"]},
         "字符串课程", 42, None, [], ["x"],
         {"courseName": "K", "courseType": "HIKEAICOURSE", "courseId": "10"},
         {"courseName": "L", "courseType": "hikeAiCourse ", "courseId": "11"},
         {"courseName": "M", "courseType": "", "courseId": "12"},
         {"courseName": "N", "courseType": None, "courseId": "13"},
         {"courseName": "O", "courseType": 0, "courseId": "14"},
         # ⚠️ NaN 是 truthy（Python bool(float("nan")) == True）⇒ 课程名是 "nan"
         {"courseName": float("nan"), "courseType": "hikeAiCourse", "courseId": "15"},
         {"courseName": float("inf"), "courseType": "hikeAiCourse", "courseId": "16"},
     ]]],
     ["course_items", "items_filter"])

case("items_empty",
     [["course_items", []], ["course_items", None], ["course_items", 0],
      ["course_items", ""], ["course_items", {}], ["course_items", False],
      ["build_course_aliases", []], ["build_course_index", []],
      ["build_course_aliases", None]],
     ["course_items", "items_empty"])

case("items_nonlist",
     [["course_items", "ab"], ["course_items", {"a": 1}],
      ["course_items", 5], ["course_items", True]],
     ["course_items", "items_nonlist"])

case("aliases_conflict",
     [["build_course_aliases", [
         {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
         {"courseName": "程序设计基础2027年秋冬学期", "courseType": "mapCourse", "courseId": "2"},
     ]],
      ["build_course_aliases", [
         {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
         {"courseName": "程序设计基础2027年秋冬学期", "courseType": "mapCourse", "courseId": "2"},
         {"courseName": "程序设计基础2028年秋冬学期", "courseType": "mapCourse", "courseId": "3"},
     ]],
      ["build_course_aliases", [
         {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": ""},
         {"courseName": "程序设计基础2027年秋冬学期", "courseType": "mapCourse", "courseId": ""},
     ]],
      # ⭐ 同一个 courseId ⇒ 哈希相同 ⇒ 撞车 ⇒ 走 `-2` / `-3` 后缀
      ["build_course_aliases", [
         {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
         {"courseName": "程序设计基础2027年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
         {"courseName": "程序设计基础2028年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
     ]],
      ["build_course_index", [
         {"courseName": "程序设计基础2026年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
         {"courseName": "程序设计基础2027年秋冬学期", "courseType": "mapCourse", "courseId": "1"},
     ]]],
     ["build_course_aliases", "aliases_conflict"])

case("index_dupname",
     [["build_course_index", [
         {"courseName": "同名课", "courseType": "hikeAiCourse", "courseId": "1"},
         {"courseName": "同名课", "courseType": "hikeAiCourse", "courseId": "2"},
     ]],
      ["build_course_aliases", [
         {"courseName": "同名课", "courseType": "hikeAiCourse", "courseId": "1"},
         {"courseName": "同名课", "courseType": "hikeAiCourse", "courseId": "2"},
     ]]],
     ["build_course_index", "index_dupname"])

# ── F. 模型短名 ────────────────────────────────────────────────────
case("smc_all",
     [["split_model_code", c] for c in
      ["glm-5.3-flash", "qwen3.8-max", "Doubao-Seed-2.1-pro", "deepseek-v4.1-flash",
       "", "glm", "glm-", "glm--", "qwen3.8", "qwen3.8-", "v1.5", "vv1", "1.5",
       "-glm", "GLM-5.3", "doubao_seed_2.1_pro", "doubao-seed-seed-2.1", "a_b_c",
       "qwen3.8-max-extra", "qwen3.8.1-max", "qwen3-max", "qwen3--max",
       "qwen-3.8-max", "qwen3.8-1", "qwen3.8-" + FW1, ALPHA + SIGMA + "-1",
       ALPHA + SIGMA + SIGMA, "x" + NL + "y", "x" + NL, "  glm-5.3  ", "seed-",
       "-seed-", "a1b2", "a1-b2", "a1b", "1a", "a.b", "a-.b", "-", "--",
       "seed-seed-x", "SEED-2", "Seed_2", "v", "vv", "v.", ".5", "5.", "1.2.3",
       "glm-５.３-flash", "qwen３.８-max", "glm-５.３-２"]],
     ["split_model_code"])

case("smc_nonstr",
     [["split_model_code", None], ["split_model_code", 0], ["split_model_code", 123],
      ["split_model_code", True], ["split_model_code", ["glm-5.3"]],
      ["split_model_code", {"a": 1}]],
     ["split_model_code", "smc_nonstr"])

case("ma_selftest", [["build_model_aliases", CODES_SELFTEST]], ["build_model_aliases"])

case("ma_variants",
     [["build_model_aliases", ["glm-5.3"]],
      ["build_model_aliases", ["glm-5.3", "glm-5.3-flash"]],
      ["build_model_aliases", ["glm-5.3-flash", "glm-5.3"]],
      ["build_model_aliases", ["qwen3.8-max", "qwen3.8-flash", "qwen3.7-max"]],
      ["build_model_aliases", ["doubao-seed-2.1-pro", "Doubao-Seed-2.0-mini"]],
      ["build_model_aliases", ["a1", "a2"]],
      ["build_model_aliases", ["a-1", "a-2"]],
      ["build_model_aliases", ["a-1-2", "a-1-3"]],
      ["build_model_aliases", ["x-1", "x-2", "y-1"]],
      ["build_model_aliases", ["glm", "glm-5.3"]],
      ["build_model_aliases", ["GLM-5.3", "glm-5.3-flash"]],
      ["build_model_aliases", ["glm-5.3", "GLM-5.3"]],
      ["build_model_aliases", []],
      ["build_model_aliases", None],
      ["build_model_aliases", ["", "x"]],
      ["build_model_aliases", [None, "x", 0, 5]],
      # ⚠️ 空列表是 falsy（Python `if c`）⇒ 不该进 codes
      ["build_model_aliases", [[], "x"]],
      ["build_model_aliases", [{}, "x"]],
      ["build_model_aliases", [False, "x"]],
      ["build_model_aliases", ["qwen3.8-1", "qwen3.8-2"]],
      ["build_model_aliases", ["qwen3.8-" + FW1, "qwen3.8-2"]],
      ["build_model_aliases", ["qwen1.5", "qwen2.5"]],
      ["build_model_aliases", ["fam-v1", "fam-v2"]],
      ["build_model_aliases", ["fam-1", "fam-2"]],
      ["build_model_aliases", ["solo"]],
      ["build_model_aliases", ["solo-var"]],
      ["build_model_aliases", ["solo-v1"]],
      ["build_model_aliases", ["solo-1"]],
      ["build_model_aliases", ["solo", "solo"]],
      ["build_model_aliases", ["solo", "solo", "solo"]],
      ["build_model_aliases", "ab"],
      ["build_model_aliases", {"a": 1}],
      ["build_model_aliases", 5],
      ["build_model_aliases", [1, 2, 3]],
      ["build_model_aliases", ["A-B", "a-b"]],
      ["build_model_aliases", ["x" + NL + "y", "x" + NL + "z"]],
      # ⭐ 同家族 + 同变体 + 不同版本 ⇒ 第二次撞名 ⇒ 必须退回「家族-版本-变体」
      ["build_model_aliases", ["qwen3.8-flash", "qwen3.7-flash"]],
      ["build_model_aliases", ["x-1-a", "x-2-a"]],
      ["build_model_aliases", ["x-1-a", "x-2-a", "x-3-a"]],
      # ⭐ 家族名被优先表占了 + 变体是**数字**（跳过「家族-变体」）⇒ 只剩「家族-版本-变体」。
      #    变异测试抓到：把候选里的「-变体」后缀去掉，在旧用例集里完全不可观测。
      ["build_model_aliases", ["glm-5.3", "glm-5.3-2"]],
      ["build_model_aliases", ["qwen3.8-max", "qwen3.8-1"]],
      ["build_model_aliases", ["doubao-seed-2.1-pro", "doubao-seed-2.1-2"]],
     ],
     ["build_model_aliases", "ma_variants"])

# ── G. 合并别名 ────────────────────────────────────────────────────
case("combined_selftest",
     [["build_combined_aliases", COURSES_SELFTEST, CODES_SELFTEST]],
     ["build_combined_aliases"])

case("combined_variants",
     [["build_combined_aliases", [], CODES_SELFTEST],
      ["build_combined_aliases", COURSES_SELFTEST, []],
      ["build_combined_aliases", None, None],
      ["build_combined_aliases", [
          {"courseName": "网络空间安全导论", "courseType": "hikeAiCourse", "courseId": "5"},
          {"courseName": "网络空间安全导论", "courseType": "mapCourse", "courseId": "6"},
      ], ["glm-5.3", "qwen3.8-max"]],
      ["build_combined_aliases", [
          {"courseName": "", "courseType": "hikeAiCourse", "courseId": "5"},
      ], ["glm-5.3"]],
      ["build_combined_aliases", [
          {"courseName": "课A", "courseType": "hikeAiCourse", "courseId": "1"},
          {"courseName": "课B", "courseType": "hikeAiCourse", "courseId": "2"},
      ], ["glm-5.3"]],
      ["build_combined_aliases", [
          {"courseName": "课A", "courseType": "mapCourse", "courseId": "1"},
      ], ["glm-5.3"]],
      ["build_combined_aliases", "ab", ["glm-5.3"]],
      ["build_combined_aliases", COURSES_SELFTEST, 5],
     ],
     ["build_combined_aliases", "combined_variants"])

# ── H. 档位（虚拟文件系统）──────────────────────────────────────────
T = "/fake/tiers.json"


def vfs(text=None, b64=None, mtime=1000.5, path=T):
    e = {"mtime": mtime}
    if b64 is not None:
        e["b64"] = b64
    else:
        e["text"] = text if text is not None else ""
    return {path: e}


TIER_ENV = {"HOME": "/fake/home", "POLYMAS_TIER_FILE": T}

case("tier_path", [["tier_file_path", None]], ["tier_file_path"],
     env={"HOME": "/fake/home"})
case("tier_path_env", [["tier_file_path", None]], ["tier_file_path", "tier_path_env"],
     env=TIER_ENV)
case("tier_path_env_ws", [["tier_file_path", None]],
     ["tier_file_path", "tier_path_env_ws"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": "  " + T + "  "})
case("tier_path_env_blank", [["tier_file_path", None]],
     ["tier_file_path", "tier_path_env_blank"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": "   "})
case("tier_path_env_tab", [["tier_file_path", None]],
     ["tier_file_path", "tier_path_env_tab"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": chr(9) + T + NL})
case("tier_path_home_empty", [["tier_file_path", None]],
     ["tier_file_path", "tier_path_home_empty"], env={"HOME": ""})
case("tier_path_home_rel", [["tier_file_path", None]],
     ["tier_file_path", "tier_path_home_rel"], env={"HOME": "rel/home"})

case("tier_default",
     [["load_tiers", None], ["tier_cache", None],
      ["model_tier", "glm-5.3"], ["model_tier", "deepseek-v4.1-flash"],
      ["model_tier", "qwen3.8-max"], ["model_tier", ""],
      ["model_tier", "  glm-5.3  "], ["model_tier", None], ["model_tier", 0],
      ["model_tier", 5], ["model_tier", ["glm-5.3"]],
      ["split_by_tier", ["glm-5.3", "qwen3.8-max", "deepseek-v4.1-flash"]],
      ["split_by_tier", []], ["split_by_tier", None], ["split_by_tier", "ab"],
      ["split_by_tier", {"glm-5.3": 1, "x": 2}]],
     ["load_tiers", "model_tier", "split_by_tier"])

Q = chr(34)
# ⚠️ 真带 CRLF 的档位文件（测 universal newlines 翻译）
CRLF_JSON = "{" + CR + NL + Q + "smart" + Q + ": [" + Q + "a" + Q + "]" + CR + NL + "}"
# ⚠️ 只带 CR 的（Python universal newlines 也会翻成 LF）
CR_JSON = "{" + CR + Q + "smart" + Q + ": [" + Q + "a" + Q + "]}" + CR

for cid, text in [
    ("tier_file_ok", '{"smart": ["qwen3.8-max"], "fast": ["glm-5.3"]}'),
    ("tier_file_smart_only", '{"smart": ["a", "b"]}'),
    ("tier_file_fast_only", '{"fast": ["a"]}'),
    ("tier_file_empty_dict", "{}"),
    ("tier_file_not_dict", '["a"]'),
    ("tier_file_smart_not_list", '{"smart": "a", "fast": 1}'),
    ("tier_file_null", "null"),
    ("tier_file_num", "5"),
    ("tier_file_str", '"x"'),
    ("tier_file_bad_json", "{"),
    ("tier_file_trailing", '{"smart": ["a"]} x'),
    ("tier_file_empty", ""),
    ("tier_file_ws", "   "),
    ("tier_file_crlf", CRLF_JSON),
    ("tier_file_cr", CR_JSON),
    ("tier_file_nan", '{"smart": [NaN, Infinity, -Infinity]}'),
    ("tier_file_nested", '{"smart": [{"a": 1}, [1], null, true, 1.5, "x"]}'),
    ("tier_file_dupkey", '{"smart": ["a"], "smart": ["b"]}'),
    ("tier_file_smart_null", '{"smart": null, "fast": null}'),
    ("tier_file_smart_empty", '{"smart": [], "fast": []}'),
    # ⚠️ fast 里放**非字符串**（变异测试抓到：fast 那行没走 str() 时不可观测）
    ("tier_file_fast_nested", '{"smart": ["s"], "fast": [{"a": 1}, [1], null, true, 1.5, "x"]}'),
]:
    case(cid,
         [["load_tiers", None], ["tier_cache", None],
          ["model_tier", "a"], ["model_tier", "b"], ["model_tier", "qwen3.8-max"],
          ["model_tier", "glm-5.3"],
          ["split_by_tier", ["a", "b", "qwen3.8-max", "glm-5.3"]]],
         ["load_tiers", "tier_file"],
         env=TIER_ENV, vfs=vfs(text=text))

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


BOM = bytes([0xEF, 0xBB, 0xBF])
case("tier_file_bom2",
     [["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_file_bom2"],
     env=TIER_ENV,
     vfs=vfs(b64=_b64(BOM + b'{"smart": ["a"]}')))
case("tier_file_bad_utf8",
     [["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_file_bad_utf8"],
     env=TIER_ENV,
     vfs=vfs(b64=_b64(b'{"smart": ["' + bytes([0xFF]) + b'"]}')))

case("tier_cache_hit",
     [["load_tiers", None], ["tier_cache", None],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_mtime_changed",
     [["load_tiers", None], ["tier_cache", None],
      ["vfs_set", T, 2000.5, '{"smart": ["b"]}'],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_mtime"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_same_mtime",
     [["load_tiers", None], ["tier_cache", None],
      ["vfs_set", T, 1000.5, '{"smart": ["b"]}'],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_same_mtime"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_reset",
     [["load_tiers", None], ["tier_cache", None],
      ["reset_tier_cache", None], ["tier_cache", None],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_reset"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_file_gone",
     [["load_tiers", None], ["tier_cache", None],
      ["vfs_del", T],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_file_gone"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_file_appears",
     [["load_tiers", None], ["tier_cache", None],
      ["vfs_set", T, 1000.5, '{"smart": ["b"]}'],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_file_appears"],
     env=TIER_ENV)
case("tier_cache_twice_changed",
     [["load_tiers", None],
      ["vfs_set", T, 2000.5, '{"smart": ["b"]}'],
      ["load_tiers", None],
      ["vfs_set", T, 3000.5, '{"smart": ["c"]}'],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_twice"],
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}'))
case("tier_cache_mtime_zero",
     [["load_tiers", None], ["tier_cache", None],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_mtime_zero"],
     # ⚠️ 文件 mtime 恰为 0.0 == 缓存初值 ⇒ 只能靠 `smart is None` 触发重读
     env=TIER_ENV, vfs=vfs(text='{"smart": ["a"]}', mtime=0.0))
case("tier_cache_bad_then_good",
     [["load_tiers", None], ["tier_cache", None],
      ["vfs_set", T, 2000.5, '{"smart": ["b"]}'],
      ["load_tiers", None], ["tier_cache", None]],
     ["load_tiers", "tier_cache_bad_then_good"],
     env=TIER_ENV, vfs=vfs(text="{"))

# ── H2. 真实文件系统（端到端验 realCatalogIo：真 statSync / readFileSync）──
# ⚠️ 判据脚本会把 $TMP 换成临时目录，并预先写好 real/tiers.json 与 real/tiers_bom.json
case("tier_real_fs",
     [["real_load_tiers", None], ["real_tier_cache", None]],
     ["load_tiers", "tier_real_fs"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": "$TMP/real/tiers.json"})
case("tier_real_fs_bom",
     [["real_load_tiers", None], ["real_tier_cache", None]],
     ["load_tiers", "tier_real_fs_bom"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": "$TMP/real/tiers_bom.json"})
case("tier_real_fs_missing",
     [["real_load_tiers", None], ["real_tier_cache", None]],
     ["load_tiers", "tier_real_fs_missing"],
     env={"HOME": "/fake/home", "POLYMAS_TIER_FILE": "$TMP/real/nope.json"})

# ── I. pick_model / pick_flagship ──────────────────────────────────
case("pick_model",
     [["pick_model", CODES_SELFTEST, None],
      ["pick_model", ["brand-new-model"], None],
      ["pick_model", [], None],
      ["pick_model", None, None],
      ["pick_model", ["qwen3.8-max"], None],
      ["pick_model", ["GLM-5.3"], None],
      ["pick_model", ["a", "b"], ["b"]],
      ["pick_model", ["a", "b"], ["c"]],
      ["pick_model", ["a", "b"], []],
      ["pick_model", ["a", "b"], None],
      ["pick_model", ["a"], None],
      ["pick_model", [None, "x"], None],
      ["pick_model", [0, "x"], None],
      ["pick_model", ["deepseek-v4.1-flash", "glm-5.3"], None],
      ["pick_model", ["glm-5.3", "deepseek-v4.1-flash"], None],
      ["pick_model", [1, 2], None],
      ["pick_model", "ab", None],
      ["pick_model", {"a": 1}, None],
      ["pick_model", ["x"], 5],
      ["pick_model", ["x"], "ab"],
      ["pick_model", ["x"], {"a": 1}],
      ["pick_model", 5, None],
      ["pick_model", True, None],
      ["pick_model", ["x", "y"], ["y", "x"]],
      ["pick_model", [""], None],
      ["pick_model", [0], None],
      ["pick_model", [False], None],
      # ⚠️ 命中但**假值**（0）⇒ Python 的 `if hit:` 不成立 ⇒ 继续走兜底
      ["pick_model", [0], ["0"]],
      ["pick_model", [""], [""]],
      ["pick_model", [None], ["None"]],
     ],
     ["pick_model"])

case("pick_flagship",
     [["pick_flagship", ["glm-5.3"]], ["pick_flagship", ["GLM-5.3"]],
      ["pick_flagship", ["qwen3.8-max"]], ["pick_flagship", []],
      ["pick_flagship", None], ["pick_flagship", ["glm-5.3", "x"]],
      ["pick_flagship", ["x", "glm-5.3"]], ["pick_flagship", [0, "glm-5.3"]],
      ["pick_flagship", ["", "glm-5.3"]], ["pick_flagship", ["glm-5.3-flash"]],
      ["pick_flagship", "ab"], ["pick_flagship", {"glm-5.3": 1}],
      ["pick_flagship", 5], ["pick_flagship", [None]],
      ["pick_flagship", ["glm-5.3", "GLM-5.3"]]],
     ["pick_flagship"])

# ── J. isdigit（模型短名的变体判定用）───────────────────────────────
case("isdigit_all",
     [["py_isdigit", s] for s in
      ["", "0", "12", "a", "1a", "a1", CIRCLED1, chr(0xB2), chr(0xB3), chr(0xB9),
       chr(0x1369), chr(0x136A), chr(0x1371), chr(0x1372), chr(0x2460), chr(0x2468),
       chr(0x2469), chr(0x246C), chr(0x2474), chr(0x2475), chr(0x2488), chr(0x2490),
       chr(0x24EA), chr(0x24F5), chr(0x24F6), chr(0x24FF), chr(0x2500),
       chr(0x2776), chr(0x277F), chr(0x2780), chr(0x2789), chr(0x278A),
       chr(0xFF11), MATHBOLD0, chr(0x1D7CF), chr(0x1F600), "①1", "1①",
       chr(0x10A40), chr(0x10A43), chr(0x1F100), chr(0x1F10A), " ", "-",
       chr(0x660), chr(0x6F0), chr(0x966), chr(0x9E6), chr(0xA66), chr(0xAE6)]],
     ["py_isdigit"])


def main() -> None:
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"meta": {"generated_by": "tools/gen_catalog_cases.py",
                            "count": len(CASES)},
                   "cases": CASES}, f, ensure_ascii=False, indent=1)
    n_ops = sum(len(c["ops"]) for c in CASES)
    print("已写 %s：%d 条用例 / %d 个 op" % (OUT, len(CASES), n_ops))


if __name__ == "__main__":
    main()
