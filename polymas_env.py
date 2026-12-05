#!/usr/bin/env python3
"""polymas_env.py —— **环境能力探测**：把「这台机器/这个客户端有什么」告诉上游。

⭐⭐⭐ **为什么要有这个模块**（2026-12-02 实测，用户提问驱动）：
   用户问「它连 github cli 都不知道吗」⇒ 答：**它确实不知道**，而且原因不是模型笨：

   ① 抓 opencode 的真实请求 ⇒ 它的 **system 消息有 118667 字（116 KB）**，
      里面有 harness 规则 + AGENTS.md 全文 + 一个结构化的 `<env>` 块
      （工作目录 / 平台 / 临时目录约定）。
      ⇒ 网关历来**不透传 system**（⛔ 旧注释「防课程 persona 接管，实测 0/5 全挂」已于
        2026-12-05 核查作废：那是 aixueban / dify 上游的结论，本项目从未实测）
      ⇒ ⇒ 上游**连工作目录都不知道**，只会用相对路径 `.`；
   ② 而且 **system 里根本没有 gh 的信息**（`gh api`/`gh CLI` 全无命中）
      ⇒ 「本机有个已登录的 gh」这件事**只有网关知道**
      ⇒ 不告诉上游，它就只会用 `webfetch`（不带鉴权 ⇒ 私有仓库必然 404）。

⇒ 所以这个模块解决的是**一个通用问题**：
   **怎么把「环境事实」交给上游，而既不转发 116 KB 指令、又不写死某个工具。**

⭐⭐ **泛化设计（关键：不硬编码 gh）**：

   | 层 | 做什么 | 加一个新能力要改哪 |
   |---|---|---|
   | **客户端事实** | 从 system 里抽**结构化事实**（`<env>` 块） | 不用改（按内容匹配，不认客户端） |
   | **主机能力** | 一组**探测器**（gh/git/docker/…），每个回答「有什么、能不能用、怎么用」 | **只加一个探测器**（几行） |
   | **渲染** | 统一格式、**限长**（几百字）⇒ 不炸提示词 | 不用改 |

   ⇒ 新增能力（npm/kubectl/conda/…）= 加一个探测器，**核心一行不改、提示词不改**。

⚠️ **安全**：探测器**只读**、**只输出账号名**，token 绝不打印、绝不落盘。
⚠️ **性能**：全部结果缓存（默认 300s）⇒ 不会每次请求都跑子进程。
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Any, Callable

#: 注入块的**长度上限**（几百字 ⇒ 不会像整段转发 system 那样把提示词撑爆）
MAX_ENV_CHARS = 800

#: 探测器返回：`{可用: True/False, 描述: str}`
ProbeFn = Callable[[], dict[str, Any] | None]


def _run(cmd: list[str], timeout: float = 8.0) -> tuple[int, str]:
    """跑一条只读命令 ⇒ (退出码, 输出)。**不抛异常**（探测失败就是失败）。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, ((p.stdout or "") + (p.stderr or ""))
    except Exception:
        return 127, ""


