#!/usr/bin/env python3
"""polymas_agent.py —— **agent 协议适配**（提示词逼 JSON → 标准 tool_calls）。

⭐ 为什么要做这个：
   上游 polymas **不支持原生 tool_calls**（实测 6 种传法全部拿不到
   `TOOL_REQUEST` ⇒ 见 `docs/设计.md` §8.12.1）。
   ⇒ 但它**支持用提示词协议替代**（实测照做率 7/8，见 `tools/probe_agent_protocol.py`）。

⭐ 这套机制**照搬 aixueban-openai**（Rust 实现，见其 `src/server.rs`
   的 `build_question` / `tool_instructions` / `parse_agent_reply` /
   `tool_calls_of` / `tool_call_summary`）——因为那套已经在真实客户端
   （opencode）上跑通了，**协议本身与平台无关**，只依赖：
     ① OpenAI 的请求/响应形状；
     ② 上游肯按提示词吐 JSON。

⭐ 本模块全是**纯函数**（不触网）⇒ 可以离线单测。

────────── polymas 与 aixueban 的三处关键差异 ──────────

1. **答案总带尾巴**：polymas 的答复**总会**追加
   `<br/><span style="color: #C9CDD4;">（AI生成）</span>`
   ⇒ 整段 `json.loads` 会报「Extra data」（实测）
   ⇒ 必须**抽取首个平衡 JSON 段**（`extract_json` 的候选串机制天然覆盖）。

2. **上游内部自带工具**（`useTools:1` = web 检索 + 知识库召回）
   ⇒ 逼它吐 JSON 时**可能**和平台内部工具打架
   ⇒ 所以解析必须**严**：只认「像协议 JSON」的形状（白名单 + 显式 arguments）。

3. **system 消息默认不转发**（照搬 aixueban 的实测结论）：
   转发客户端 system 会点燃课程 persona ⇒ 实测 **0/5 全挂**。
   而 agent 路径**根本不需要它**——工具清单是我们自己从 `req.tools`
   合成的（上游 8/8 精确照抄工具名），比转发原文更准。
   ⇒ 需要做对照实验时开 `POLYMAS_FORWARD_SYSTEM=1`。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any

# ── 常量 ────────────────────────────────────────────────────────────────

#: 工具清单最多列几个（防止提示词爆炸）
MAX_TOOLS = 24
#: 对话记录最多保留多少字
#:
#: ⭐⭐⭐ **默认从 6000 提到 200000**（2026-12-02 **实测**驱动）：
#:   压测装置 `tools/bench_context_limit.py`（判据 = 历史里埋「针」，
#:   最后一轮问它 ⇒ 量的是「**还能不能答对**」而不是「有没有报错」）：
#:
#:       历史字数      成功   找到针   单轮耗时
#:          96 000      ✅      12/12    4~32s
#:         150 000      ✅       1/1    14.9s
#:         250 000      ✅       1/1     9.3s
#:         400 000      ✅       1/1    14.3s
#:         800 000      ✅       1/1    31.2s
#:       1 600 000      ✅      **0/1**  68.4s   ← 200 OK 但**读不到开头**
#:
#:   ⇒ **上游真实上限在 80 万 ~ 160 万字之间**；
#:     160 万字那次**不报错、只静默丢掉前半段** ⇒ 这就是「判据必须量答对没有」的原因。
#:   ⇒ 800k 时单轮已要 31s、1.6M 要 68s ⇒ 延迟是真正的约束。
#:   ⇒ **生产取 200000 字**：远在上限内（4× 余量）、单轮 9~15s 可接受。
#:   ⇒ 旧的 6000 字（且**只留尾部**）是**多余的破坏** —— 上游本来能读早期历史。
#:
#:   环境变量 `POLYMAS_MAX_CONTEXT_CHARS` 可覆盖（压测/临时实例用）。
MAX_CONTEXT_CHARS = int(os.environ.get("POLYMAS_MAX_CONTEXT_CHARS") or 200000)
#: ⭐ **头尾保留比例**（0=只留尾，1=只留头；默认 0.4）
#:
#:   只留尾 ⇒ 早期任务/决策全丢（上游明明读得到）
#:   只留头 ⇒ 最近的工具结果全丢 ⇒ 上游接不上下一步
#:   ⇒ 两头都留，头 40% / 尾 60%（尾更重：agent 循环的「上一步结果」最关键）
#:   ⇒ 环境变量 `POLYMAS_CONTEXT_HEAD_RATIO` 可调。
CONTEXT_HEAD_RATIO = float(os.environ.get("POLYMAS_CONTEXT_HEAD_RATIO") or 0.4)
#: 单个工具描述截断
#:
#: ⭐⭐ **默认从 160 降到 80**（2026-12-01 实测驱动）：
#:   opencode 真发来 12 个工具、每个带**完整 JSON schema**
#:   ⇒ 旧版渲染出来的清单实测 **7369 字**（trace7 第 1 轮）。
#:   aixueban 那边有同向实测：**清单越长照做率越低**
#:   （1818 字 10/10 vs 4178 字 2/10）
#:   ⇒ 7369 字落在危险区 ⇒ 必须压缩。
#:   用环境变量可调（`POLYMAS_MAX_DESC_CHARS` / `POLYMAS_MAX_PARAMS_CHARS`）。
MAX_DESC_CHARS = int(os.environ.get("POLYMAS_MAX_DESC_CHARS") or 80)
#: ⭐ **哪些工具的描述不截断**（逗号分隔的工具名；默认空 ⇒ 生产行为不变）
#:
#: ⭐⭐⭐ **起因（2026-12-01 晚实测）**：
#:   opencode 的 `subagent` 描述里有一段**唯一**的语义来源：
#:       "Available subagents:
#:        - explore: Fast agent specialized for exploring codebases …
#:        - general: General-purpose agent for researching complex questions …"
#:   ⇒ 它在**第 80 字之后** ⇒ 被 80 字截断**整段删掉**
#:   ⇒ 上游只看到 "Spawns an agent in a child session to work on the
#:      specified task." ⇒ **不知道有哪些子代理、各自干什么**
#:   ⇒ 实测后果：把「检查**远程** GitHub 仓库有没有密钥泄漏」也派给子代理
#:      ⇒ opencode 的 `explore` 子代理按其自身提示词**只搜本地代码库**
#:      ⇒ 结论建立在**错误证据**上（拿本地一个 HTML 文件说「没有泄漏」）。
#:
#: ⚠️ 这与 aixueban §2.31~§2.33 的教训**同族第二例**：
#:    那次是「不能用 import/文件系统」那句被截掉（上游 100% 塞 `fs`），
#:    这次是「有哪些子代理」被截掉（上游乱派子代理）。
#:    ⇒ **截断必须按语义挑，不能一刀切**。
#:
#: 用环境变量开关 ⇒ 可以做**同窗 A/B**（两臂同代码，只差这一个变量）。
KEEP_DESC_FULL_ENV = "POLYMAS_KEEP_DESC_FULL"

#: ⭐⭐⭐ **约束感知压缩**（2026-12-02 新增；默认关 ⇒ 生产行为不变）
#:
#: `POLYMAS_KEEP_DESC_FULL` 是**按工具名开白名单** ⇒ 那正是「咒语」：
#:   换客户端、换版本、换个工具就要再加一条。
#: ⇒ 新办法：交给 `polymas_desc.py` 的**通用规则**（按文本结构分层，不认工具名）。
#:
#: 实测（12 个真实工具，判据 = 人工标注的 24 条「承载语义」）：
#:     现生产（一刀切 80 字）  关键约束  1/16 ( 6%)
#:     约束感知压缩 预算 4600  关键约束 16/16 (100%)
#:
#: ⭐⭐ **和「协议前置」是配套的**：
#:   压缩会让清单变长（2628 → 约 4600 字）⇒ 而 aixueban 实测：
#:   **清单长 + 协议段在末尾 ⇒ 协议失效**（oc-all 6296 字：tail 3/8 vs head 8/8）
#:   ⇒ 长清单必须配「协议前置」（`POLYMAS_TOOL_ORDER=head`）。
DESC_COMPRESS_ENV = "POLYMAS_DESC_COMPRESS"
#: 压缩的**全局描述预算**（所有工具加起来；默认 4600 ⇒ 关键约束 100% 保住）
DESC_BUDGET_ENV = "POLYMAS_DESC_BUDGET"
DEFAULT_DESC_BUDGET = 4600
#: ⭐ **协议段的位置**：`head` = 输出格式放清单**前面**（aixueban 已证的对冲）
#:   默认 `tail` = 现状（协议在末尾）⇒ 生产行为不变
TOOL_ORDER_ENV = "POLYMAS_TOOL_ORDER"

#: 单个工具参数截断（压缩后仍留余量）
MAX_PARAMS_CHARS = int(os.environ.get("POLYMAS_MAX_PARAMS_CHARS") or 200)
#: 工具结果截断
MAX_TOOL_RESULT_CHARS = 2000
#: 解套深度上限（上游可能把调用包在 final 的 content 里）
UNWRAP_DEPTH = 3

PROTOCOL_REQUIREMENT = (
    "要求：直接输出 JSON 本身，不要解释、不要加代码块、不要反问、"
    "不要教学引导、不要 emoji。"
)

#: 「什么时候必须调工具」这段提示是否开启（环境变量可切 ⇒ 用来做同窗 A/B）
#:
#: ⚠️ 默认**开**（`POLYMAS_AGENT_TOOL_HINT=0` 可关掉做对照）。
#: 依据见 `tool_instructions()` 里的注释：上游模型会明说「需要进一步查看」
#: 却选 `action:final` ⇒ 必须把「需要看 ⇒ 先调工具」写死。
TOOL_NEED_HINT_ENV = "POLYMAS_AGENT_TOOL_HINT"

#: ⭐ **任意追加一段提示词**（环境变量）⇒ 用来做「提示词假设」的**同窗 A/B**。
#:
#: 默认空 ⇒ 生产行为完全不变。
#: 价值：装置**通用**了 —— 以后任何「改提示词能不能提升 X」的问题，
#: 都能用同一套 A/B 装置（`tools/ab_agent_tool_hint.py`）量，
#: 不用每次重写一个探针。
#:
#: 例：`POLYMAS_AGENT_EXTRA_PROMPT='你要亲自发出调用，不要描述该怎么做。'`
EXTRA_PROMPT_ENV = "POLYMAS_AGENT_EXTRA_PROMPT"

#: ⭐⭐⭐ **透传给客户端的思考链，最多留多少字**（默认 3000；0 = 不限）
#:
#: ⭐⭐⭐ **为什么要有这个闸门**（2026-12-02 实测，用户真实会话
#:    `ses_dcdc9cce1ffe54D83D6wC14FX7` 逐轮 dump 出来的）：
#:   上游是 **thinking 模型** ⇒ 它会在**思考里把自己的输出 JSON 复述一遍**：
#:       "…I'm fairly confident in this tool call. Output the JSON now, nothing else."
#:       {"action": "tool_call", "tool": "shell", "arguments": {"command": "…一整段带引号反斜杠的脚本…"}}
#:   ⇒ 网关**原样透传** reasoning_content ⇒ 客户端（opencode）把它显示成「思考链」
#:   ⇒ 用户看到的是一大坨 **JSON 转义草稿** ⇒ 「噪音很多」「钻牛角尖」
#:      「好像出现了自主意识」（其实是模型在跟自己确认，不是有意识）。
#:
#:   实测量化（那一个会话）：
#:     · 思考总量 **321208 字**（15 轮）
#:     · 其中 **114339 字（36%）** 是 JSON 复述段
#:     · 单轮最高 **128511 字**（因为那一轮的工具参数有 5335 字 ⇒ 模型把整个
#:       带转义的脚本在脑子里又抄了一遍）
#:
#: ⭐ 截断只影响**展示**，**不影响工具调用**（工具调用是从 answer 通道解析的）
#:   ⇒ 零功能风险。
#: ⚠️ 只对 **agent 路径**生效（普通问答的思考链是真有用的推理，不洗）。
#: ⭐⭐⭐ **默认从 3000 提到 40000**（2026-12-02 实测驱动）：
#:   用户实测现象：「opencode 里 thinking 到一半就没了，然后还要等好久才出结果」。
#:   ⇒ 用按请求日志对账，真相是：
#:       上游（glm-5.3）**一轮思考 25 000~125 000 字、耗时 3~8 分钟**；
#:       旧上限 3000 ⇒ 思考只放出 **2%~12%** ⇒ 客户端看到「思考到一半没了」，
#:       剩下的几分钟里**一个字都没有**（上游还在想）⇒ 看着像卡死。
#:   ⇒ 上限提到 40000（覆盖多数轮次）；**上游思考本来就在逐块流式到达**
#:     （实测：11~21 字一块）⇒ 放出去就是**持续滚动**，不再有静默期。
#:   ⇒ 环境变量 `POLYMAS_MAX_REASONING_CHARS` 可调（改大 = 多花客户端带宽/会话体积）。
MAX_REASONING_CHARS = int(os.environ.get("POLYMAS_MAX_REASONING_CHARS") or 40000)

#: 思考链里「要输出的 JSON」的复述起点
#: ⚠️ 最短也要 16 字节（`{"action":"final"`）⇒ 流式闸门的**余量**取 32 字节
#:    ⇒ 跨块也不会漏出去。
REASONING_JSON_RE = re.compile(
    r'\{\s*["\']action["\']\s*:\s*["\'](?:tool_call|final)["\']')

#: ⭐⭐ **平台装饰**：上游平台课代表给每条答复加的「（AI生成）」尾巴
#:
#: 实测形态（两个真实样本）：
#:   ① 正文末尾：`…随时问我就行～<br/><span style="color: #C9CDD4;">（AI生成）</span>`
#:   ② 思考开头：`<br/><span style="color: #C9CDD4;">（AI生成）</span> https://github.com/…`
#:      （用户在 opencode 里看到的「+1 thought」开头就是它）
#:
#: ⚠️ 为什么**不**整体 strip_html：上游正文里也有 `<br/>`（真换行）
#:    ⇒ 整体去标签会把排版一起弄坏 ⇒ 只精确匹配这一段装饰。
#: ⚠️ 之前**完全没过滤**（`strip_html` 只用于判据，不用于输出）⇒
#:    每条答复尾巴上都挂着这句平台标记。
_DECOR_SPAN_RE = re.compile(r'(?:<br\s*/?>\s*)?<span[^>]*>\s*（AI生成）\s*</span>')
_DECOR_BARE_RE = re.compile(r'(?:<br\s*/?>\s*)?（AI生成）')


def strip_provider_decoration(s: str) -> str:
    """去掉平台自己加的「（AI生成）」装饰（**只去这一段**，不碰其它 HTML）。"""
    if not s:
        return s
    out = _DECOR_SPAN_RE.sub("", s)
    out = _DECOR_BARE_RE.sub("", out)
    # 去掉装饰留下的尾巴（<br/> 和空白）
    out = re.sub(r'(?:\s*<br\s*/?>\s*)+$', "", out)
    return out.rstrip()


# ── 环境事实（从客户端 system 里抽，**只抽事实、不转发指令**）──────────
#
# ⭐⭐⭐ **为什么要抽而不是整段转发**（2026-12-02 实测）：
#   抓 opencode 的真实请求 ⇒ 它的 **system 消息有 118667 字（116 KB）**，
#   里面有 harness 规则 + AGENTS.md 全文 + 环境块：
#       <env>
#         Working directory: /home/user
#         Workspace root folder: /home/user
#         Is directory a git repo: no
#         Platform: linux
#         Prefer /tmp/opencode over generic system temporary directories…
#       </env>
#   ⇒ ① **整段转发** = 提示词 +116 KB ⇒ 极慢，且实测会点燃**课程 persona 接管**
#      （aixueban：转发 ⇒ 0/5 全挂）⇒ 所以网关历来**不透传 system**；
#   ⇒ ② 但**不透传 = 上游既不知道工作目录，也不知道本机有什么工具**
#      ⇒ 上游只会用相对路径 `.`，也不会想到本机**已登录**的 `gh`；
#   ⇒ ③ 而 `<env>` 块是**结构化的事实**（路径/平台），不是指令
#      ⇒ ⇒ **抽事实、不转发指令**才是正解。
#
# ⚠️ **实测里 system 里并没有 gh 的信息**（`gh api`/`gh CLI` 全无命中）
#   ⇒ 「本机有哪些已认证的 CLI」必须**由网关自己探测**（见 polymas_openai 的
#   `_detect_authenticated_clis`），不能指望客户端的 system 里有。
ENV_BLOCK_RE = re.compile(r"<env>(.*?)</env>", re.S)
ENV_KEY_RE = re.compile(r"^\s*([A-Za-z][A-Za-z ]*?)\s*:\s*(.+?)\s*$", re.M)


def extract_env_facts(system_text: str) -> dict[str, str]:
    """从客户端 system 消息里抽出 `<env>` 块 ⇒ `{键: 值}`。

    ⭐ **挑「含 Working directory 的那个块」**：AGENTS.md 正文里也会出现
    `<env>` 字样（我们自己的文档就写了）⇒ 直接取第一个会抽到文档里的例子
    ⇒ ⇒ 必须按内容挑，不能按位置。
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


