"""tool_manifests.py —— 各种**规模的工具清单**（探针的输入变量）。

⭐ 为什么要有这一层：
   agent 路径的提示词长度 = **客户端给的 tools 渲染结果**。
   aixueban 那边有同向实测：**清单越长照做率越低**
   （1818 字 10/10 vs 4178 字 2/10）
   ⇒ 只用 2 个小工具量出来的照做率**不能迁移**到 opencode 的 12 工具场景
   ⇒ 「清单规模」必须是一个**可测的变量**，而不是碰运气。

三种清单：
   small_tools()    —— 2 个极简工具（最早的探针用的那套，做历史对照）
   opencode_tools() —— **opencode 真发来的 12 个工具**（抓包固化，见 opencode_tools.py）
   synthetic_tools(n) —— n 个「形状像真的」工具（泛化用：任意 n）

⚠️ 这里**不含任何凭证**，只有工具名/描述/schema。
"""
from __future__ import annotations

import json

try:
    from .opencode_tools import TOOLS as _OPENCODE_TOOLS
except ImportError:  # 直接当脚本跑时
    from opencode_tools import TOOLS as _OPENCODE_TOOLS


def small_tools() -> list[dict]:
    """2 个极简工具（历史对照用）。"""
    return [
        {"type": "function", "function": {
            "name": "read_file", "description": "读文件内容",
            "parameters": {"type": "object",
                           "properties": {"path": {"type": "string"}},
                           "required": ["path"]}}},
        {"type": "function", "function": {
            "name": "shell", "description": "执行一条命令",
            "parameters": {"type": "object",
                           "properties": {"command": {"type": "string"}},
                           "required": ["command"]}}},
    ]


def opencode_tools() -> list[dict]:
    """opencode **真发来的** 12 个工具（抓包固化）。"""
    return json.loads(json.dumps(_OPENCODE_TOOLS))


#: 合成工具用的「长描述」模板（模拟真实客户端描述有多长）
_SYN_DESC = (
    "This tool performs the requested operation against the project workspace. "
    "It supports the full range of options documented below and returns a "
    "structured result. Use it whenever the task requires reading, inspecting "
    "or modifying project state, and prefer it over manual shell commands "
    "whenever a dedicated tool exists for the same purpose. "
)

#: 合成工具用的属性模板（每个属性都带 description ⇒ 模拟 opencode 的真实 schema）
_SYN_PROPS = [
    ("path", "string", "Absolute path to the file or directory to operate on."),
    ("content", "string", "Content payload to write or pass through."),
    ("pattern", "string", "Glob or regular expression used to match entries."),
    ("limit", "integer", "Maximum number of entries to return."),
    ("recursive", "boolean", "Whether to descend into subdirectories."),
    ("timeout", "number", "Maximum time to wait, in milliseconds."),
]


def synthetic_tools(n: int) -> list[dict]:
    """n 个「形状像真客户端」的合成工具（泛化用：清单规模可任意调）。

    ⭐ 形状刻意对齐 opencode 的真实载荷：**长描述 + 每个属性都带 description**
    ⇒ 不压缩的话清单长度随 n 线性膨胀 ⇒ 能复现 aixueban 观察到的「越长越崩」。
    """
    out = []
    for i in range(max(0, int(n))):
        props = {}
        required = []
        for j, (pname, ptype, pdesc) in enumerate(_SYN_PROPS):
            if j >= (i % 4) + 2:
                break
            props[pname] = {"type": ptype, "description": pdesc}
            if j < 2:
                required.append(pname)
        out.append({
            "type": "function",
            "function": {
                "name": f"tool_{i:02d}",
                "description": _SYN_DESC + f" (variant {i})",
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                    "additionalProperties": False,
                },
            },
        })
    return out


def load_service_env(path: str | None = None) -> int:
    """把**服务端的 env 文件**加载进 `os.environ`。

    ⭐⭐ **为什么需要它**（2026-12-02 踩到）：
       `manifest_stats` 用**本地进程**里的 `polymas_agent.tool_instructions` 量清单长度，
       而服务端跑在 systemd 下、**带着自己的环境变量**
       （`POLYMAS_DESC_COMPRESS` / `POLYMAS_TOOL_ORDER` / …）
       ⇒ 不加载的话，探针报的是「老行为」的长度（实测 2628 vs 真实 5917）
       ⇒ **报告会骗人**（我差点据此以为改动没生效）。
       ⇒ 探针/装置开工前先调这个 ⇒ 本地渲染 == 服务端渲染。
    """
    import os
    p = path or os.path.expanduser("~/.config/polymas-openai/env")
    if not os.path.exists(p):
        return 0
    n = 0
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())
        n += 1
    return n


def manifest_stats(tools) -> dict:
    """清单统计：工具数 / 原始 JSON 长度 / **压缩后**渲染长度。

    ⚠️ 「渲染后」用的是**网关真模板**（`polymas_agent.tool_instructions`）
    ⇒ 量出来的就是真正会进提示词的长度。
    ⚠️ **必须先 `load_service_env()`** ⇒ 否则量到的是「没有服务环境变量」的本地渲染。
    """
    import os
    import sys
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if repo not in sys.path:
        sys.path.insert(0, repo)
    import polymas_agent as AG  # noqa: E402

    listing = AG.tool_instructions(tools)
    return {
        "n": len(tools),
        "raw": len(json.dumps(tools, ensure_ascii=False)),
        "listing": len(listing),
        "listing_only": len(listing.split("⚠️")[0]),
    }