def _which(name: str) -> str | None:
    path = os.environ.get("PATH", "")
    for d in path.split(os.pathsep):
        if not d:
            continue
        cand = os.path.join(d, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


# ── 探测器（**可插拔**：加一个能力 = 加一个函数）────────────────────────

def probe_gh() -> dict[str, Any] | None:
    """GitHub CLI：装了没？**登录了没**？（私有仓库的关键）"""
    if not _which("gh"):
        return None
    rc, blob = _run(["gh", "auth", "status"])
    m = re.search(r"account\s+([A-Za-z0-9_.-]+)", blob)
    if rc == 0 and m:
        return {"ok": True,
                # ⭐⚠️ **注入文本里不带账号名**：模型用不到账号名，
                #   而这段文字会发给**第三方上游**（polymas 云端）
                #   ⇒ 少暴露一个字段就少暴露一个。
                #   （账号名只留在本机诊断端点 `/polymas/env` 里。）
                "text": "`gh`（GitHub CLI）**已登录**（可直接访问你的 GitHub 仓库）",
                "account": m.group(1),
                "hint": ("要读**私有仓库 / 需登录的页面**时用 `gh api`、"
                         "`gh repo clone` —— `webfetch` **不带任何鉴权** ⇒ 必然 404")}
    return {"ok": False, "text": "`gh`（GitHub CLI）已安装但**未登录**"}


def probe_git() -> dict[str, Any] | None:
    if not _which("git"):
        return None
    rc, blob = _run(["git", "--version"])
    line = blob.strip().splitlines()[0] if blob.strip() else "git"
    return {"ok": True, "text": f"`{line.replace('git version ', 'git ')}` 可用"}


def probe_docker() -> dict[str, Any] | None:
    if not _which("docker"):
        return None
    sock = os.environ.get("DOCKER_HOST", "") or "unix:///var/run/docker.sock"
    return {"ok": True, "text": f"`docker` 可用（{sock}）"}


def probe_toolchains() -> dict[str, Any] | None:
    """语言工具链（只报**存在**的，别刷屏）。"""
    out = []
    for name, cmd in (("python3", ["python3", "--version"]),
                      ("node", ["node", "--version"]),
                      ("cargo", ["cargo", "--version"]),
                      ("go", ["go", "version"])):
        if not _which(name):
            continue
        rc, blob = _run(cmd, timeout=5.0)
        line = blob.strip().splitlines()[0] if blob.strip() else name
        # ⭐ 只留「名字 + 主版本」⇒ 短
        m = re.search(r"(\d+\.\d+(\.\d+)?)", line)
        out.append(f"{name} {m.group(1)}" if m else name)
    if not out:
        return None
    return {"ok": True, "text": "工具链可用：" + "、".join(out)}


#: ⭐ 探测器注册表（**加能力 = 加一条**）
PROBES: list[tuple[str, ProbeFn]] = [
    ("gh", probe_gh),
    ("git", probe_git),
    ("docker", probe_docker),
    ("toolchain", probe_toolchains),
]

#: 探测结果缓存
_CACHE: dict[str, Any] = {}
_CACHE_AT: float = 0.0


def detect(ttl: float = 300.0, refresh: bool = False) -> dict[str, dict]:
    """探测本机能力 ⇒ `{名字: {ok, text, hint}}`（缓存 300s）。"""
    global _CACHE, _CACHE_AT
    now = time.time()
    if not refresh and _CACHE and now - _CACHE_AT < ttl:
        return _CACHE
    out: dict[str, dict] = {}
    for name, fn in PROBES:
        try:
            r = fn()
        except Exception:
            r = None
        if r:
            out[name] = r
    _CACHE = out
    _CACHE_AT = now
    return out


# ── 客户端事实（从 system 里抽，**按内容匹配，不认客户端**）────────────

#: `<env>…</env>` 块（非贪婪配对）——**只作兜底**，见 `_env_candidates`
ENV_BLOCK_RE = re.compile(r"<env>(.*?)</env>", re.S)
#: 块里的 `Key: value`
ENV_KEY_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _/-]*?)\s*:\s*(.+?)\s*$", re.M)

#: ⭐ **opencode 真 env 块的键**（2026-12-03 从 v2.4.4 二进制挖出的模板）：
#:    \`\`\`
#:    <env>
#:      Working directory: /abs/path
#:      Workspace root folder: /abs/path
#:      Is directory a git repo: no
#:      Platform: linux
#:      Prefer /tmp/opencode …
#:    </env>
#:    \`\`\`
#:    （远端机器变体：`Working directory` + `Machine` + 「Commands and relative paths …」）
ENV_KNOWN_KEYS = ("Working directory", "Workspace root folder",
                  "Is directory a git repo", "Platform", "Machine")
#: 真 env 块的**长度上限**（真块 ≈ 300 字 ⇒ 超了就是「文档串起来」的巨块）
ENV_MAX_BLOCK = 4000