def format_env_facts(facts: dict[str, str], extra: str = "") -> str:
    """把环境事实渲染成一小段「**只读事实**」（不是指令）。"""
    if not facts and not extra:
        return ""
    lines: list[str] = []
    wd = facts.get("Working directory") or facts.get("Primary working directory")
    if wd:
        lines.append(f"- 当前工作目录：{wd}")
    plat = facts.get("Platform")
    if plat:
        lines.append(f"- 平台：{plat}")
    if facts.get("Is directory a git repo"):
        lines.append("- 当前目录**不是** git 仓库")
    for k, v in facts.items():
        if k in ("Working directory", "Platform", "Is directory a git repo"):
            continue
        if k.lower().startswith("prefer") and "tmp" in k.lower():
            lines.append(f"- {k}: {v}")
    if extra:
        lines.append(extra)
    if not lines:
        return ""
    return ("\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n"
            + "\n".join(lines) + "\n")


#: 不截断描述的工具名集合（见 KEEP_DESC_FULL_ENV 的注释）
_KEEP_DESC_FULL = {x.strip().lower() for x in
                    (os.environ.get(KEEP_DESC_FULL_ENV) or "").split(",")
                    if x.strip()}


def extra_prompt() -> str:
    """环境变量里追加的任意提示词（默认空）。"""
    return os.environ.get(EXTRA_PROMPT_ENV, "").strip()


