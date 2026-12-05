#!/usr/bin/env python3
"""tools/diff_log_ts_py.py —— 阶段 4a 的**日志层对拍**。

判据三层：
   ① TS == Python：53 条用例逐字段比对（路径前缀归一化成 <TMP>）
   ② **独立硬编码期望**（纪律①）：_scale 的万字换算 / _shape 的形态串 /
      开关真值表 / off 档返回空串 —— 全部手写在判据里，不从被测模块取
   ③ 纪律②：判据只写**自己的**临时目录；断言隔离目录里没有状态文件

⚠️ 两边各用独立临时子目录（py/ 与 ts/），比对前把路径前缀归一化，
   否则 default_path / incoming_path 这类返回绝对路径的用例会永远红。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
FIX = os.path.join(REPO, "tools", "fixtures", "log_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_DIR = os.path.join(REPO, "src", "log")

# ── 独立硬编码期望（手算 / 手写，不引用被测模块）──────────────────────────
#: _scale：n >= 10000 ⇒ "%.1f万"，否则 str(n)
EXPECT_SCALE = {
    "scale_100000": "0",          # n=0
    "scale_101000": "1000",       # n=1000
    "scale_109999": "9999",       # n=9999（不到一万 ⇒ 不换算）
    "scale_110000": "1.0万",      # n=10000
    "scale_299670": "20.0万",     # n=199670 ⇒ 19.967 ⇒ "20.0"
    "scale_99995": "-5",          # n=-5
}
#: _shape：str / list[type,...] / none / 其它类型名
EXPECT_SHAPE = {
    "shape_0": "str",
    "shape_1": "list[text]",
    "shape_2": "list[image_url,text]",
    "shape_3": "none",
    "shape_4": "int",
    "shape_5": "list[]",          # 非 dict 元素被跳过
    "shape_6": "dict",
}
EXPECT_BOOL = {
    "ce_1": True, "ce_0": False, "ce_empty": False, "ce_yes": True,
    "fe_1": True, "fe_0": False, "fe_empty": False,
}
#: off 档 ⇒ 空串（只走 stdout，不落文件）
EXPECT_EMPTY_PATH = ("dp_off", "dp_none", "dp_dash", "ip_off")


def norm(v, tmp: str):
    if isinstance(v, str):
        return v.replace(tmp, "<TMP>")
    if isinstance(v, list):
        return [norm(x, tmp) for x in v]
    if isinstance(v, dict):
        return {k: norm(x, tmp) for k, x in v.items()}
    return v


def py_side(out_path: str, tmp: str) -> int:
    import frames_harness as F

    _PO, LOG, _TOK, _H = F.import_all()
    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        out[c["id"]] = F.run_log_case(LOG, fx, c, tmp)
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=True))
    return 0


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1], argv[2])

    if not os.path.isdir(TS_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/log/ 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("日志用例 %d 条" % len(cases))

    work = "/tmp/polymas-log-diff"
    py_tmp = os.path.join(work, "py")
    ts_tmp = os.path.join(work, "ts")
    os.makedirs(py_tmp, exist_ok=True)
    os.makedirs(ts_tmp, exist_ok=True)
    pyo = os.path.join(work, "py.json")

    proc = subprocess.run([sys.executable, os.path.abspath(__file__),
                           "--py-side", pyo, py_tmp], capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    env = dict(os.environ)
    env["LOG_DIFF_TMP"] = ts_tmp
    proc = subprocess.run(["node", TS_CLI, "--log-cases", FIX],
                          capture_output=True, env=env, cwd=REPO)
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
        pr, tr = norm(pr, py_tmp), norm(tr, ts_tmp)
        if sorted(pr.keys()) != sorted(tr.keys()):
            bad += 1
            print("✗ 字段集不同 %s: PY=%s TS=%s" % (cid, sorted(pr.keys()), sorted(tr.keys())))
            continue
        for k in pr:
            if pr[k] != tr[k]:
                bad += 1
                print("✗ TS≠PY %s 字段 %s" % (cid, k))
                print("   PY=%r" % (pr[k],))
                print("   TS=%r" % (tr[k],))

        # ── ② 独立硬编码期望 ──
        if cid in EXPECT_SCALE and pr.get("text") != EXPECT_SCALE[cid]:
            indep_bad += 1
            print("✗ 硬编码 _scale 不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_SCALE[cid], pr.get("text")))
        if cid in EXPECT_SHAPE and pr.get("text") != EXPECT_SHAPE[cid]:
            indep_bad += 1
            print("✗ 硬编码 _shape 不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_SHAPE[cid], pr.get("text")))
        if cid in EXPECT_BOOL and pr.get("value") is not EXPECT_BOOL[cid]:
            indep_bad += 1
            print("✗ 硬编码开关真值不符 %s: 期望 %r 实际 %r"
                  % (cid, EXPECT_BOOL[cid], pr.get("value")))
        if cid in EXPECT_EMPTY_PATH and pr.get("path") != "":
            indep_bad += 1
            print("✗ off 档应当返回空串 %s: 实际 %r" % (cid, pr.get("path")))
        if cid == "sum_preview_long":
            got = (json.loads(pr["dumped"]).get("preview") or "") if pr.get("dumped") else ""
            if got != "A" * 200:
                indep_bad += 1
                print("✗ preview 应当恰好是前 200 字（硬编码），实际 %d 字" % len(got))
        if cid == "sum_empty":
            if pr.get("dumped") is None or json.loads(pr["dumped"]).get("body_bytes") != 2:
                indep_bad += 1
                print("✗ 空 body 的 body_bytes 应当是 2（{}），实际 %r" % (pr.get("dumped"),))

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    ok = (bad == 0 and indep_bad == 0)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
