#!/usr/bin/env python3
# tools/test_bareargs.py —— ⭐ 裸参数块（外壳丢失）⇒ schema 签名反推工具名，重建调用
#
# ⭐ 2026-12-07 15:13 生产事故：deepseek-v4.1-flash 把 <tool name="run_code"> 外壳整个丢掉，
#   只剩裸 <arg key="…" string="true">…</arg> ⇒ 旧链路判协议坏 ⇒ 原样重发还是同样形状
#   ⇒ **502，deepseek 完全不可用**。用户要求：先让 deepseek 能用；且要修转换层本身，不许逐形状打补丁。
#
# ⭐ 转换层做法：参数名集合当**签名**去匹配客户端下发的 tools schema，唯一命中就重建调用。
#
# ⚠️ 期望值独立硬编码（纪律①）：全部写在本文件里，不从被测模块取。
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PROBE = REPO / "tools" / "ts_bareargs_probe.mjs"

#: 生产原文（12-07 14:42:08 deepseek-v4.1-flash）必须被**重建**，不是判坏、更不是静默
WANT_PROD = {
    "kind": "calls",
    "n_calls": 1,
    "names": ["run_code"],
    "proto_recovered": "bare_args",
    "proto_broken": 0,
    "proto_degraded": 0,
    "keep_prose": True,
    "no_bare_tag": True,
}
WANT_PROD_KEYS = {"code", "description", "timeout_ms"}