def _tool_need_hint_on() -> bool:
    v = os.environ.get(TOOL_NEED_HINT_ENV, "1").strip().lower()
    return v not in ("0", "off", "false", "no")


# ── 宽松 JSON 抽取 ──────────────────────────────────────────────────────

def _strip_outer_fence(s: str) -> str:
    """剥掉 ```json … ``` 这类外层围栏。"""
    t = s.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z0-9_+-]*\s*", "", t)
        if t.rstrip().endswith("```"):
            t = t.rstrip()[:-3]
    return t.strip()


def _match_span(s: str, start: int) -> int | None:
    """从 `s[start]`（必须是 `{` 或 `[`）找**配对的结束位置**（返回右括号后一位）。

    ⚠️ 必须正确处理字符串里的括号（`"a}b"`）与转义（`\"`）。
    """
    opener = s[start]
    closer = "}" if opener == "{" else "]"
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def _repair_raw_newlines(s: str) -> str:
    """把**字符串字面量里**的裸换行/裸制表符转义掉。

    ⭐ 上游爱把**多行代码**塞进 `arguments`（opencode 的 Code Mode
    `execute` 工具就是这样）⇒ JSON 里有裸换行 ⇒ 严格解析失败
    ⇒ 而 JS 里的 `rows[0]` 恰好是**合法 JSON** ⇒ 解出来是 `[0]`
    ⇒ **整个真工具调用被丢掉**（这是 aixueban 2026-11-30 抓到的真 bug）。
    """
    out: list[str] = []
    in_str = False
    esc = False
    for c in s:
        if in_str:
            if esc:
                out.append(c)
                esc = False
            elif c == "\\":
                out.append(c)
                esc = True
            elif c == '"':
                out.append(c)
                in_str = False
            elif c == "\n":
                out.append("\\n")
            elif c == "\r":
                out.append("\\r")
            elif c == "\t":
                out.append("\\t")
            else:
                out.append(c)
            continue
        if c == '"':
            in_str = True
        out.append(c)
    return "".join(out)


def _repair_bad_escapes(s: str) -> str:
    """把 JSON 里**非法**的转义序列降级成字面字符。

    ⭐⭐⭐ **这是 2026-12-01 晚抓到的第二个真 bug**（实测原文见下）：
      上游吐的是
        {"action":"tool_call","tool":"grep","arguments":{"pattern":
         "password|passwd|pwd|\"[^\"]{4,}\"|\'[^\']{4,}\'", ...}}
      ⇒ 里面有三处反斜杠+单引号 ⇒ **JSON 不允许这个转义**
        （合法的是：双引号、反斜杠、斜杠、b、f、n、r、t、u+4位十六进制）
      ⇒ `json.loads` 报 **`Invalid escape`** ⇒ **整条工具调用被丢掉**
        ⇒ 客户端收到的是一段裸 JSON 字符串，而不是 tool_calls。

    ⚠️ 和 `_repair_raw_newlines` 是**同族但不同**的病：
      那是「字符串里有裸换行」，这是「字符串里有非法转义」。
      ⇒ 两个都得修，且都**只在字符串字面量内部**动（否则会破坏 JSON 结构）。

    修法：非法转义**去掉反斜杠、保留字符**（反斜杠+单引号 → 单引号）。
    ⭐ 保留字符是对的：模型本意就是要一个单引号（正则里常见）。
    """
    out: list[str] = []
    in_str = False
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if not in_str:
            if c == '"':
                in_str = True
            out.append(c)
            i += 1
            continue
        # ── 字符串内部 ──
        if c == "\\":
            if i + 1 >= n:
                # 结尾的孤立反斜杠 ⇒ 丢掉
                break
            nxt = s[i + 1]
            if nxt in '"\\/bfnrt':
                out.append(c)
                out.append(nxt)
                i += 2
                continue
            if nxt == "u" and i + 5 < n and all(
                    ch in "0123456789abcdefABCDEF" for ch in s[i + 2:i + 6]):
                out.append(s[i:i + 6])
                i += 6
                continue
            # ⭐ 非法转义 ⇒ 去掉反斜杠，保留字符本身
            out.append(nxt)
            i += 2
            continue
        if c == '"':
            in_str = False
        out.append(c)
        i += 1
    return "".join(out)


def _candidates(text: str) -> list[str]:
    """生成候选 JSON 串（**长优先**）。

    ⭐⭐⭐ **扫全部起点，不只第一个**（2026-12-03 修「格式错乱」真 bug）：
      上游有时不按协议吐纯 JSON，而是吐「**散文 + JSON**」。
      散文里常有 LaTeX 风格的**假括号**（实测 `{ms}` / `{MB/s}`）
      ⇒ 旧版只找**第一个** `{` ⇒ 抓到的是散文里的 `{ms}`
      ⇒ 那个真 JSON 根本没进候选 ⇒ 解析全败
      ⇒ `parse_agent_reply` 回退成 `("text", 整段原文)`
      ⇒ **裸 JSON 连同散文当正文回吐给客户端**（用户看到的「格式错乱」）
      ⇒ 而且 `tool_calls=0` ⇒ **工具调用根本没派发**（脚本因此没落盘）。

      修法：每个 `{` / `[` 起点都试一次 `_match_span`，候选去重后长优先。
      ⇒ 真 JSON 一定在候选里 ⇒ 散文里的假括号不再有杀伤力。

    ⚠️ 成本：正文 10 KB 量级、`{` 也就几十个 ⇒ `_match_span` 走一遍是
      O(n·k) ⇒ 完全可忽略（实测三条真样本离线秒级）。
    """
    s = text.strip()
    out: list[str] = [_strip_outer_fence(s)]
    for opener in "{[":
        start = 0
        while True:
            i = s.find(opener, start)
            if i < 0:
                break
            start = i + 1
            end = _match_span(s, i)
            if end:
                out.append(s[i:end])
    # 去重 + 长优先
    seen: set[str] = set()
    uniq: list[str] = []
    for c in out:
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    uniq.sort(key=len, reverse=True)
    return uniq


