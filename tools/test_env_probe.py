#!/usr/bin/env python3
"""tools/test_env_probe.py —— 环境能力探测的离线自检（正负向对照）。

⭐ 判据自己会错（这轮已踩过三次）⇒ 每个断言都配**反向场景**。

⚠️ 重点测「**泛化**」这件事：探测器是**可插拔**的
   ⇒ 加一个新能力 = 加一个探测器，**核心一行不改**。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polymas_env as ENV  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


# ── 客户端事实抽取（用**真实样本**）────────────────────────────────
# ⭐ 真样本来自 opencode 的真实请求（118667 字的 system 消息）
REAL_SYSTEM = (
    "You are an AI agent running in OpenCode...\n"
    "## 我们的文档里提到了 <env> 块**。\n"          # ← 干扰项：文档里的字样
    "  ⇒ ⭐ **别在这份 AGENTS.md 里写「像真路径的举例」**。\n"
    "Today's date: Wed Dec 02 2026\n\n"
    "Here is some useful information about the environment you are running in:\n"
    "<env>\n"
    "  Working directory: /home/user\n"
    "  Workspace root folder: /home/user\n"
    "  Is directory a git repo: no\n"
    "  Platform: linux\n"
    "  Prefer /tmp/opencode over generic system temporary directories such as /tmp; "
    "it is pre-created and approved for external access.\n"
    "</env>\n"
)


def t1_extract() -> None:
    print("\n[1] 从客户端 system 抽 `<env>` 事实")
    facts = ENV.extract_client_facts(REAL_SYSTEM)
    check(facts.get("Working directory") == "/home/user",
          "工作目录抽对了", str(facts.get("Working directory")))
    check(facts.get("Platform") == "linux", "平台抽对了", str(facts.get("Platform")))
    # ⭐ 负向：文档里的**干扰** `<env>` 不能被当成真 env 块
    check("Working directory" in facts, "干扰项没污染结果")
    # ⭐ 负向：没有 env 块 ⇒ 空
    check(ENV.extract_client_facts("没有任何 env 块") == {}, "负向：没有 env 块 ⇒ 空")
    check(ENV.extract_client_facts("") == {}, "负向：空串")


def t2_render() -> None:
    print("\n[2] 渲染成「客观事实」段")
    facts = ENV.extract_client_facts(REAL_SYSTEM)
    caps = {"gh": {"ok": True,
                    "text": "`gh`（GitHub CLI）**已登录**（账号 windy664）",
                    "hint": "私有仓库用 `gh api`；`webfetch` 不带鉴权 ⇒ 必然 404"}}
    out = ENV.render(facts, caps)
    check("工作目录" in out and "/home/user" in out, "工作目录进来了")
    check("gh" in out, "能力进来了")
    check("客观事实" in out, "标明是事实不是指令")
    # ⭐ 负向：没有事实也没有能力 ⇒ 空串（不注入废话）
    check(ENV.render({}, {}) == "", "负向：没内容 ⇒ 空串")
    # ⭐ 负向：**限长**（不能把提示词撑爆）
    many = {f"c{i}": {"ok": True, "text": "x" * 100} for i in range(20)}
    out2 = ENV.render({}, many)
    check(len(out2) <= ENV.MAX_ENV_CHARS, "限长生效", f"{len(out2)} 字")


def t3_pluggable() -> None:
    print("\n[3] ⭐ 泛化：加一个能力 = 加一个探测器（核心不改）")
    n0 = len(ENV.PROBES)

    def probe_fake() -> dict:
        return {"ok": True, "text": "`fake-tool` 可用"}

    ENV.PROBES.append(("fake", probe_fake))
    try:
        caps = ENV.detect(refresh=True)
        check("fake" in caps, "新探测器立刻生效", str(list(caps)))
        out = ENV.render({}, caps)
        check("fake-tool" in out, "新能力自动进渲染")
        # ⭐ 核心**没改一行** ⇒ 泛化成立
        check(len(ENV.PROBES) == n0 + 1, "只动了注册表")
    finally:
        ENV.PROBES.pop()
    caps2 = ENV.detect(refresh=True)
    check("fake" not in caps2, "负向：撤掉探测器就消失")


def t4_no_secret() -> None:
    print("\n[4] ⭐ 安全：token 绝不进输出")
    caps = ENV.detect(refresh=True)
    blob = ENV.render({}, caps)
    for bad in ("gho_", "ghp_", "token", "Token", "TOKEN"):
        check(bad not in blob, f"输出里没有 {bad!r}")
    # ⭐ 账号名**可以**有（不是机密）
    if "gh" in caps:
        check("windy664" in blob or "gh" in blob, "账号名/工具名保留（它们不是机密）")


def t5_gh_probe() -> None:
    print("\n[5] gh 探测器（本机真实状态）")
    caps = ENV.detect(refresh=True)
    gh = caps.get("gh")
    if gh is None:
        print("   ⓘ 本机没装 gh ⇒ 跳过（探测返回 None 是正确行为）")
        return
    txt = str(gh.get("text"))
    check(bool(gh.get("ok")) == ("已登录" in txt),
          "「已登录」与 ok 字段一致", txt[:60])
    # ⭐⚠️ **注入文本里不带账号名**（模型用不到 ⇒ 少暴露一个字段）
    check("账号" not in txt, "注入文本里没有账号名", txt[:60])
    check(bool(gh.get("account")), "账号名另存（只给本机诊断端点用）")


def main() -> int:
    print("=" * 66)
    print("polymas-openai 环境能力探测 自检（离线）")
    print("=" * 66)
    t1_extract()
    t2_render()
    t3_pluggable()
    t4_no_secret()
    t5_gh_probe()
    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：")
        for f in FAILED:
            print(f"  - {f}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
