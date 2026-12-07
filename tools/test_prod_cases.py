#!/usr/bin/env python3
# tools/test_prod_cases.py —— ⭐ 生产真实片段判据：**含工具痕迹的答复绝不许静默当正文**
#
# 为什么要有它（2026-12-07）：
#   合成题只覆盖「块写坏」，覆盖不到「块位置不对 / 写法不一样 ⇒ 网关压根没认出来」。
#   生产 requests.jsonl 实测：agent 模式 1801 条里 401 条零工具调用；其中 40 条 proto_broken=1，
#   另有 13 条**上游明明写了工具块、网关却 proto_broken=0 静默当正文**（6 条真的 200 下发）。
#   ⇒ 把这些真实片段（已脱敏，见 tools/fixtures/prod_proto_cases.json）钉成判据：
#      每条都必须「派得出调用」或「proto_broken=1（⇒ 网关拒绝下发）」，不许两者都不是。
#
# ⚠️ 期望值独立硬编码（纪律①）：只认「不许静默」这条不变量 + fixture 条数，不从被测模块取期望。
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PROBE = REPO / "tools" / "ts_prod_probe.mjs"
FIXTURE = REPO / "tools" / "fixtures" / "prod_proto_cases.json"

# ⭐ fixture 条数硬编码：fixture 被清空 / 少了一半 ⇒ 判据必须红
WANT_CASES = 34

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
    proc = subprocess.run(["node", str(PROBE)], capture_output=True, cwd=REPO, timeout=180)
    if proc.returncode != 0:
        check(False, "探针跑通", "stderr=%r" % (proc.stderr.decode("utf-8", "replace")[-300:],))
        print("❌ 生产片段判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    rows = json.loads(proc.stdout.decode("utf-8"))

    print("[P1] 生产真实片段 %d 条（期望 %d 条）" % (len(rows), WANT_CASES), flush=True)
    check(len(rows) == WANT_CASES, "fixture 条数 == %d" % WANT_CASES, "实际 %d 条" % len(rows))

    print("[P2] ⭐ 含工具痕迹的答复**绝不许静默当正文**（派得出调用 或 proto_broken=1）", flush=True)
    for row in rows:
        silent = (row.get("proto_broken") == 0 and row.get("n_calls") == 0)
        check(not silent,
              "「%s」不静默（派发 %s 个 / proto_broken=%s）"
              % (row.get("label"), row.get("n_calls"), row.get("proto_broken")),
              "实际 kind=%r shape=%r 生产那轮 proto_broken=%r 已下发=%r"
              % (row.get("kind"), row.get("proto_shape"), row.get("prod_proto_broken"), row.get("delivered")))

    print()
    if fails:
        print("❌ 生产片段判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 生产片段判据通过（%d 条真实片段，没有一条被静默当正文）" % len(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())