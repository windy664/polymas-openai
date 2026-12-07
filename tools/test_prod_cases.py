#!/usr/bin/env python3
# tools/test_prod_cases.py —— ⭐ 生产真实片段判据（题目来自生产日志，见 tools/gen_prod_cases.py）
#
# ⭐ 两条不变量（2026-12-07 用户要求「生产日志就是我们最好的题目」）：
#   [P2] 含工具痕迹的答复**绝不许静默当正文**：要么派得出调用，要么 proto_broken=1（网关拒绝下发）。
#   [P3] 正文里只是「提到」标签的答复**必须原样返回**（不许被吃成调用，也不许被判坏）。
#   ⭐ 兜底规则（协议痕迹 + 零调用 ⇒ 判坏）必须同时满足这两条，缺一条就是错。
#
# ⚠️ 期望值独立硬编码（纪律①）：条数、锚点、回归点都不从被测模块取。
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PROBE = REPO / "tools" / "ts_prod_probe.mjs"
FIXTURE = REPO / "tools" / "fixtures" / "prod_proto_cases.json"

WANT_CASES = 23
WANT_TEXT_UNTOUCHED = 2

#: 纯提及必须原样保留的锚点（独立硬编码）
KEEP_MARKERS = {
    "prod_12-07_102252_silent": "必须用真正的工具调用执行",
    "prod_12-07_104859_silent": "stray",
}

#: 生产那一轮**真的静默了**（proto_broken=0 且 200 下发）的回归点 —— fixture 必须覆盖它们
WANT_SILENT_IN_PROD = {
    "prod_12-07_095905_silent",
    "prod_12-07_112832_silent",
    "prod_12-07_113138_silent",
    "prod_12-07_142005_silent",
    "prod_12-07_144208_silent",
}

#: deepseek 半 DSML（外壳丢了，只剩裸 <arg key=… string="true">）—— 转换层兜底必须抓住
DEEPSEEK_HALF_DSML = "prod_12-07_144208_silent"

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    if not FIXTURE.exists():
        check(False, "fixture 存在：%s" % FIXTURE.name)
        print("❌ 生产片段判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    proc = subprocess.run(["node", str(PROBE)], capture_output=True, cwd=REPO, timeout=300)
    if proc.returncode != 0:
        check(False, "探针跑通", "stderr=%r" % (proc.stderr.decode("utf-8", "replace")[-400:],))
        print("❌ 生产片段判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    rows = json.loads(proc.stdout.decode("utf-8"))
    by_label = {r["label"]: r for r in rows}

    print("[P1] 生产真实片段 %d 条（期望 %d 条）" % (len(rows), WANT_CASES), flush=True)
    check(len(rows) == WANT_CASES, "fixture 条数 == %d" % WANT_CASES, "实际 %d 条" % len(rows))
    untouched = [r for r in rows if r.get("expect") == "text_untouched"]
    check(len(untouched) == WANT_TEXT_UNTOUCHED,
          "「纯提及」条数 == %d" % WANT_TEXT_UNTOUCHED, "实际 %d 条" % len(untouched))

    print("[P2] ⭐ 含工具痕迹的答复**绝不许静默当正文**（派得出调用 或 proto_broken=1）", flush=True)
    for row in rows:
        if row.get("expect") != "not_silent":
            continue
        silent = (row.get("proto_broken") == 0 and row.get("n_calls") == 0)
        check(not silent,
              "「%s」不静默（派发 %s 个 / proto_broken=%s / shape=%s）"
              % (row.get("label"), row.get("n_calls"), row.get("proto_broken"), row.get("proto_shape")),
              "生产那轮 proto_broken=%r shape=%r" % (row.get("prod_proto_broken"), row.get("prod_shape")))

    print("[P3] ⭐ 正文里只是「提到」标签 ⇒ 原样返回（不许被吃、不许被判坏）", flush=True)
    for row in untouched:
        label = row.get("label")
        marker = KEEP_MARKERS.get(label)
        check(marker is not None, "「%s」配了锚点" % label)
        if marker is None:
            continue
        text = row.get("text") or ""
        check(row.get("kind") == "text" and row.get("n_calls") == 0 and row.get("proto_broken") == 0,
              "「%s」仍是纯正文（kind=%s calls=%s broken=%s）"
              % (label, row.get("kind"), row.get("n_calls"), row.get("proto_broken")))
        check(marker in text, "「%s」锚点 %r 还在正文里" % (label, marker))
        check(row.get("answer_text_len", 0) >= row.get("frag_len", 0) - 400,
              "「%s」正文没被吃掉（%s / %s 字）"
              % (label, row.get("answer_text_len"), row.get("frag_len")))

    print("[P4] fixture 必须覆盖生产真的静默过的回归点", flush=True)
    for label in sorted(WANT_SILENT_IN_PROD):
        row = by_label.get(label)
        check(row is not None and row.get("prod_proto_broken") == 0,
              "「%s」在题目里且生产那轮确实静默" % label,
              "实际 %r" % (None if row is None else row.get("prod_proto_broken"),))

    print("[P5] deepseek 半 DSML（裸 <arg>）必须被转换层兜底抓住", flush=True)
    row = by_label.get(DEEPSEEK_HALF_DSML)
    check(row is not None and not (row.get("proto_broken") == 0 and row.get("n_calls") == 0),
          "「%s」不静默（shape=%s trace=%s）"
          % (DEEPSEEK_HALF_DSML,
             None if row is None else row.get("proto_shape"),
             None if row is None else row.get("proto_trace")))

    print()
    if fails:
        print("❌ 生产片段判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 生产片段判据全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