def _json_has_protocol_hint(v: Any) -> bool:
    """这个 JSON 值**像不像**协议对象（`{"action":…}` / `{"tool_calls":…}`）。

    ⭐⭐ **候选竞争时用它排序**（2026-12-03 修「短候选抢占」真 bug）：
      修法 1 改成「扫全部起点」后，候选里会混进**大量短 JSON**
      （正文里的 `rows[0]` ⇒ `[0]`、`[]`、`{}` …）
      ⇒ 旧版「谁先严格解析成功就返回」⇒ **短候选抢先**
      ⇒ 工具调用整个被丢掉（实测：`[0]` 抢占，arguments 全丢）。
      ⇒ 判据：**先看有没有协议字段**，再看长度。
    """
    if isinstance(v, dict):
        for k in v:
            if str(k).strip().lower() in ("action", "tool", "tool_calls",
                                          "tool_call", "arguments", "args",
                                          "function", "name"):
                return True
    return False


def extract_json(text: str) -> dict | list | None:
    """从一段文本里抽出 JSON（值）。

    顺序：① 严格解析（长优先）→ ② 修**裸换行**后再试
    → ③ 修**非法转义**后再试 → ④ 找第一个 `"key": "value"` 对（兜底）。

    ⭐⭐ ②③ 是**同族两病**，缺一不可：
      · 裸换行（aixueban 2026-11-30 抓到）
      · 非法转义（反斜杠+单引号；2026-12-01 晚抓到：
        `json.loads` 报 `Invalid escape` ⇒ 工具调用整个丢失）
    ⚠️ 顺序有讲究：**先修裸换行、再修非法转义**
      （裸换行修完可能暴露出非法转义，反之亦然 ⇒ 两个都跑最稳）

    ⭐⭐⭐ **候选竞争规则**（2026-12-03 修，重要）：
      每轮里**不是**「谁先成功就返回」，而是**先收全部成功者，
      再按「有协议字段 > 长度」择优**。
      ⛔ 旧版「先成功先返回」在「扫全部起点」之后是**错的**：
      正文里随便一个 `rows[0]` ⇒ `[0]`（合法 JSON、3 字节）
      会抢先于真正的 3864 字节工具调用被返回 ⇒ **工具调用整个丢失**。
      ⇒ 实测真样本：`extract_json` 返回 `[0]` 而非 tool_call。
    """
    def _pick(vals: list[Any]) -> Any:
        if not vals:
            return None
        hints = [v for v in vals if _json_has_protocol_hint(v)]
        pool = hints if hints else vals
        # 同池内长优先（长的通常是完整对象）
        best = pool[0]
        for v in pool[1:]:
            if len(json.dumps(v, ensure_ascii=False)) > len(json.dumps(best, ensure_ascii=False)):
                best = v
        return best

    cands = _candidates(text)
    # ① 严格
    ok: list[Any] = []
    for c in cands:
        try:
            ok.append(json.loads(c))
        except Exception:
            pass
    r = _pick(ok)
    if r is not None:
        return r
    # ② 修裸换行
    ok = []
    for c in cands:
        try:
            v = json.loads(_repair_raw_newlines(c))
            if isinstance(v, (dict, list)):
                ok.append(v)
        except Exception:
            pass
    r = _pick(ok)
    if r is not None:
        return r
    # ③ 修裸换行 + 非法转义
    ok = []
    for c in cands:
        try:
            v = json.loads(_repair_bad_escapes(_repair_raw_newlines(c)))
            if isinstance(v, (dict, list)):
                ok.append(v)
        except Exception:
            pass
    r = _pick(ok)
    if r is not None:
        return r
    # ④ 只修非法转义
    ok = []
    for c in cands:
        try:
            v = json.loads(_repair_bad_escapes(c))
            if isinstance(v, (dict, list)):
                ok.append(v)
        except Exception:
            pass
    r = _pick(ok)
    if r is not None:
        return r
    return None


# ── 工具清单与提示词 ────────────────────────────────────────────────────

def _tool_fn(t: Any) -> dict:
    """OpenAI 形状的 tool：`{type, function:{name,description,parameters}}`。
    也容忍**扁平**形状 `{name,description,parameters}`。"""
    if not isinstance(t, dict):
        return {}
    f = t.get("function")
    return f if isinstance(f, dict) else t


def declared_tool_names(tools: Any) -> list[str]:
    """客户端在请求里**声明过**的工具名（白名单）。

    ⭐ 这是「铁证」：上游吐的工具名跟清单里的**精确一致**（aixueban 实测 8/8）
    ⇒ 拿它当白名单，可以把「上游随口说的名字」和「真调用」区分开。
    """
    out: list[str] = []
    if not isinstance(tools, list):
        return out
    for t in tools[:64]:
        f = _tool_fn(t)
        n = f.get("name")
        if isinstance(n, str) and n and n not in out:
            out.append(n)
    return out


def _prop_type(prop: Any) -> str:
    """从一个 JSON Schema 属性里抽出**类型名**（够上游填参数用）。"""
    if not isinstance(prop, dict):
        return "any"
    t = prop.get("type")
    if isinstance(t, str) and t:
        if t == "array":
            items = prop.get("items")
            it = _prop_type(items) if isinstance(items, dict) else ""
            return f"array<{it}>" if it and it != "any" else "array"
        return t
    if "enum" in prop:
        return "enum"
    if "properties" in prop:
        return "object"
    if "items" in prop:
        return "array"
    return "any"


def compact_params(params: Any) -> str:
    """把 JSON Schema 压成**一行摘要**：只留「参数名 + 类型 + 必填项」。

    ⭐⭐ **为什么要压**（2026-12-01 实测）：
      opencode 真发来的工具带**完整 JSON schema**（每个属性都有 `description`）
      ⇒ 原样 `json.dumps` 后单个工具就 600~1000 字
      ⇒ 12 个工具的清单实测 **7369 字**
      ⇒ aixueban 那边有同向实测：**清单越长照做率越低**
        （1818 字 10/10 vs 4178 字 2/10）⇒ 7369 字在危险区。

    ⭐ 压掉的**只有 schema 内的 description**（参数名、类型、required 全留）
      ⇒ 上游仍知道该填什么、哪些必填 ⇒ 不牺牲可用性。

    输出形状（故意保留 JSON 键名，模型对 JSON 更敏感）：
        {"path":"string","content":"string","required":["path","content"]}
    """
    if not isinstance(params, dict):
        return ""
    props = params.get("properties")
    if not isinstance(props, dict) or not props:
        return ""
    items: dict[str, str] = {}
    for k, v in props.items():
        if not isinstance(k, str):
            continue
        items[k] = _prop_type(v)
    if not items:
        return ""
    req = params.get("required")
    req_s = ""
    if isinstance(req, list):
        req_s = [r for r in req if isinstance(r, str) and r in items]
    out: dict[str, Any] = dict(items)
    if req_s:
        out["required"] = req_s
    try:
        return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return ""


def _desc_compress_on() -> bool:
    return (os.environ.get(DESC_COMPRESS_ENV) or "").strip() in ("1", "true", "yes", "on")


def _desc_budget() -> int:
    try:
        v = int(os.environ.get(DESC_BUDGET_ENV) or DEFAULT_DESC_BUDGET)
    except ValueError:
        v = DEFAULT_DESC_BUDGET
    return max(200, v)


def _tool_order_head() -> bool:
    return (os.environ.get(TOOL_ORDER_ENV) or "").strip().lower() == "head"


def _render_descs(tools: Any) -> list[tuple[str, str, Any]]:
    """渲染每个工具 ⇒ `[(name, 描述文本, parameters)]`。

    ⭐ 两条路径（默认仍是老路径 ⇒ 生产行为不变）：
      ① **一刀切截断**（`MAX_DESC_CHARS`）——老行为；
      ② **约束感知压缩**（`POLYMAS_DESC_COMPRESS=1`）——`polymas_desc` 的通用规则。
    """
    items: list[tuple[str, str, Any]] = []
    for t in (tools if isinstance(tools, list) else [])[:MAX_TOOLS]:
        f = _tool_fn(t)
        name = f.get("name")
        if not isinstance(name, str) or not name:
            continue
        desc = f.get("description") if isinstance(f.get("description"), str) else ""
        items.append((name, desc, f.get("parameters")))
    if _desc_compress_on():
        try:
            import polymas_desc as _pd
            outs = _pd.compress_all([d for _, d, _ in items], _desc_budget())
        except Exception:
            outs = [d[:MAX_DESC_CHARS] for _, d, _ in items]
        items = [(n, o, p) for (n, _, p), o in zip(items, outs)]
    else:
        items = [(n, d[:MAX_DESC_CHARS], p) for n, d, p in items]
    # ⭐ **按需不截断**（见 KEEP_DESC_FULL_ENV 的注释）：
    #    有些工具的描述里唯一的语义在**后半段**（subagent 的子代理清单）
    #    ⇒ 一刀切截 80 字会把它们**整段删掉** ⇒ 上游瞎猜。
    return [(n, (d if n.lower() in _KEEP_DESC_FULL else d), p) for n, d, p in items]