#: 边界：期望（n_calls, proto_rescue, proto_degraded, 是否剥掉裸标签）
WANT_EDGE = {
    "ambiguous": {"n_calls": 0, "rescue": "ambiguous", "degraded": 1, "stripped": True},
    "missing": {"n_calls": 0, "rescue": "missing_required", "degraded": 1, "stripped": True},
    "no_hit": {"n_calls": 0, "rescue": "no_schema_hit", "degraded": 1, "stripped": False},
    "unclosed": {"n_calls": 0, "rescue": "arg_unclosed", "degraded": 1, "stripped": False},
}

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label, ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", str(PROBE)], capture_output=True, cwd=REPO, timeout=300)
    if proc.returncode != 0:
        check(False, "探针跑通", "stderr=%r" % (proc.stderr.decode("utf-8", "replace")[-400:],))
        print("❌ 裸参数重建判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    got = json.loads(proc.stdout.decode("utf-8"))

    print("[B1] ⭐ 生产原文 12-07 14:42:08（deepseek 裸 <arg>）必须**重建出 run_code 调用**", flush=True)
    p = got.get("prod") or {}
    check(p.get("exists") is True, "生产原文在 fixture 里")
    for k, want in WANT_PROD.items():
        check(p.get(k) == want, "prod.%s == %r" % (k, want), "实际 %r" % (p.get(k),))
    keys = set(p.get("bare_keys") or [])
    check(keys == WANT_PROD_KEYS, "prod.bare_keys == %r" % sorted(WANT_PROD_KEYS), "实际 %r" % sorted(keys))
    args = (p.get("args") or [""])[0]
    check('"code"' in args, "重建出来的参数里有 code", "args=%r" % (args[:160],))
    check("const REPO" in args, "code 参数是**原文**（没被截断/转义坏）", "args=%r" % (args[:160],))

    print("[B2] 边界：认得出是调用意图但重建不出来 ⇒ 不许派发，但**也不许 502**（degraded=1）", flush=True)
    for name, want in WANT_EDGE.items():
        row = got.get(name) or {}
        check(row.get("n_calls") == want["n_calls"], "%s.n_calls == %d" % (name, want["n_calls"]), "实际 %r" % (row.get("n_calls"),))
        check(row.get("proto_rescue") == want["rescue"], "%s.proto_rescue == %r" % (name, want["rescue"]), "实际 %r" % (row.get("proto_rescue"),))
        check(row.get("proto_degraded") == want["degraded"], "%s.proto_degraded == %d" % (name, want["degraded"]), "实际 %r" % (row.get("proto_degraded"),))
        has_tag = "<arg" in (row.get("text") or "").lower()
        check(has_tag is (not want["stripped"]), "%s 裸标签%s" % (name, "保留（没剥）" if not want["stripped"] else "已剥掉"),
              "实际 has_tag=%r" % (has_tag,))

    print("[B3] 唯一签名 ⇒ 必须派发（写死边界，不许退化成 ambiguous）", flush=True)
    s = got.get("single") or {}
    check(s.get("kind") == "calls" and s.get("n_calls") == 1, "single 派发 1 个调用", "实际 %r/%r" % (s.get("kind"), s.get("n_calls")))
    check(s.get("names") == ["write"], "single.names == ['write']", "实际 %r" % (s.get("names"),))

    print("[B4] 正文里的「提到」一个字节都不许动（no_hit）", flush=True)
    n = got.get("no_hit") or {}
    check(n.get("same_text") is True, "no_hit 正文逐字不变", "实际 %r" % (n.get("same_text"),))
    check(n.get("proto_broken") == 1, "no_hit 仍然记 proto_broken（留痕，不静默）", "实际 %r" % (n.get("proto_broken"),))

    print("[B5] 孤儿闭合：首参开标签整行丢掉（2026-12-08 生产实证）", flush=True)
    #: ⭐ 原文形状：<tool name="shell"> 与 <arg name="command"> 都没了，
    #:   只剩「裸命令 + </arg>」+ 两个完整 arg + </tool>。
    #:   期望 command **只有命令**（空行之前的正文被切掉），残片全剥。
    WANT_ORPHAN_CMD = ("LC_ALL=C pacman -Qi omarchy hyprgraphics xdg-desktop-portal-hyprland "
                       "2>&1 | grep -E '^(Name|Version|Repository|Depends On|Provides|Install Date)'")
    WANT_ORPHAN_WORKDIR = "/home/user"
    WANT_ORPHAN_TIMEOUT = 60000
    WANT_ORPHAN_TRACE = ["shell.command"]
    o = got.get("orphan") or {}
    oargs = {}
    if o.get("args"):
        try:
            oargs = json.loads(o["args"][0])
        except ValueError:
            oargs = {}
    check(o.get("kind") == "calls" and o.get("names") == ["shell"],
          "[B5.1] 孤儿闭合 ⇒ 重建出 shell 调用", repr(o)[:300])
    check(oargs.get("command") == WANT_ORPHAN_CMD,
          "[B5.2] command 逐字等于期望（正文已被空行切掉）", repr(oargs.get("command"))[:300])
    check(oargs.get("workdir") == WANT_ORPHAN_WORKDIR,
          "[B5.3] workdir 逐字等于期望", repr(oargs.get("workdir")))
    check(oargs.get("timeout") == WANT_ORPHAN_TIMEOUT,
          "[B5.4] timeout 是整数 60000", repr(oargs.get("timeout")))
    check(o.get("proto_recovered") == "bare_args",
          "[B5.5] 记 proto_recovered=bare_args", repr(o.get("proto_recovered")))
    check(o.get("bare_orphan") == WANT_ORPHAN_TRACE,
          "[B5.6] 留痕 bare_orphan=shell.command", repr(o.get("bare_orphan")))
    otext = o.get("text") or ""
    check("先把" in otext and "</arg>" not in otext and "</tool>" not in otext,
          "[B5.7] 正文保留、残片已剥（不许把 </arg>/</tool> 喂回历史）", repr(otext[:200]))
    check(WANT_ORPHAN_CMD not in otext,
          "[B5.8] 正文里不许残留裸命令（它已被当作参数吃掉，不许重复）",
          repr(otext[:200]))

    print()
    if fails:
        print("❌ 裸参数重建判据失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ 裸参数重建判据全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
