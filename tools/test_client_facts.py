#!/usr/bin/env python3
"""test_client_facts.py —— **客户端事实抽取**（cwd 等）的离线自检。

⭐⭐⭐ **判据必须来自真实载荷**（2026-12-03）：
   opencode 的 system 消息格式**不是**猜的，是从 v2.4.4 二进制里挖出模板
   + 本地桩真抓一份（`tools/fixtures/opencode_system_real.json`）⇒
   「真 env 块长什么样、文档里的假路径长什么样」**都是实测的**。

⭐⭐⭐ **本题的核心陷阱**（真实 144 KB system prompt 里量到）：
   · `<env>` 出现 **5** 次（**4 次在用户自己的 AGENTS.md 正文里**）
   · `</env>` 出现 **1** 次（真的那个，在末尾）
   ⇒ 非贪婪 `<env>(.*?)</env>` 会把「文档里的 `<env>`」和「真的 `</env>`」配成一对
   ⇒ 抽出一个 **9 万字**的巨块 ⇒ 里面第一个能解析成 `Key: value` 的行
     **可能就是文档里的举例** ⇒ cwd 直接错（aixueban 上栽过：2/2 全挂）。

用法：python3 tools/test_client_facts.py
"""
from __future__ import annotations

import json
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

import polymas_env as ENV  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


# ── opencode 真实 env 块模板（从 v2.4.4 二进制挖出）────────────────────
REAL_ENV_BLOCK = (
    "<env>\n"
    "  Working directory: {cwd}\n"
    "  Workspace root folder: {cwd}\n"
    "  Is directory a git repo: no\n"
    "  Platform: linux\n"
    "  Prefer /tmp/opencode over generic system temporary directories such as /tmp; "
    "it is pre-created and approved for external access.\n"
    "</env>"
)
LEAD = "Here is some useful information about the environment you are running in:\n"


def main() -> int:
    print("=" * 62)
    print("客户端事实抽取（cwd）自检")
    print("=" * 62)

    # ── 1. ⭐ 真实载荷（本地桩抓的 opencode 真 system 消息）──
    print("\n[1] 真实 opencode 载荷")
    fx_path = os.path.join(REPO, "tools", "fixtures", "opencode_system_real.json")
    with open(fx_path, encoding="utf-8") as f:
        fx = json.load(f)
    sys_msg = fx["system"]
    facts = ENV.extract_client_facts(sys_msg)
    check("真实载荷 ⇒ 抽到工作目录",
          facts.get("Working directory") == "/tmp/oc-probe/work2",
          str(facts.get("Working directory")))
    check("真实载荷 ⇒ 平台也在",
          facts.get("Platform") == "linux", str(facts.get("Platform")))
    # ⭐ **决定性**：AGENTS.md 里**故意**放了假路径举例 ⇒ 不能被抽成 cwd
    check("AGENTS.md 里的假路径举例没被当真（真块在末尾）",
          "/home/user/proj" not in json.dumps(facts, ensure_ascii=False),
          str(facts))
    # ⭐ 判据有鉴别力的前提：假路径**确实**在载荷里
    check("（前提）假路径举例确实在载荷文本里",
          "Working directory: /home/user/proj" in sys_msg, "")
    # ⭐ 不该把正文当键（曾经把 lead 句抽成键）
    check("不把正文标题抽成键",
          not any(k.startswith("Here is") for k in facts), str(list(facts)))

    # ── 2. ⭐ 真实 ~/AGENTS.md 的形状（文档里有多处 <env> 字样）──
    print("\n[2] 文档里有多处 <env> 字样的形状（~/AGENTS.md 真实形状）")
    doc = ("Instructions from: /home/user/AGENTS.md\n"
           "# 我的笔记\n"
           "看到 <env> 这个标记要小心，它说的是结构化环境块。\n"
           "⇒ 提取器必须**优先 <env> 块**。\n"
           "还有 <env> 这种写法、以及 </env> 的结束标记也别误当成真的。\n")
    text = doc + "\nToday's date: Fri Dec 04 2026\n\n" + LEAD + \
        REAL_ENV_BLOCK.format(cwd="/home/user")
    f2 = ENV.extract_client_facts(text)
    check("文档里 3 处 <env> 字样 ⇒ 仍抽到真 cwd",
          f2.get("Working directory") == "/home/user", str(f2))
    # ⭐⭐ **负向对照**：旧算法（非贪婪正则配对）在这题上会**抽错**
    old = re.compile(r"<env>(.*?)</env>", re.S)
    old_facts = {}
    for m in re.finditer(r"^\s*([A-Za-z][A-Za-z0-9 _/-]*?)\s*:\s*(.+?)\s*$",
                         old.search(text).group(1), re.M):
        old_facts[m.group(1).strip()] = m.group(2).strip()
    check("负向对照：旧算法在同一输入上抽到巨块/抽错",
          len(old.search(text).group(1)) > 4000
          or old_facts.get("Working directory") != "/home/user",
          f"旧块长 {len(old.search(text).group(1))} 字 ⇒ {old_facts.get('Working directory')}")

    # ── 3. ⭐ AGENTS.md 里抄了**一整块假的** env 块 ──
    print("\n[3] 文档里抄了整块假 env 块")
    fake = REAL_ENV_BLOCK.format(cwd="/home/user/proj")
    text3 = ("Instructions from: /home/user/AGENTS.md\n" + fake + "\n\n"
             + LEAD + REAL_ENV_BLOCK.format(cwd="/home/user"))
    f3 = ENV.extract_client_facts(text3)
    check("假 env 块在前 ⇒ 还是抽真 cwd",
          f3.get("Working directory") == "/home/user", str(f3))

    # ── 4. 兜底：没有 <env> 块，只有 opencode 原生行 ──
    print("\n[4] 兜底：opencode 原生 env 行（无 <env> 块）")
    native = ("Today's date: Fri Dec 04 2026\n\n"
              "  Working directory: /srv/app\n"
              "  Workspace root folder: /srv/app\n"
              "  Platform: linux\n")
    f4 = ENV.extract_client_facts(native)
    check("原生行 ⇒ 抽到 cwd", f4.get("Working directory") == "/srv/app", str(f4))
    # ⚠️ **孤立举例**（文档里常见）⇒ 必须**不**抽
    alone = ("说明文档：\n"
             "  Working directory: /home/user/proj\n"
             "这是举例，不是真的。\n")
    f5 = ENV.extract_client_facts(alone)
    check("负向：孤立举例行不抽（无邻居 env 键）",
          "Working directory" not in f5, str(f5))
    # ⚠️ 相对路径 ⇒ 不抽
    rel = "  Working directory: ./proj\n  Platform: linux\n"
    f6 = ENV.extract_client_facts(rel)
    check("负向：相对路径不抽", "Working directory" not in f6, str(f6))
    # ⚠️ 空串
    check("负向：空串 ⇒ 空", ENV.extract_client_facts("") == {}, "")
    # ⚠️ 远端机器变体（Machine 键）
    machine = ("  Working directory: /remote/path\n"
               "  Machine: other-box\n"
               "  Commands and relative paths run on other-box, not on this server.\n")
    f7 = ENV.extract_client_facts(machine)
    check("远端机器变体（Machine 键）也能抽到",
          f7.get("Working directory") == "/remote/path", str(f7))

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