def tool_instructions(tools: Any) -> str:
    """把 OpenAI 的 tools 定义压成「工具清单 + 输出格式协议」。

    ⚠️ **末尾那两条样例是必需的**（aixueban 实测）：只写规则不给样例时，
    模型会把规格当正文讲解（0/3 照做）；带上一条具体样例后 3/3 立刻按格式吐 JSON。

    ⭐⭐ **协议段的位置**（`POLYMAS_TOOL_ORDER=head`）：
       aixueban 实测的**机制**（不是长度阈值）：
       「协议段在清单末尾 ⇒ 清单一长就失效」（oc-all 6296 字：tail 3/8 vs head 8/8）
       ⇒ `head` 模式把输出格式协议放到清单**前面**。
    """
    names = declared_tool_names(tools)
    if not names:
        return ""
    lines: list[str] = []
    for name, desc_out, params in _render_descs(tools):
        # ⭐ 压 schema（丢 schema 内 description，只留 参数名:类型 + required）
        params_s = compact_params(params)
        if not params_s:
            # 没有 schema 形状可用时，退回「原样序列化 + 截断」
            try:
                params_s = json.dumps(params, ensure_ascii=False) if params else ""
            except Exception:
                params_s = ""
        lines.append(f"- {name}: {desc_out} 参数="
                     f"{params_s[:MAX_PARAMS_CHARS]}\n")
    listing = "".join(lines)
    # ⚠️⚠️ **必须明确「你没有工具」**（2026-12-01 实测踩到）：
    #   polymas 上游**内部自带 agent/工具循环**（`useTools:1` = web 检索 + 知识库召回）
    #   ⇒ 它会**抢在协议之前自己去执行**我们清单里的工具
    #   ⇒ 平台那边当然没有 `read_file` ⇒ 它执行不到 ⇒
    #     于是它**放弃并收尾**：`{"action":"final","content":"我已多次调用 read_file 工具…但工具始终未返回任何内容"}`
    #   ⇒ 实测同一提示词：一会儿给 tool_call、一会儿给这种「假装执行过」的 final。
    #   ⇒ 显式说清「你没有工具、工具由调用方执行」⇒ 降低它自己去执行的动机。
    # ⚠️ 措辞随协议位置变（head 时清单在**下面**）⇒ 两种模式都不指错方向。
    head_mode = _tool_order_head()
    above = "下面清单里的" if head_mode else "上面的"
    fmt = "上面" if head_mode else "下面"
    no_tools = (
        f"⚠️ 你**没有**任何工具，不要自己执行{above}工具，"
        "也不要因为「工具没有返回」而放弃或改为直接作答。\n"
        f"   工具由**调用方**执行：你只管输出{fmt}格式的 JSON，"
        "调用方会执行它并把结果回给你。\n"
    )
    skeleton = (
        "## 输出格式\n"
        '{"action": "tool_call", "tool": "%s", "arguments": {...}}\n'
        '{"action": "final", "content": "最终回答"}\n' % names[0]
        + PROTOCOL_REQUIREMENT
    )
    hint = ""
    if _tool_need_hint_on():
        # ⭐⭐⭐ **「什么时候该调工具」必须写死**（2026-12-01 实测抓到的真缺口）：
        #   上游模型**自己知道**该去看文件，但它选了 `action:final`。
        #   原话（trace 抓到的上游原文）：
        #     {"action":"final","content":"根据现有信息，无法直接判断
        #      /home/user/Projects/Youer 这个项目的具体内容或类型。
        #      需要进一步查看该目录下的文件结构或相关说明文档，才能确定其项目性质。"}
        #   ⇒ 它**明说了「需要进一步查看」**，却没调工具 ⇒ 说明
        #      「action=final」在它的直觉里 = 「我以某种方式得到了答案」，
        #      而「我需要去看」这个中间态**没有对应的动作**。
        #   ⇒ 修法：显式规定「需要看 ⇒ 先调工具」，并点名禁止
        #      「无法判断 / 信息不足 / 需要进一步查看」这类 final 文案。
        hint = (
            "⛔ **什么时候必须调工具**：\n"
            "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py）；\n"
            "   · 或者答案必须**查看/打开/读取**某个东西才能知道。\n"
            "   ⇒ 这两种情况**一律先输出 action=tool_call 去读它**，"
            "**不许**直接输出 action=final。\n"
            "   ⇒ 尤其**不许**用「无法判断 / 信息不足 / 需要进一步查看 / 请提供文件内容」"
            "这类文案收尾 —— 那说明你**该去调工具**，而不是该放弃。\n"
        )
    extra = extra_prompt()
    if extra:
        # ⚠️ 放在「## 输出格式」**之前** ⇒ 格式规格仍然在最后
        #   （aixueban 实测：契约在末尾 ⇒ 照做率掉）
        hint = (hint + "\n" + extra + "\n") if hint else (extra + "\n")
    if head_mode:
        # ⭐⭐ **协议前置**（aixueban §⑤ 已证的**机制**，不是长度阈值）：
        #   「协议段在清单末尾 ⇒ 清单一长就失效」
        #   （oc-all 6296 字：tail 3/8 vs **head 8/8**；18:5x 8/10→10/10、19:0x 3/8→8/8）
        #   ⇒ 输出格式 + 「你没有工具」放清单**前面**，清单在最后。
        return f"{skeleton}\n{no_tools}\n{hint}\n可用工具：\n{listing}"
    return f"可用工具：\n{listing}\n{no_tools}\n{hint}\n{skeleton}"


# ── 对话记录拼装 ────────────────────────────────────────────────────────

def _text_of(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, list):
        # 多模态形状：[{type:"text",text:"..."}]
        parts = []
        for it in c:
            if isinstance(it, dict) and isinstance(it.get("text"), str):
                parts.append(it["text"])
        return "\n".join(parts).strip()
    return ""


def tool_call_summary(msg: dict) -> str | None:
    """assistant 消息上的工具调用摘要（给上游看：上一步调了什么、什么参数）。

    ⭐ 客户端回灌时 assistant 消息带着 `tool_calls` 但 content 是空的
    ⇒ 少了这一步，上游只看得见工具**结果**，不知道是自己调的 ⇒ 多步任务接不上。
    """
    arr = msg.get("tool_calls")
    if not isinstance(arr, list):
        return None
    parts: list[str] = []
    for tc in arr[:4]:
        if not isinstance(tc, dict):
            continue
        f = tc.get("function")
        if not isinstance(f, dict):
            continue
        name = f.get("name") or "?"
        args = f.get("arguments") or ""
        parts.append(f"调用工具 {name}，参数 {str(args)[:200]}")
    return "；".join(parts) if parts else None


def clip_history(parts: list[str], limit: int,
                 head_ratio: float | None = None
                 ) -> tuple[list[str], list[str], int]:
    """把对话记录按**消息边界**裁成「头 + 尾」⇒ 返回 (头, 尾, 省略字数)。

    ⭐⭐ **为什么不切碎单条消息**：上游看到半句话（「…和他说我们要先做」）
       会自己补 ⇒ **幻觉**。整条留或整条丢（原子保留）比切碎安全。
    ⭐⭐ **为什么头尾都留**：见 `CONTEXT_HEAD_RATIO` 的注释。
    ⭐ **省略字数会回报给调用方** ⇒ 调用方可以插一行「中间省略 N 字」标记
       （让上游知道这里被剪过，别以为对话是连续的）。
    """
    if not parts:
        return [], [], 0
    ratio = CONTEXT_HEAD_RATIO if head_ratio is None else head_ratio
    ratio = max(0.0, min(1.0, float(ratio)))
    total = sum(len(p) for p in parts) + max(0, len(parts) - 1)
    if limit <= 0 or total <= limit:
        return list(parts), [], 0
    head_budget = int(limit * ratio)
    tail_budget = limit - head_budget
    head: list[str] = []
    used = 0
    i = 0
    while i < len(parts):
        c = len(parts[i]) + (1 if head else 0)
        if used + c > head_budget:
            break
        head.append(parts[i])
        used += c
        i += 1
    tail: list[str] = []
    used_t = 0
    j = len(parts) - 1
    while j >= i:
        c = len(parts[j]) + (1 if tail else 0)
        if used_t + c > tail_budget:
            break
        tail.insert(0, parts[j])
        used_t += c
        j -= 1
    omitted = max(0, total - (used + used_t))
    return head, tail, omitted


