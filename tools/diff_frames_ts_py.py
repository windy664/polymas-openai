#!/usr/bin/env python3
"""tools/diff_frames_ts_py.py —— 阶段 4a 的**响应帧对拍**（逐字节）。

判据三层：
   ① TS == Python：同一份用例两边各跑一遍，**逐字段逐字节**比对（hex / piece_lens / trace / error 文案）
   ② **独立硬编码期望**（纪律①：判据不能和被测对象共表）：
      完整帧文本 / 切块宽度 / 键序 / 大整数不丢精度 / 孤立代理对两边都抛且文案一致
   ③ 纪律②：生产四个状态文件 0 增长

⚠️ 全程离线：Python 侧装了网络绊线；TS 侧只跑纯函数。**不打上游、不碰 8402、不读真实凭证**。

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
FIX = os.path.join(REPO, "tools", "fixtures", "frames_cases.json")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_DIR = os.path.join(REPO, "src", "openai")

NL = chr(10)
BS = chr(92)
NOW = 1700000000

STATE_FILES = (
    os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/speed.json"),
    os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl"),
)


def state_sizes() -> dict:
    return {p: (os.path.getsize(p) if os.path.exists(p) else -1) for p in STATE_FILES}


def isolated_sizes() -> dict:
    """判据**自己该写**的四个状态文件（隔离目录）⇒ 全 -1 才算零写入。
    ⭐ 这是纪律②的**决定性**判据：判据若有任何写状态的行为，都逃不掉，
       且不受「生产网关正在跑、真实流量在写生产文件」干扰。"""
    import isolate_state

    d = isolate_state._DIR
    paths = {
        "speed": os.path.join(d, "speed.json"),
        "log": os.path.join(d, "requests.jsonl"),
        "reqlog": os.path.join(d, "requests_in.jsonl"),
        "trace": os.path.join(d, "trace", "upstream.jsonl"),
    }
    return {k: (os.path.getsize(p) if os.path.exists(p) else -1) for k, p in paths.items()}


def first_diff(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    lo = max(0, i - 60)
    return ("首个差异 @%d" + NL + "    PY: %r" + NL + "    XX: %r") % (i, a[lo:i + 60], b[lo:i + 60])


# ── 独立硬编码期望（**不是**从被测模块取的）────────────────────────────────
HEAD = ("data: {" + chr(34) + "id" + chr(34) + ": " + chr(34) + "chatcmpl-polymas" + chr(34)
        + ", " + chr(34) + "object" + chr(34) + ": " + chr(34) + "chat.completion.chunk" + chr(34)
        + ", " + chr(34) + "created" + chr(34) + ": 1700000000"
        + ", " + chr(34) + "model" + chr(34) + ": " + chr(34) + "polymas" + chr(34) + ", ")

#: 完整帧文本（键序 / 分隔符空格 / 结尾两个换行，全部写死）
EXPECT_TEXT = {
    "chunk_empty": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {" + chr(34) + "content" + chr(34)
        + ": " + chr(34) + chr(34) + "}, " + chr(34) + "finish_reason" + chr(34) + ": null}]}" + NL + NL,
    "chunk_reasoning": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {" + chr(34) + "reasoning_content" + chr(34)
        + ": " + chr(34) + "think" + chr(34) + "}, " + chr(34) + "finish_reason" + chr(34) + ": null}]}" + NL + NL,
    "done": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {}, " + chr(34) + "finish_reason" + chr(34)
        + ": " + chr(34) + "stop" + chr(34) + "}]}" + NL + NL,
    "finish_tool_calls": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {}, " + chr(34) + "finish_reason" + chr(34)
        + ": " + chr(34) + "tool_calls" + chr(34) + "}]}" + NL + NL,
    "usage_basic": HEAD + chr(34) + "choices" + chr(34) + ": [], " + chr(34) + "usage" + chr(34)
        + ": {" + chr(34) + "prompt_tokens" + chr(34) + ": 1, " + chr(34) + "completion_tokens" + chr(34)
        + ": 2, " + chr(34) + "total_tokens" + chr(34) + ": 3}}" + NL + NL,
    "tc_full": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {" + chr(34) + "tool_calls" + chr(34)
        + ": [{" + chr(34) + "index" + chr(34) + ": 0, " + chr(34) + "id" + chr(34) + ": "
        + chr(34) + "call_1" + chr(34) + ", " + chr(34) + "type" + chr(34) + ": "
        + chr(34) + "function" + chr(34) + ", " + chr(34) + "function" + chr(34) + ": {"
        + chr(34) + "name" + chr(34) + ": " + chr(34) + "read" + chr(34) + ", "
        + chr(34) + "arguments" + chr(34) + ": " + chr(34) + "{" + BS + chr(34) + "path" + BS + chr(34)
        + ":" + BS + chr(34) + "a" + BS + chr(34) + "}" + chr(34) + "}}]}, "
        + chr(34) + "finish_reason" + chr(34) + ": null}]}" + NL + NL,
    "tc_no_id": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {" + chr(34) + "tool_calls" + chr(34)
        + ": [{" + chr(34) + "index" + chr(34) + ": 0, " + chr(34) + "function" + chr(34) + ": {"
        + chr(34) + "name" + chr(34) + ": " + chr(34) + "read" + chr(34) + ", "
        + chr(34) + "arguments" + chr(34) + ": " + chr(34) + "{" + BS + chr(34) + "a" + BS + chr(34)
        + ":1}" + chr(34) + "}}]}, " + chr(34) + "finish_reason" + chr(34) + ": null}]}" + NL + NL,
    "tc_empty": HEAD + chr(34) + "choices" + chr(34) + ": [{" + chr(34) + "index" + chr(34)
        + ": 0, " + chr(34) + "delta" + chr(34) + ": {" + chr(34) + "tool_calls" + chr(34)
        + ": [{" + chr(34) + "index" + chr(34) + ": 0}]}, " + chr(34) + "finish_reason" + chr(34)
        + ": null}]}" + NL + NL,
}

#: 数值期望（切块宽度 40 / 块数 / 大整数 / 键序 / 浮点 repr）
EXPECT_NUM = {
    "st_41": {"piece_count": 2, "piece_lens": [40, 1], "input_len": 41},
    "st_80": {"piece_count": 2, "piece_lens": [40, 40], "input_len": 80},
    "st_40": {"piece_count": 1, "piece_lens": [40], "input_len": 40},
    "st_empty": {"piece_count": 1, "piece_lens": [0], "input_len": 0},
    "st_100k": {"piece_count": 2500, "input_len": 100000},
}
EXPECT_DUMP = {
    "dump_sep": "{" + chr(34) + "a" + chr(34) + ": 1, " + chr(34) + "b" + chr(34) + ": [1, 2], "
        + chr(34) + "c" + chr(34) + ": null, " + chr(34) + "d" + chr(34) + ": true}",
    "dump_key_order": "{" + chr(34) + "z" + chr(34) + ": 1, " + chr(34) + "a" + chr(34) + ": 2, "
        + chr(34) + "10" + chr(34) + ": 3, " + chr(34) + "2" + chr(34) + ": 4, "
        + chr(34) + "B" + chr(34) + ": 5}",
    "dump_int": "[0, -1, 12345678901234567890]",
    "dump_bool_null": "[true, false, null]",
    "dump_empty": "{}",
    "dump_list_empty": "[]",
}


def py_side(out_path: str) -> int:
    import frames_harness as F

    PO, _LOG, _TOK, _H = F.import_all()
    fx = json.load(io.open(FIX, encoding="utf-8"))
    out = {}
    for c in fx["cases"]:
        out[c["id"]] = F.run_frames_case(PO, c, fx["now"])
    # ⚠️ ensure_ascii=True：孤立代理对用例的 dumped 里有 \udXXX，
    #    ensure_ascii=False 时写文件会 UnicodeEncodeError（正是被测对象同款坑）
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=True))
    return 0


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isdir(TS_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/openai/ 或 src/cli.ts）—— **不许当绿**")
        return 3
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
    except Exception:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    fx = json.load(io.open(FIX, encoding="utf-8"))
    cases = fx["cases"]
    print("帧用例 %d 条（now=%s）" % (len(cases), fx["now"]))

    before = state_sizes()
    work = "/tmp/polymas-frames-diff"
    os.makedirs(work, exist_ok=True)
    pyo = os.path.join(work, "py.json")

    proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                          capture_output=True, cwd=REPO)
    if proc.returncode != 0:
        print("✗ Python 子进程失败 exit=%d" % proc.returncode)
        print(proc.stderr.decode("utf-8", "replace")[:4000])
        return 1
    py = json.loads(io.open(pyo, encoding="utf-8").read())

    proc = subprocess.run(["node", TS_CLI, "--frames-cases", FIX],
                          capture_output=True, cwd=REPO)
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
        if pr is None:
            bad += 1
            print("✗ Python 缺条目 %s" % cid)
            continue
        if tr is None:
            bad += 1
            print("✗ TS 缺条目 %s" % cid)
            continue
        pk, tk = sorted(pr.keys()), sorted(tr.keys())
        if pk != tk:
            bad += 1
            print("✗ 字段集不同 %s: PY=%s TS=%s" % (cid, pk, tk))
            continue
        for k in pk:
            if pr[k] != tr[k]:
                bad += 1
                print("✗ TS≠PY %s 字段 %s" % (cid, k))
                print("   " + first_diff(json.dumps(pr[k], ensure_ascii=False),
                                        json.dumps(tr[k], ensure_ascii=False)))

        # ── ② 独立硬编码期望 ──
        if cid in EXPECT_TEXT and "hex" in pr:
            got = bytes.fromhex(pr["hex"]).decode("utf-8")
            if got != EXPECT_TEXT[cid]:
                indep_bad += 1
                print("✗ 硬编码帧文本不符 %s" % cid)
                print(first_diff(EXPECT_TEXT[cid], got))
        if cid in EXPECT_NUM:
            for k, v in EXPECT_NUM[cid].items():
                if pr.get(k) != v:
                    indep_bad += 1
                    print("✗ 硬编码期望不符 %s.%s: 期望 %r 实际 %r" % (cid, k, v, pr.get(k)))
        if cid in EXPECT_DUMP:
            if pr.get("dumped") != EXPECT_DUMP[cid]:
                indep_bad += 1
                print("✗ 硬编码 dump 不符 %s: 期望 %r 实际 %r"
                      % (cid, EXPECT_DUMP[cid], pr.get("dumped")))

    # ── 孤立代理对：两边都必须抛，且文案逐字相同（已由上面的 error 字段比对覆盖）──
    for cid in ("chunk_lone_hi", "enc_lone_hi", "enc_lone_lo", "enc_lone_end", "enc_two_lone"):
        e = (py.get(cid) or {}).get("error") or ""
        if not e.startswith("UnicodeEncodeError"):
            indep_bad += 1
            print("✗ %s 应当抛 UnicodeEncodeError，实际 %r" % (cid, e))

    # ── 心跳：关闭 ⇒ 0 次；静默 ⇒ 至少 1 次 ──
    hb_off = (py.get("hb_disabled") or {}).get("heartbeats")
    hb_on = (py.get("hb_silence") or {}).get("heartbeats")
    if hb_off != 0:
        indep_bad += 1
        print("✗ hb_disabled 期望 0 次心跳，实际 %r" % (hb_off,))
    if not isinstance(hb_on, int) or hb_on < 1:
        indep_bad += 1
        print("✗ hb_silence 期望 >=1 次心跳，实际 %r" % (hb_on,))

    after = state_sizes()
    grew = [(p, before[p], after[p]) for p in STATE_FILES if after[p] != before[p]]

    print()
    print("对拍 %d 条 | TS≠PY %d | 独立期望不符 %d | 覆盖标签 %d 个"
          % (len(cases), bad, indep_bad, len(cover)))
    iso = isolated_sizes()
    iso_dirty = [(k, v) for k, v in iso.items() if v != -1]
    if iso_dirty:
        print("✗ 判据写了状态文件（隔离目录非空）⇒ 违反纪律②：")
        for k, v in iso_dirty:
            print("   %s  %d 字节" % (k, v))
    else:
        print("✓ 判据零状态写入（隔离目录 4 个文件全不存在）")
    if grew:
        print("ℹ 生产状态文件有变化 —— 生产网关在跑时属正常，不是判据写的：")
        for p, b, a in grew:
            print("   %s  %d → %d 字节" % (p, b, a))
    else:
        print("✓ 生产状态文件 0 增长（%d 个文件）" % len(STATE_FILES))

    ok = (bad == 0 and indep_bad == 0 and not iso_dirty)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