#: ⭐ **opencode 原生的 cwd 行**（2026-12-03 实测，从 v2.4.4 二进制挖出）：
#:    \`  Working directory: /abs/path\`
#: ⚠️ **必须锚定**：值必须是**单个绝对路径**（AGENTS.md 正文里有 "Working directory: /path/to/x"
#:    这类**举例** ⇒ 不锚定就会把文档里的例子当真相 ⇒ 写错目录）
OC_CWD_RE = re.compile(
    r"^[ \t]{1,4}(?:Primary[ \t]+)?[Ww]orking[ \t]+directory:[ \t]*"
    r"(/[A-Za-z0-9._/-]+)[ \t]*$", re.M | re.I)


#: ⭐⭐ **真 env 块的「前置锚点」**（2026-12-03 从 v2.4.4 二进制挖出的渲染模板）：
#:    \`render:{initial:(o)=>["Here is some useful information about the environment
#:     you are running in:", o].join("\\n")}\`
#:    ⇒ opencode **硬编码**把这句话放在真 `<env>` 块**正上方**
#:    ⇒ 这是区分「真块」与「AGENTS.md 里抄的假块」的**决定性锚点**
ENV_LEAD = "Here is some useful information about the environment"


def _env_candidates(text: str) -> list[dict[str, str]]:
    """列出所有 `<env>` **候选体**（逐个起点，各取其后第一个 `</env>`）。

    ⭐⭐⭐ **为什么不能用非贪婪正则配对**（2026-12-03 实测，真实 144 KB system）：
      真实 opencode system prompt 里：
        · `<env>`  出现 **5** 次（**4 次在我们自己的 AGENTS.md 正文里**！）
        · `</env>` 出现 **1** 次（真的那个，在末尾）
      ⇒ `<env>(.*?)</env>` 会把**文档里第 1 个 `<env>`** 和**真的 `</env>`** 配成一对
      ⇒ 抽出一个 **92978 字**的巨块 ⇒ 里面第一个能解析成 `Key: value` 的行
        **可能来自文档举例** ⇒ cwd 直接错（aixueban 上栽过：2/2 全挂）。

    ⇒ 改成：逐个 `<env>` 起点各取一段，再**按内容筛**（见 `extract_client_facts`）。
    """
    out: list[dict[str, str]] = []
    pos = 0
    while True:
        i = text.find("<env>", pos)
        if i < 0:
            break
        start = i + len("<env>")
        j = text.find("</env>", start)
        body = text[start:j] if j >= 0 else text[start:start + ENV_MAX_BLOCK]
        prefix = text[max(0, i - 160):i]
        out.append({"body": body, "prefix": prefix})
        pos = start
    return out


def _parse_env_block(body: str) -> dict[str, str]:
    facts: dict[str, str] = {}
    for m in ENV_KEY_RE.finditer(body):
        facts[m.group(1).strip()] = m.group(2).strip()
    return facts


def _known_key_count(facts: dict[str, str]) -> int:
    return sum(1 for k in ENV_KNOWN_KEYS if k in facts)