def build_agent_question(messages: list[dict], tools: Any, quest: str,
                         forward_system: bool = False,
                         env_extra: str = "") -> str:
    """把「对话记录 + 当前任务 + 工具清单 + 输出格式」拼成给上游的 query。

    ⚠️ **顺序是实测出来的**：**任务在前，约束/规格在后** ⇒ 上游才照做
    （aixueban：`tools/ab_coding.py`，契约在任务后 2/2、契约在末尾 0/2）。

    ⚠️ `quest` 必须是**最后一条 user 消息**（本轮任务）；
    它**不**进「对话记录」⇒ 不会重复出现。
    """
    # 找到最后一条 user 消息 ⇒ 它就是「本轮任务」，**不**进历史
    last_user = -1
    for i, m in enumerate(messages):
        if str(m.get("role") or "") == "user" and _text_of(m):
            last_user = i
    # ⚠️ 历史 = **除了那条 user 消息以外的全部**（含 assistant 的 tool_calls
    #    与 tool 结果）⇒ 不能用 `messages[:last_user]`（那会把后面的
    #    assistant/tool 消息也丢掉 —— 而 agent 循环里它们恰恰是上下文）
    history = [m for i, m in enumerate(messages) if i != last_user]

    parts: list[str] = []
    for m in history:
        t = _text_of(m)
        if not t:
            # assistant 的工具调用没有 content，但**要带上**——
            # 上游得知道自己上一步调了什么才能接着做下一步。
            s = tool_call_summary(m)
            if s:
                parts.append(f"[助手] {s}")
            continue
        role = str(m.get("role") or "")
        if role in ("system", "developer") and not forward_system:
            # ⚠️ **故意不透传 system**（见模块 docstring 的差异 3）
            continue
        label = {
            "system": "系统设定", "developer": "系统设定",
            "assistant": "助手", "tool": "工具结果", "function": "工具结果",
        }.get(role, "用户")
        parts.append(f"[{label}] {t}")

    tool_tail = bool(messages) and str(messages[-1].get("role") or "") in ("tool", "function")

    out: list[str] = []
    if parts:
        head, tail, omitted = clip_history(parts, MAX_CONTEXT_CHARS)
        kept = list(head)
        if omitted:
            kept.append(f"[…中间省略 {omitted} 字…]")
        kept.extend(tail)
        ctx = "\n".join(kept)
        out.append("<对话记录>\n" + ctx + "\n</对话记录>\n")

    out.append("当前任务：" + quest)
    # ⭐⭐⭐ **环境信息**（可选；默认不注入 ⇒ 生产行为不变）
    #   ⚠️ 只放**客观事实**（工作目录/平台/本机已认证的 CLI），**不放指令**
    #   ⇒ 不会像「整段转发 system」那样点燃课程 persona 接管。
    if env_extra:
        out.append(env_extra)
    if tool_tail:
        out.append("\n\n上一步的工具返回：\n"
                   + _text_of(messages[-1])[:MAX_TOOL_RESULT_CHARS])
        out.append("\n\n判断这个结果够不够完成任务：够了就输出最终回答（action=final）；"
                   "没够就继续调用工具做下一步（换工具、换参数都行，"
                   "但不要重复调用刚才那个工具的同一组参数）。")
    # ⚠️⚠️ **首轮绝对不能**加「直接给出最终回答（action=final）」！
    #   （2026-12-01 实测踩到：我第一版照搬时把它放进了首轮
    #    ⇒ 等于**直接叫模型别调工具** ⇒ 上游 100% 回 `action: final`
    #    ⇒ 探针 7/8 tool_call、网关却 0/1 tool_call，差的就是这一句。）
    #   ⇒ aixueban 那句「直接给出最终回答（action=final）」只在
    #    **工具结果回灌**那一轮（tool_tail 分支）出现。

    ins = tool_instructions(tools)
    if ins:
        out.append("\n\n" + ins)
    return "".join(out)


# ── 思考链清洗（透传给客户端前）────────────────────────────────────
class ReasoningGate:
    """**流式**思考链闸门：放行「意图分析」，拦掉「JSON 复述草稿」。

    ⭐ 为什么是**流式**闸门而不是一次性清洗：
       agent 路径的 **answer 是缓冲的**（JSON 要收齐才能解析）⇒
       ⇒ 思考链是**唯一**的实时反馈 ⇒ 全缓冲会让客户端在等待期完全没东西看
       ⇒ 所以：**边收边放行**，但一看到 JSON 复述就**当场切断**。

    ⭐ **32 字节余量**（`REASONING_JSON_RE` 的最短匹配是 16 字节）：
       跨块时，先按住尾部 32 字节再发 ⇒ 标记不会先被发出去。
    """

    def __init__(self, cap: int | None = None) -> None:
        self.cap = MAX_REASONING_CHARS if cap is None else cap
        self.hold = 32
        self.buf = ""       # 已收到、还没放行的尾部
        self.sent = 0       # 已放行字数
        self.cut = False    # 已经切断（不再放行）

    def feed(self, text: str) -> str:
        """⇒ 该转发出去的部分（空串 = 不转发）。"""
        if self.cut or not text:
            return ""
        self.buf += text
        m = REASONING_JSON_RE.search(self.buf)
        if m:
            # ⚠️ 标记之前的内容照发；之后的一律不发
            #
            # ⭐⭐⭐ **2026-12-02 修的真 bug**（原代码：out = head[self.sent:]）：
            #   self.buf 里**只有还没放行的文本**（本函数每次都把放行过的部分
            #   从 buf 里摘掉了）⇒ head 整段都是「该发还没发」的
            #   ⇒ 原来用**绝对计数** self.sent 去切它 ⇒ **把尾巴整段切没了**。
            #   ⇒ 实测（tools/bench_reasoning_visibility.py）：上游 494 字、
            #     思考里带 JSON 复述时，客户端只收到 394 字（少 21~30 字），
            #     而且**断在半句** ⇒ 看着就像「thinking 被吞了一半」。
            #   ⇒ 现在：head 整段都是未放行的 ⇒ **全部发出去**。
            head = self.buf[:m.start()]
            self.cut = True
            out = head
            self.sent += len(out)
            self.buf = ""
            return out
        if self.cap and (self.sent + len(self.buf)) > self.cap:
            self.cut = True
            keep = max(0, self.cap - self.sent)
            out = self.buf[:keep]
            self.sent += len(out)
            self.buf = ""
            return out
        # 留 32 字节余量（防跨块漏出标记）
        if len(self.buf) > self.hold:
            out = self.buf[:-self.hold]
            self.buf = self.buf[-self.hold:]
            self.sent += len(out)
            return out
        return ""

    def cut_marker(self) -> str:
        """⇒ 被切断时给客户端的说明。

        ⭐ **为什么要说清楚**：流式路径以前**静默截断** ⇒ 客户端只看到
        「思考到一半没了」⇒ 分不清是**模型自己想停了**还是**网关吃了**。
        （非流式路径早就带「…（思考已截断）」⇒ 两条路径口径一致。）
        """
        return "\n…（思考已截断）" if self.cut else ""

    def flush(self) -> str:
        """上游结束了 ⇒ 把还按着的尾巴放出来（已切断则为空）。"""
        if self.cut:
            self.buf = ""
            return ""
        out = self.buf
        self.buf = ""
        self.sent += len(out)
        return out


def sanitize_reasoning(text: str, cap: int | None = None) -> str:
    """一次性清洗**整段**思考链（非流式路径用）。

    ⭐ 规则：① 在 JSON 复述起点**切断** ② 总长**封顶**
    ⭐ 截断处留个标记，免得看起来像模型自己停了。
    """
    if not text:
        return ""
    limit = MAX_REASONING_CHARS if cap is None else cap
    s = text
    m = REASONING_JSON_RE.search(s)
    cut_at_json = bool(m)
    if m:
        s = s[:m.start()]
    cut_at_cap = bool(limit and len(s) > limit)
    if cut_at_cap:
        s = s[:limit]
    s = s.rstrip()
    if cut_at_json or cut_at_cap:
        s += "\n…（思考已截断）"
    return s


