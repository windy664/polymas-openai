#!/usr/bin/env python3
"""tools/test_live_guard.py —— 「真打上游要显式放行」这���闸门的离线自检。

⭐⭐ **为什么要有这个**（2026-12-02 用户明确要求）：
   「不要做真实任务啊！我们生产在跑，生产就是真实人物。」
   ⇒ 每个打上游的请求都会在账号里留一条**删不掉**的会话（课代表侧无删除 API）。

⭐ **判据**：
   · 默认**必须拦住**（退出码 3）；
   · 显式 `POLYMAS_LIVE=1` 才放行；
   · 闸门**不许**自己发请求（它只判断，不联网）⇒ 本自检**离线**。
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


def main() -> int:
    print("=" * 66)
    print("polymas-openai 真打上游闸门 自检（离线）")
    print("=" * 66)
    import live_guard

    os.environ.pop("POLYMAS_LIVE", None)
    check(not live_guard.live_allowed(), "默认**不放行**")
    try:
        live_guard.require_live("http://127.0.0.1:8402/v1/chat/completions", "自检")
        check(False, "默认会拦住（应抛 SystemExit）", "没拦住！")
    except SystemExit as e:
        check(e.code == 3, "拦住时退出码 = 3（与『跑挂了』区分）", str(e.code))

    os.environ["POLYMAS_LIVE"] = "1"
    check(live_guard.live_allowed(), "POLYMAS_LIVE=1 ⇒ 放行")
    try:
        live_guard.require_live("http://127.0.0.1:8402/v1/chat/completions", "自检")
        check(True, "放行后不拦")
    except SystemExit:
        check(False, "放行后不拦", "被拦了！")
    os.environ.pop("POLYMAS_LIVE", None)

    # ⭐⭐ 装了闸的工具清单（防止以后新增工具忘了装）
    #
    # ⚠️ 2026-12-06：Python 网关删除后，原来的「扫 bench_/probe_/ab_/artifact_ 前缀
    #    且要求 ≥10 个装了闸」**一条都不剩**（那些工具全删了）⇒ 改成：
    #      ① **硬编码登记**现在会打真上游的工具 + 每个的处置（装闸 / 只读白名单+理由）；
    #      ② **行为兜底扫描**：tools/ 下任何出现上游域名的文件，必须在登记表里；
    #      ③ **负向对照**（纪律⑧）：扫描器自己必须能红。
    import glob

    #: 期望**硬编码**（纪律①：不引用被测对象的常量表）
    UPSTREAM_TOOLS = {
        # 文件名: (必须装闸?, 理由)
        "ci_smoke.py": (True, "唯一会**建会话**的工具（课代表侧删不掉）"),
        "ts_discover_probe.mjs": (False, "只读课程/学伴/模型目录接口，不建会话"),
        "ts_secrets_probe.mjs": (False, "只打 get-current-user-detail 验活 + sidecar 换发，不建会话"),
        "fetch_kg_bundle.py": (False, "图谱课前端 bundle 抓取（静态资源），不建会话"),
        "kg_raw_capture.py": (False, "图谱课原始抓包留证，不建会话"),
    }
    #: 行为兜底：出现这些域名 = 会打真上游
    UPSTREAM_MARKERS = (
        "upstream.example.com", "polymas.com", "hike-teaching-center",
        "ai-smart-course", "get-current-user-detail",
    )

    def guarded(name: str, text: str) -> bool:
        return ("live_guard" in text) or ("POLYMAS_LIVE" in text)

    def judge(name: str, text: str, registered: dict):
        """⇒ (是否命中上游, 是否过关, 说明)"""
        hits = any(m in text for m in UPSTREAM_MARKERS)
        if name in registered:
            need, why = registered[name]
            if need and not guarded(name, text):
                return True, False, "登记为必须装闸，但没装：" + why
            return True, True, ("装了闸：" if need else "白名单：") + why
        if hits:
            return True, False, "会打上游但**没登记**（新增工具忘了登记？）"
        return False, True, ""

    #: ⚠️ 本判据自己**不参与扫描**：它的负向对照里故意写了上游域名
    #:    （那是「必须判红」的假样本，不是真会打上游的工具）
    SELF = "test_live_guard.py"

    files = []
    for pat in ("tools/*.py", "tools/*.mjs", "tools/kg_bundle_scan/*.py"):
        for f in sorted(glob.glob(os.path.join(REPO, pat))):
            if os.path.basename(f) == SELF:
                continue
            with open(f, encoding="utf-8") as fp:
                files.append((os.path.basename(f), fp.read()))

    rows = [judge(n, t, UPSTREAM_TOOLS) for n, t in files]
    bad = [(n, why) for (n, t), (h, ok, why) in zip(files, rows) if h and not ok]
    check(not bad, "会打上游的工具：装闸的装闸、只读的登记理由",
          "扫描 %d 个文件，未过：%s" % (len(files), bad))

    missing = [n for n in UPSTREAM_TOOLS
               if not os.path.exists(os.path.join(REPO, "tools", n))
               and not os.path.exists(os.path.join(REPO, "tools", "kg_bundle_scan", n))]
    check(not missing, "登记表里的工具都还在（清单与仓库不同步就红）", str(missing))

    names = {n: t for n, t in files}
    check("ci_smoke.py" in names and guarded("ci_smoke.py", names["ci_smoke.py"]),
          "ci_smoke.py（唯一会建会话）必须真的装了闸")

    # ⭐⭐ 负向对照（纪律⑧）：一个没登记、没装闸的上游工具**必须**被判红
    fake = ("fake_probe.py",
            "import urllib.request\n"
            "urllib.request.urlopen('https://hike-teaching-center.polymas.com/x')\n")
    _, ok, why = judge(fake[0], fake[1], UPSTREAM_TOOLS)
    check(ok is False, "负向对照：没登记又没装闸的上游工具必须判红", why)

    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
