#!/usr/bin/env python3
"""polymas_env.py —— **环境能力探测**：把「这台机器/这个客户端有什么」告诉上游。

⭐⭐⭐ **为什么要有这个模块**（2026-12-02 实测，用户提问驱动）：
   用户问「它连 github cli 都不知道吗」⇒ 答：**它确实不知道**，而且原因不是模型笨：

   ① 抓 opencode 的真实请求 ⇒ 它的 **system 消息有 118667 字（116 KB）**，
      里面有 harness 规则 + AGENTS.md 全文 + 一个结构化的 `<env>` 块
      （工作目录 / 平台 / 临时目录约定）。
      ⇒ 网关历来**不透传 system**（防课程 persona 接管，实测 0/5 全挂）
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

#: `<env>…</env>` 块
ENV_BLOCK_RE = re.compile(r"<env>(.*?)</env>", re.S)
#: 块里的 `Key: value`
ENV_KEY_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _/-]*?)\s*:\s*(.+?)\s*$", re.M)


def extract_client_facts(system_text: str) -> dict[str, str]:
    """从客户端 system 消息里抽 `<env>` 块 ⇒ `{键: 值}`。

    ⭐ **挑「含 Working directory 的那个块」**：AGENTS.md 正文里也会出现
    `<env>` 字样（我们自己写的文档里就有）⇒ 取第一个会抽到文档里的**例子**
    ⇒ ⇒ 必须按**内容**挑，不能按位置（这坑踩过）。
    """
    if not system_text:
        return {}
    best: dict[str, str] = {}
    for body in ENV_BLOCK_RE.findall(system_text):
        facts: dict[str, str] = {}
        for m in ENV_KEY_RE.finditer(body):
            facts[m.group(1).strip()] = m.group(2).strip()
        if "Working directory" in facts:
            best = facts          # 命中就覆盖（取**最后一个**真 env 块）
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