# ── 解析上游答复 → 工具调用 ─────────────────────────────────────────────

#: 协议关键字（不是工具名）
PROTO_KEYWORDS = ("final", "error", "tool_call")

#: 候选工具名的来源（按优先级）
_SRC_TOOL = "tool"
_SRC_ACTION = "action"
_SRC_NAME = "name"
_SRC_FUNCTION = "function.name"


def _one_call(v: Any) -> dict | None:
    """从一个 JSON 值里认出一个**候选**工具调用。"""
    if not isinstance(v, dict):
        return None
    names: list[tuple[str, str]] = []

    def push(s: Any, src: str) -> None:
        if isinstance(s, str) and s and not any(n == s for n, _ in names):
            names.append((s, src))

    push(v.get("tool"), _SRC_TOOL)
    # ⚠️ 上游还有另一种形状：`{"action":"write","arguments":{…}}`
    #    （把工具名直接放进 action，省掉 "tool_call"/"tool" 两层）
    a = v.get("action")
    if isinstance(a, str) and a and a not in PROTO_KEYWORDS:
        push(a, _SRC_ACTION)
    push(v.get("name"), _SRC_NAME)
    fn = v.get("function")
    if isinstance(fn, dict):
        push(fn.get("name"), _SRC_FUNCTION)
    if not names:
        return None

    args_val = v.get("arguments")
    if args_val is None:
        args_val = v.get("args")
    if args_val is None and isinstance(v.get("function"), dict):
        args_val = v["function"].get("arguments")
    has_args = args_val is not None
    if isinstance(args_val, str):
        args_s = args_val
    elif has_args:
        try:
            args_s = json.dumps(args_val, ensure_ascii=False)
        except Exception:
            args_s = "{}"
    else:
        args_s = "{}"
    return {"names": names, "args": args_s, "has_args": has_args}


def _resolve_call(c: dict, allowed: list[str]) -> str | None:
    """候选调用解析出的**真工具名**（认得才算数）。

    - **白名单优先**：客户端声明过的工具名 = 铁证；白名单还能**消歧**
      （上游有时把**文件路径**塞进 `tool` ⇒ 光看 `tool` 会拿到不存在的工具）。
    - 白名单为空（客户端没给清单）⇒ 只认**协议位置**的名字，
      且裸 `name` **不认**（否则最终答案里的 `{"name":"张三"}` 会被当成调用）。
    """
    names: list[tuple[str, str]] = c["names"]
    for n, _ in names:
        if n in allowed:
            return n
    if not allowed:
        for n, src in names:
            if src in (_SRC_TOOL, _SRC_FUNCTION):
                return n
            if src == _SRC_ACTION and c["has_args"]:
                return n
        return None
    # 白名单没命中：`action` 位置 + 显式 arguments 才认
    if c["has_args"]:
        for n, src in names:
            if src == _SRC_ACTION:
                return n
    return None


def _extract_calls(v: Any, allowed: list[str], depth: int = 0) -> list[tuple[str, str]]:
    """从一个 JSON 值里找出工具调用（**包括套在 final 的 content 里那种**）。

    ⭐ 上游有 **21%（5/24）** 的情况把调用包在
    `{"action":"final","content":"{…工具调用…}"}` 里
    ⇒ 只查顶层会漏 ⇒ agent 循环直接断。
    """
    if depth > UNWRAP_DEPTH:
        return []
    if isinstance(v, dict):
        arr = v.get("tool_calls")
        if isinstance(arr, list):
            calls = []
            for item in arr:
                c = _one_call(item)
                if not c:
                    continue
                n = _resolve_call(c, allowed)
                if n:
                    calls.append((n, c["args"]))
            if calls:
                return calls
        c = _one_call(v)
        if c:
            n = _resolve_call(c, allowed)
            if n:
                return [(n, c["args"])]
    # 解套：调用可能藏在 content 里（字符串或对象）
    inner = None
    if isinstance(v, dict):
        cv = v.get("content")
        if isinstance(cv, str):
            got = extract_json(cv)
            inner = got if isinstance(got, (dict, list)) else None
        elif isinstance(cv, dict):
            inner = cv
    if inner is not None:
        return _extract_calls(inner, allowed, depth + 1)
    return []


def _deepest_content(v: Any, depth: int = 0) -> str | None:
    """剥到**最里层**的 content 文本（上游可能把 final 套两层）。"""
    if depth > UNWRAP_DEPTH or not isinstance(v, dict):
        return None
    s = v.get("content")
    if not isinstance(s, str):
        return None
    t = s.strip()
    if t.startswith("{"):
        inner = extract_json(t)
        if isinstance(inner, dict):
            a = inner.get("action")
            is_wrapper = (isinstance(a, str) and a in PROTO_KEYWORDS) or ("content" in inner)
            if is_wrapper:
                deeper = _deepest_content(inner, depth + 1)
                if deeper is not None:
                    return deeper
    return t


def _looks_like_protocol_json(text: str) -> bool:
    """
    这段文本里**有没有**协议 JSON 的痕迹。

    ⭐ 用来区分两种「文本」：
      · 上游**本来就**给散文（正常）
      · 上游**给了 JSON 但我们解不出来**（故障 ⇒ 工具调用被吞了）
    ⇒ 兜底时才能说清楚「工具调用未派发」，而不是假装正常。

    ⚠️⚠️ **必须排除围栏内的示例 JSON**（2026-12-03 修）：
      正文里常带三个反引号包起来的 json **示例代码块**
      ⇒ 里面有 {"action": …} ⇒ 旧版会**误判成协议故障**
      ⇒ 于是给一段完全正常的散文硬加「未派发」提示 ⇒ 反而制造新噪声。
    ⇒ 判据：**剥掉围栏代码块之后**还有没有协议痕迹。
    """
    t = text or ""
    if not t:
        return False
    # ⭐ 剥掉 markdown 围栏代码块再判
    _fence = chr(96) * 3
    stripped = re.sub(_fence + ".*?" + _fence, " ", t, flags=re.S)
    for probe in ('{"action"', '{"action":', '{"tool_calls"', '{"tool_calls":'):
        if probe in stripped:
            return True
    return False


def _close_truncated_json(s: str) -> str | None:
    """把**被截断**的 JSON 补齐（关字符串 + 补括号）⇒ 试着救回来。

    ⭐⭐ **场景**（2026-12-03 实测）：上游吐「散文 + JSON」，但答复**中途断了**
      （实测卡在 `rsync … colab:/content/c`，括号永不闭合 ⇒ `_match_span` 返回 None）
      ⇒ 整个工具调用被丢掉。

    ⚠️⚠️ **补齐后 arguments 可能仍缺尾巴** ⇒ **执行半截命令更危险**
      ⇒ 补齐成功时在 arguments 里打标记 `__truncated__: true`
      ⇒ 由调用方/客户端决定要不要执行（网关层默认**不执行**半截命令）。
    """
    t = s or ""
    if not t:
        return None
    in_str = False
    esc = False
    stack: list[str] = []
    for ch in t:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack and stack[-1] == ch:
                stack.pop()
    if not stack and not in_str:
        return None  # 本来就是闭合的 ⇒ 不该走这条路
    out = t
    if in_str:
        # 关字符串前，若末尾是反斜杠要先去掉它（否则补出来的引号会被吃掉）
        if out.endswith("\\"):
            out = out[:-1]
        out += '"'
    out += "".join(reversed(stack))
    return out