def _fallback_cwd(text: str) -> str | None:
    """**兜底**：客户端没给 `<env>` 块、但给了 opencode 原生的 env 行 ⇒ 按行找 cwd。

    ⭐ **内容锚点**：光匹配「`  Working directory: /abs`」不够 ——
      AGENTS.md 正文里就有这种**举例**行 ⇒ 会把文档里的例子当真。
    ⇒ 加一条**结构锚点**：真 env 块里 `Working directory` 后面**紧跟着别的已知 env 键**
      （`Workspace root folder` / `Platform` / `Machine` …）
      ⇒ 文档里的孤立举例行没有邻居 ⇒ 天然被排除。
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = OC_CWD_RE.match(line)
        if not m:
            continue
        for nxt in lines[i + 1:i + 5]:
            km = re.match(r"^[ \t]{0,4}([A-Za-z][A-Za-z0-9 _/-]*?)[ \t]*:", nxt)
            if km and km.group(1).strip() in ("Workspace root folder", "Platform",
                                             "Is directory a git repo", "Machine"):
                return m.group(1).strip()
    return None


def extract_client_facts(system_text: str) -> dict[str, str]:
    """从客户端 system 消息里抽 `<env>` 块 ⇒ `{键: 值}`。

    ⭐ **按内容挑，不按位置**（这坑踩过）：AGENTS.md 正文里也会出现 `<env>` 字样
      （我们自己的文档里就有 4 处）⇒ 只按位置取第一个 ⇒ 会抽到**文档里的例子**。

    ⭐⭐ **2026-12-03 实测订正**：opencode v2.4.4 **确实**发 `<env>` 块
      （从二进制里挖出模板：`<env>` + 5 行 + `</env>`）——
      **之前代码注释里写的「system prompt 里没有 `<env>` 块」是错的**
      ⇒ 但真块在 system prompt **末尾**（AGENTS.md 全文在它**前面**）
      ⇒ 非贪婪正则会把「文档里的 `<env>`」与「真的 `</env>`」配成一对 ⇒ 9 万字巨块。
      ⇒ 现在：逐个起点取候选 ⇒ **按长度 + 已知键数**打分 ⇒ 只认真块。
    """
    if not system_text:
        return {}
    best: dict[str, str] = {}
    best_score = (-1, -1, -1)
    for idx, cand in enumerate(_env_candidates(system_text)):
        body = cand["body"]
        facts = _parse_env_block(body)
        if "Working directory" not in facts:
            continue
        # ⚠️ **巨块过滤**：文档里的 `<env>` 与真的 `</env>` 配成的一对会有几万字
        if len(body) > ENV_MAX_BLOCK:
            continue
        # ⭐⭐ **前置锚点加权**：真块正上方必有 opencode 硬编码的那句英文
        lead = 1 if ENV_LEAD in cand["prefix"] else 0
        score = (lead, _known_key_count(facts), idx)
        if score > best_score:
            best, best_score = facts, score
    if "Working directory" not in best:
        cwd = _fallback_cwd(system_text)
        if cwd:
            best["Working directory"] = cwd
    return best


def render(facts: dict[str, str], caps: dict[str, dict] | None = None,
           max_chars: int = MAX_ENV_CHARS) -> str:
    """渲染成一小段「**客观事实**」（不是指令）。"""
    caps = caps if caps is not None else detect()
    lines: list[str] = []
    wd = facts.get("Working directory") or facts.get("Primary working directory")
    if wd:
        lines.append(f"- 当前工作目录：{wd}")
    plat = facts.get("Platform")
    if plat:
        lines.append(f"- 平台：{plat}")
    for k, v in facts.items():
        if k in ("Working directory", "Platform", "Is directory a git repo"):
            continue
        if "tmp" in k.lower() or "temp" in k.lower():
            lines.append(f"- {k}: {v}")
    hints: list[str] = []
    for name, r in caps.items():
        if r.get("ok"):
            lines.append(f"- 可用：{r.get('text')}")
        if r.get("hint"):
            hints.append(str(r["hint"]))
    if hints:
        lines.append("- " + "；".join(hints))
    if not lines:
        return ""
    body = "\n".join(lines)
    out = ("\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n"
           + body + "\n")
    if len(out) > max_chars:
        out = out[:max_chars].rsplit("\n", 1)[0] + "\n"
    return out


def report() -> dict:
    """给人类看的诊断（网关的 `/polymas/env` 端点用）。

    ⚠️ 诊断里**带账号名**（本机看，安全）；**注入给上游的文本不带**。
    """
    caps = detect(refresh=True)
    return {"capabilities": {k: {kk: vv for kk, vv in v.items()
                                  if kk != "token"}
                              for k, v in caps.items()},
            "rendered": render({}, caps),
            "injected_text": render({}, caps),      # ⭐ 与实际注入一致（无账号名）
            "probes": [n for n, _ in PROBES]}


if __name__ == "__main__":
    import json
    print(json.dumps(report(), ensure_ascii=False, indent=2))