def parse_agent_reply(answer: str, allowed: list[str],
                      diag: dict | None = None) -> tuple[str, Any]:
    """解析上游答复。

    返回 `("calls", [(name, args_json), …])` 或 `("text", 文本)`。

    ⭐⭐ `diag`（可选 dict）：**可观测出口**（2026-12-03 加）
      ⇒ 调用方（如 `polymas_openai`）能记下
      · `kind`：calls / text
      · `proto_broken`：上游给了协议 JSON 但**解不出来**（故障）
      · `truncated`：JSON 被**截断**（上游中途断了）
      · `stripped`：回吐给客户端的正文里**剥掉过**裸 JSON 残片
      ⇒ 否则「上游给散文」与「上游 JSON 解析失败」在日志里长得一样
      ⇒ 这类 bug 只能靠肉眼抓。
    """
    text = (answer or "").strip()
    d = diag if diag is not None else {}
    d.setdefault("kind", "text")
    d.setdefault("proto_broken", False)
    d.setdefault("truncated", False)
    d.setdefault("stripped", False)
    v = extract_json(text)
    if v is None:
        # 连 JSON 都不是 ⇒ 可能只是散文，也可能 JSON 坏了 ⇒ 分开说
        if _looks_like_protocol_json(text):
            d["proto_broken"] = True
            # ⭐⭐ 截断修复（2026-12-03）：括号不闭合 ⇒ 试着补齐
            for opener in ('{"action"', '{"tool_calls"'):
                i = text.find(opener)
                if i < 0:
                    continue
                fixed = _close_truncated_json(text[i:])
                if not fixed:
                    continue
                fv = extract_json(fixed)
                if fv is None:
                    continue
                fcalls = _extract_calls(fv, allowed, 0)
                if not fcalls:
                    continue
                # ⭐ 打标记：arguments 可能缺尾巴 ⇒ **半截命令不许执行**
                marked = []
                for n, a in fcalls:
                    try:
                        ad = json.loads(a) if isinstance(a, str) else a
                        if isinstance(ad, dict):
                            ad["__truncated__"] = True
                            a = json.dumps(ad, ensure_ascii=False)
                    except Exception:
                        a = '{"__truncated__": true, "__raw__": ' + json.dumps(a, ensure_ascii=False) + "}"
                    marked.append((n, a))
                d["truncated"] = True
                d["kind"] = "calls"
                return ("calls", marked)
        # 原样当文本（正常：上游答了一段散文）
        return ("text", text)
    calls = _extract_calls(v, allowed, 0)
    if calls:
        d["kind"] = "calls"
        return ("calls", calls)
    # ⭐⭐ **修裸换行后再解一次**（aixueban 2026-11-30 抓到的真 bug）
    # ⚠️⚠️ **2026-12-03 修：守卫放宽**（原来只在 v 带 tool/action 时才走）：
    #   修法 1「扫全部起点」之后，extract_json 可能返回一个**无关的短候选**
    #   （正文里的 rows[0] ⇒ [0]）⇒ v 里既没有 tool 也没有 action
    #   ⇒ 旧守卫把这条路**彻底堵死** ⇒ 裸换行的真工具调用再也救不回来。
    #   ⇒ 现在：**只要文本里有协议痕迹就无条件再跑修复轮**。
    if _looks_like_protocol_json(text):
        v2 = extract_json(_repair_raw_newlines(text))
        if v2 is not None:
            calls2 = _extract_calls(v2, allowed, 0)
            if calls2:
                d["kind"] = "calls"
                return ("calls", calls2)
        v3 = extract_json(_repair_bad_escapes(_repair_raw_newlines(text)))
        if v3 is not None:
            calls3 = _extract_calls(v3, allowed, 0)
            if calls3:
                d["kind"] = "calls"
                return ("calls", calls3)
    t = _deepest_content(v, 0)
    if t is not None:
        return ("text", t)
    if isinstance(v, dict):
        cv = v.get("content")
        if isinstance(cv, str):
            return ("text", cv.strip())
        if cv is not None:
            try:
                return ("text", json.dumps(cv, ensure_ascii=False))
            except Exception:
                pass
    # ⚠️ 兜底：解出了 JSON 但没有 content ⇒ **别把整段 JSON 外壳泄给客户端**
    # ⚠️⚠️ **只有真·协议 JSON 才算故障**（2026-12-03 收紧）：
    #   旧版在这里无条件置 proto_broken ⇒ 连正文里随手写的
    #   {"a": 1} 这种普通 JSON 都被算成「协议故障」
    #   ⇒ 于是一段正常散文被硬加「[网关] 未派发」提示 ⇒ 新噪声。
    if _looks_like_protocol_json(text):
        d["proto_broken"] = True
    return ("text", text)


def parse_agent_reply_safe(answer: str, allowed: list[str],
                           diag: dict | None = None) -> tuple[str, Any]:
    """`parse_agent_reply` + **兜底不许伪装成功**（2026-12-03 修法 3）。

    ⭐⭐ 旧兜底是 `("text", 原文)` ⇒ 把**协议失败**伪装成**正常散文回答**：
      ① 客户端收到一坨带裸 JSON 的正文 ⇒ 用户看到的「格式错乱」；
      ② `tool_calls=0` ⇒ **工具调用没派发** ⇒ 脚本没落盘；
      ③ `kind=text` ⇒ 这轮没记成 tool_ok ⇒ **自动选路的数据被污染**。

    修法：兜底时
      · **剥掉**正文里的裸 JSON 残片（观感正常），
      · **明说**「工具调用未派发」（不撒谎），
      · `diag` 里留 `proto_broken`/`stripped` ⇒ **日志能查**。
    """
    d = diag if diag is not None else {}
    kind, val = parse_agent_reply(answer, allowed, d)
    if kind == "calls":
        return (kind, val)
    text = val if isinstance(val, str) else ""
    if d.get("proto_broken"):
        stripped, did = strip_protocol_json(text)
        if did:
            d["stripped"] = True
            note = PROTOCOL_ERROR_NOTE
            stripped = (stripped + "\n\n" + note) if stripped else note
            return ("text", stripped)
    return (kind, val)


def strip_protocol_json(text: str) -> tuple[str, bool]:
    """把正文里的**协议 JSON 残片**剥掉 ⇒ 只留散文。

    ⭐⭐ **为什么必须剥**（2026-12-03 真 bug）：
      兜底时把整段原文（含 `{"action":"tool_call",…}`）当正文回吐
      ⇒ 客户端看到的是一坨裸 JSON ⇒ 用户观感上的「格式错乱」。
      ⇒ 剥掉之后正文恢复正常（散文），观感问题消失。

    返回 `(剥过的文本, 是否真的剥掉过东西)`。
    """
    t = text or ""
    marks = [i for i in (t.find('{"action"'), t.find('{"tool_calls"'))
             if i >= 0]
    if not marks:
        return (t, False)
    cut = min(marks)
    prose = t[:cut].rstrip()
    # 尾部若还挂着半个 JSON（截断的），一并去掉
    tail = t[cut:]
    # 找出这段 JSON 的配对结束（可能没有 ⇒ 整段都是残片）
    end = _match_span(t, cut)
    if end is None:
        # 截断 ⇒ 从 cut 到文末都是残片
        return (prose, True)
    # 配对成功 ⇒ 说明这段本来是**能解析的** JSON（只是没被认成调用）
    # ⇒ 仍然剥掉（正文里不该出现协议 JSON），保留后面的散文
    rest = t[end:].strip()
    if not rest:
        return (prose, True)
    return ((prose + "\n\n" + rest) if prose else rest, True)


PROTOCOL_ERROR_NOTE = (
    "[网关] 上游返回的工具调用无法解析或未通过工具白名单校验，"
    "本次工具调用**未派发**；已剥掉原始 JSON 片段。"
)


# ── 翻译成 OpenAI 标准形状 ──────────────────────────────────────────────

def tool_calls_of(calls: list[tuple[str, str]], stamp: str = "") -> list[dict]:
    """`(name, args)` → OpenAI 标准 `tool_calls`。

    `stamp` 用来让 id 唯一（aixueban 用纳秒时间戳）。
    """
    out: list[dict] = []
    for i, (name, args) in enumerate(calls):
        cid = f"call_{i}_{stamp}" if stamp else f"call_{i}"
        out.append({
            "id": cid,
            "type": "function",
            "function": {"name": name, "arguments": args},
        })
    return out


def normalize_tool_calls(raw: Any) -> list[dict]:
    """把客户端可能给的各种形状归一成 OpenAI 标准 `tool_calls`。

    容忍：缺 `type`、参数是 dict 而不是字符串、`function` 是扁平的。
    """
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    for i, tc in enumerate(raw):
        if not isinstance(tc, dict):
            continue
        f = tc.get("function")
        if not isinstance(f, dict):
            f = {"name": tc.get("name"), "arguments": tc.get("arguments")}
        name = f.get("name")
        if not isinstance(name, str) or not name:
            continue
        args = f.get("arguments")
        if isinstance(args, (dict, list)):
            try:
                args = json.dumps(args, ensure_ascii=False)
            except Exception:
                args = "{}"
        elif not isinstance(args, str):
            args = "{}"
        tid = tc.get("id")
        out.append({
            "id": tid if isinstance(tid, str) and tid else f"call_{i}",
            "type": "function",
            "function": {"name": name, "arguments": args},
        })
    return out
