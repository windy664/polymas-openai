#!/usr/bin/env python3
"""polymas_desc.py —— 工具描述的**约束感知压缩**（通用机制，不硬编码任何工具名）。

⭐⭐⭐ **为什么要有这个模块**（2026-12-02 实测驱动）：

   opencode 真发来 12 个工具、每个带**完整 JSON schema** ⇒ 原始 tools JSON **14116 字**。
   网关历来把每个工具的描述**一刀切截 80 字**（`MAX_DESC_CHARS`）⇒ 清单 2628 字。

   ⚠️⚠️ **实测切掉了什么**（拿真实载荷逐条量出来的）：

       工具      原描述  保留  丢掉   被切掉的**承载语义**
       execute    1168     80   1088   ❗无 code fence / 无 import / 无 fs / 无定时器 /
                                      只能调 Code Mode catalog 里的工具 / 精确路径与括号记法
       subagent   1380     80   1300   ❗「Available subagents: explore / general」整段
       read        436     80    356   ❗`<line>: <content>` 前缀**不算文件内容**
       websearch   216     80    136   ❗「The current year is 2026」
       question    596     80    516   ❗「Type your own answer 自动加、别自己写」
                                      / `multiple: true` / 首个选项加 "(Recommended)"
       edit        950     80    870   ❗去掉行号前缀 / 换行写 `\n` / oldString 必须唯一
                                      （多匹配 FAIL，除非 replaceAll）
       shell       600     80    520   ❗输出可能被截断（完整结果存文件）/ 超时转后台 /
                                      OPENCODE_SESSION_ID

   ⇒ **截断不是「压缩」，是「删语义」**。
   ⇒ 这与 aixueban §2.31~§2.33 **同族**：那次是「不能用 import/文件系统」那句被截掉，
     上游 100% 往 `execute` 里塞 `require('fs')` ⇒ **截断 ⇒ 上游照错的做**。

⭐⭐ **泛化设计（关键：不硬编码工具名）**：

   旧办法 = `POLYMAS_KEEP_DESC_FULL=subagent` **按工具名开白名单** ⇒ 那正是「咒语」：
   下一种工具（换个客户端、换个版本）又要加一条。

   新办法 = **不认工具、只认文本结构**：

   | 层 | 做什么 |
   |---|---|
   | **切分** | 段落 → 句子 / 列表块（`- `、`1. `）——纯结构 |
   | **分类** | lead（首句）/ 约束（硬模态、否定、字面量）/ **枚举清单**（名字列表）/ 散文 |
   | **原子性** | 约束**整条留或整条丢**，绝不切成碎片（碎片＝没保留） |
   | **分配** | **按各工具的「约束需求量」比例分配全局预算** |

   ⇒ 新工具、新客户端、新的描述写法，**核心一行不改**。

⭐⭐⭐ **三条踩过的坑（都在代码注释里）**：
   ① **截断碎片 ≠ 保留**（"The prefi…" 什么也没保住）⇒ 约束必须原子。
   ② **全局贪心会被单个工具吃光**（`execute` 约束都是长句 ⇒ 全被挤掉）
      ⇒ 改成**按需求比例分配**。
   ③ **同优先级「短的先」会挤掉最重要的**（"no code fence" 比 "Ignore tools outside
      the Code Mode catalog" 长 ⇒ 反而被丢掉）⇒ 优先级不等于长度。

⚠️ **判据独立**：压缩器不认「约束清单」那份 fixture，
   grader 用的是**人工标注**的约束 token（见 `tools/fixtures/tool_constraints.json`），
   两边实现独立 ⇒ 一致才算证据。
"""
from __future__ import annotations

import re
from typing import Any

#: lead 句保留上限（首句通常是最好的一句话摘要）
LEAD_CAP = 120

#: **强约束**标记：丢了会直接照错的做（must/never/only/unavailable/…）
_STRONG = re.compile(
    r"\b(must(?: not)?|never|only|do not|don'?t|does not|doesn'?t|cannot|can'?t|"
    r"unavailable|not available|exactly|verbatim|raw|unique|"
    r"current year|read-only|fresh|ignore)\b",
    re.I,
)

#: **弱约束**标记：会降低正确率，但不一定致命
_WEAK = re.compile(
    r"\b(required|requires?|unless|instead|prefer|fails?|failed|"
    r"no\s+[a-z`]|not\s+part\s+of)\b",
    re.I,
)

#: **字面量**（`multiple: true`、`(Recommended)`、`` `setTimeout` ``、`<line>`）
#: ⇒ 常是硬要求（具体格式/具体名字）
_LITERAL = re.compile(r"`[^`]{1,40}`|\b\w{3,20}\s*:\s*(?:true|false|null)\b"
                      r"|\(\s*Recommended\s*\)|<[A-Za-z_][\w-]{0,20}>", re.I)

#: **名字型列表项**：`explore: …` ⇒ 「explore」是名字（枚举清单）
#: ⚠️ 必须**严格**：否则 `Set \`multiple: true\` …` 会把 "Set `multiple" 当成名字
#:    （踩过：压缩后输出 "Set `multiple Usage notes:" 这样的乱码）
_NAME_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,30}$")

#: 列表行
_LIST_LINE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")

#: 句子切分（英文标点后接大写/引号/反引号 ⇒ 新句）
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(`\[])")

#: 段间空行
_PARA = re.compile(r"\n\s*\n")

#: ⭐⭐ **列表项也要按内容分类**（2026-12-02 实测踩到）
#:   `question` 的三条硬约束（「don't include a separate option」/ `multiple: true` /
#:   「(Recommended)」）**全在列表项里** ⇒ 若一律当低优先级散文，
#:   预算一紧就全丢（判据实测：question 三条全灭）。
#:   ⇒ 列表项照样跑 marker 判定（见 `_classify`）。

#: ⭐⭐ **「开场段事实句」**（2026-12-02 实测踩到）
#:   opencode 这套描述是**陈述体**：`shell` 的整段（"Commands run on Linux using
#:   bash." / "…a truncated preview is returned." / "…move to the background."）
#:   **一个 modal 词都没有** ⇒ 只靠 marker 判定会系统性漏判 ⇒ 约束全丢。
#:   ⇒ 无 marker 的句子另给一档（P_FACT）；这一档**按长度升序**取
#:     （这一档没有别的信号 ⇒ 用「密度」当代理：短句信息密度高）。
P_FACT = 45

#: 优先级（越大越先保留）
P_STRONG = 80
P_LITERAL = 70
P_CATALOG_LABEL = 65
P_CATALOG_HEAD = 60
P_WEAK = 50
P_FACT = 45
P_LIST_PROSE = 20
P_LIST_BODY = 15

#: ⭐ **分层预算**：先保强约束，再保字面量/枚举清单，再保弱约束，再保事实句，最后是列表散文
#: （分层比「按总需求比例分」更贴合语义：**丢一条强约束的代价 > 丢十句散文**）
TIERS = (
    frozenset({P_STRONG}),
    frozenset({P_LITERAL, P_CATALOG_LABEL, P_CATALOG_HEAD}),
    frozenset({P_WEAK}),
    frozenset({P_FACT}),
    frozenset({P_LIST_PROSE}),
)

#: 举例/样例尾巴（可裁掉，不承载约束）
#: ⚠️ **顺序敏感**：先整段吃反引号，再吃括号，最后才吃裸文本
#:    （裸文本那条若先跑，会把 ``such as `tools.<namespace>["tool-name"](input)``` 从中间切断
#:     ——踩过：留下 "preserve bracket notation<namespace>..." 这样的碎片）
_EXAMPLE_PATTERNS = (
    re.compile(r"\s*\((?:e\.g\.|eg\.|i\.e\.|for example)[^)]*\)", re.I),
    re.compile(r"\s+(?:such as|for example|e\.g\.|eg\.|i\.e\.)(\s+`[^`]+`)", re.I),
    re.compile(r"\s+(?:such as|for example|e\.g\.|eg\.|i\.e\.)\s+[^,.;]*[.,;]?", re.I),
)


def _clean_example(text: str) -> str:
    """去掉「举例尾巴」——举例常是唯一需要丢的部分。"""
    out = text
    for pat in _EXAMPLE_PATTERNS:
        out = pat.sub(" ", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    # ⭐ 去掉标点前的空格（"preserve bracket notation ." ⇒ "…notation."）
    out = re.sub(r"\s+([.,;:])", r"\1", out)
    return out.strip()


def _truncate_words(text: str, limit: int) -> str:
    """按**词边界**截断（不切半个单词）；优先切在逗号/冒号处。"""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for sep in (", ", ": ", "; "):
        p = cut.rfind(sep)
        if p > limit * 0.5:
            return cut[:p].rstrip(" ,;:.—-") + "…"
    sp = cut.rfind(" ")
    if sp > limit * 0.6:
        cut = cut[:sp]
    return cut.rstrip(" ,;:.—-") + "…"


def _split_clauses(sent: str) -> list[str]:
    """长约束句 → 子句（只在子句仍带约束标记时用；否则整句保留）。"""
    parts = [p.strip() for p in re.split(r";\s+|\.\s+", sent) if p.strip()]
    if len(parts) <= 1:
        return [sent]
    keep = [p for p in parts
            if _STRONG.search(p) or _WEAK.search(p) or _LITERAL.search(p)]
    return keep or [sent]


def _item_label(body: str) -> tuple[str, bool]:
    """列表项的**标签**：取到第一个冒号前（`explore: Fast agent…` ⇒ `explore`）。

    返回 `(label, is_name)`：`is_name=True` 表示这一项是「**名字**」
    （`explore: …`）⇒ 属于**枚举清单**（高信息密度）；否则是散文（低优先级）。

    ⚠️ **名字必须长得像名字**（`_NAME_LIKE`）：否则 ``Set `multiple: true` …``
       会把 "Set `multiple" 当成名字（踩过：输出变成 "Set `multiple Usage notes:"）。
    """
    m = re.match(r"^([^:]{1,40}):", body)
    if m:
        cand = m.group(1).strip()
        if _NAME_LIKE.match(cand):
            return cand, True
    return _truncate_words(body, 44), False


def segment(desc: str) -> dict[str, Any]:
    """把描述切成**结构单元**（纯结构，不看工具名）。

    返回 `{"lead": str, "units": [{kind,text,prio}]}`
    """
    out: dict[str, Any] = {"lead": "", "units": []}
    if not isinstance(desc, str) or not desc.strip():
        return out
    units: list[dict[str, Any]] = []
    paras = [p for p in _PARA.split(desc) if p.strip()]
    for pi, para in enumerate(paras):
        lines = [ln for ln in para.split("\n") if ln.strip()]
        listy = len(lines) >= 2 and sum(
            1 for ln in lines if _LIST_LINE.match(ln)) >= max(2, len(lines) - 1)
        if listy:
            # 先看这一块是不是「**枚举清单**」（项都是 `名字: 说明`）
            bodies = [_LIST_LINE.sub("", ln).strip()
                      for ln in lines if _LIST_LINE.match(ln)]
            named = sum(1 for b in bodies if _item_label(b)[1])
            catalog = bool(bodies) and named >= max(1, len(bodies) // 2)
            head = lines[0] if not _LIST_LINE.match(lines[0]) else ""
            # ⭐ 列表块的**首行常常就是 lead**（"Use this tool when… This allows you to:"）
            #    ⇒ 首行要拆开：前半当 lead，后半当列表头。
            #    （踩过：整行当列表头 ⇒ lead 丢失 ⇒ question 的描述只剩 "Usage notes:"）
            head_rest = head
            if head and pi == 0 and not out["lead"]:
                sents = [s.strip() for s in _SENT.split(head) if s.strip()]
                out["lead"] = _truncate_words(sents[0], LEAD_CAP)
                head_rest = " ".join(sents[1:]).strip()
            if catalog and bodies:
                # ⭐⭐ **枚举清单合并成一条**（实测踩到）：
                #   分开列会变成 "Available subagents: explore general"
                #   ⇒ 两个名字黏在一起、且被别的句子插在中间
                #   ⇒ 上游读到的不是一份「清单」⇒ 照着猜名字。
                #   ⇒ 合成一条："Available subagents: explore, general"
                labels = [_item_label(b)[0] for b in bodies]
                prefix = head_rest
                if prefix and not prefix.rstrip().endswith(":"):
                    prefix += ":"
                merged = (prefix + " " if prefix else "") + ", ".join(labels)
                units.append({"kind": "catalog", "text": merged,
                              "prio": P_CATALOG_HEAD})
            elif head_rest:
                units.append({"kind": "list_head", "text": head_rest.strip(),
                              "prio": P_LIST_PROSE})
            for body in bodies:
                label, is_name = _item_label(body)
                prio = _classify(body)
                if is_name:
                    if not catalog:
                        units.append({"kind": "catalog_label", "text": label,
                                      "prio": P_CATALOG_LABEL})
                    # 名字项**正文里若还有约束**（例如 "webfetch: … 不带鉴权"）
                    #    ⇒ 名字和约束都要留（只留名字会丢语义）
                    if prio:
                        units.append({"kind": "list_constraint", "text": body,
                                      "prio": prio})
                elif prio:
                    # ⭐ 列表项**照样按内容分类**（实测：`question` 的三条硬约束
                    #   全在列表项里 ⇒ 一律当散文 ⇒ 预算一紧全丢）
                    units.append({"kind": "list_constraint", "text": body,
                                  "prio": prio})
                else:
                    units.append({"kind": "list_prose", "text": body,
                                  "prio": P_LIST_PROSE})
                units.append({"kind": "list_body", "text": body, "prio": P_LIST_BODY})
            continue
        sents = [s.strip() for s in _SENT.split(para.strip()) if s.strip()]
        for si, s in enumerate(sents):
            if pi == 0 and si == 0:
                out["lead"] = _truncate_words(s, LEAD_CAP)
                continue
            cleaned = _clean_example(s)
            prio = _classify(s)
            if not prio:
                # ⭐ 无 marker 的句子 = **事实句**（陈述体描述的常态）
                #   ⇒ 单独一档（P_FACT），这一档按**长度升序**取（密度代理）
                units.append({"kind": "fact", "text": cleaned, "prio": P_FACT})
                continue
            if len(cleaned) > 170:
                for cl in _split_clauses(cleaned):
                    units.append({"kind": "constraint", "text": cl, "prio": prio})
            else:
                units.append({"kind": "constraint", "text": cleaned, "prio": prio})
    out["units"] = units
    return out


def _classify(text: str) -> int:
    """按**内容**给一句/一条定优先级（0 = 没有硬标记）。

    ⭐ 纯规则、不认工具名 ⇒ 换客户端/换写法都不用改。
    """
    if _STRONG.search(text):
        return P_STRONG
    if _LITERAL.search(text):
        return P_LITERAL
    if _WEAK.search(text):
        return P_WEAK
    return 0


def _render_lead(seg: dict[str, Any]) -> str:
    return seg.get("lead") or ""


def compress_all(descs: list[str], total_budget: int) -> list[str]:
    """压缩一整批描述。

    ⭐ **总长度 ≤ total_budget**（与一刀切截断同预算 ⇒ 长度不变）。
    ⭐ 约束**原子**：整条留或整条丢。
    ⭐ **按需求比例分配**：约束多的工具多拿，纯散文工具少拿
       （踩过：全局贪心 ⇒ `execute` 长约束全被挤掉；「短的先」⇒ 最重要的
        "no code fence" 反而被丢）
    """
    segs = [segment(d) for d in descs]
    n = len(segs)
    if n == 0:
        return []
    leads = [_render_lead(s) for s in segs]
    lead_total = sum(len(x) for x in leads)
    if lead_total > total_budget:
        # 连 lead 都放不下 ⇒ 按比例压（极端情况）
        scale = total_budget / max(1, lead_total)
        return [" ".join([_truncate_words(l, max(8, int(len(l) * scale)))] if l else [])
                for l in leads]

    # 各工具的单元（lead 除外，lead 必留）
    units_per = []
    for seg in segs:
        units_per.append([u for u in seg["units"]
                          if u["kind"] != "list_body" and u["text"]])
    parts: list[list[str]] = [[l] if l else [] for l in leads]
    picked: list[list[int]] = [[] for _ in range(n)]
    remaining = total_budget - lead_total

    # ⭐⭐ **分层预算**（不是按总需求比例分）
    for tier in TIERS:
        tier_units: list[list[int]] = []
        demand: list[int] = []
        for us in units_per:
            idxs = [i for i, u in enumerate(us) if u["prio"] in tier]
            tier_units.append(idxs)
            demand.append(sum(len(us[i]["text"]) + 1 for i in idxs))
        total_demand = sum(demand)
        if total_demand <= 0 or remaining <= 0:
            continue
        tier_budget = min(remaining, total_demand)
        share: list[int] = [0] * n
        extra = tier_budget
        for i in range(n):
            take = int(tier_budget * demand[i] / total_demand)
            share[i] = take
            extra -= take
        order = sorted(range(n), key=lambda i: -demand[i])
        k = 0
        while extra > 0 and order:
            share[order[k % len(order)]] += 1
            extra -= 1
            k += 1
        for i in range(n):
            if not tier_units[i]:
                continue
            used = sum(len(p) for p in parts[i])
            # ⚠️ 上限 = **当前已用 + 本层分到的额度**（不是 lead 长度 + 额度）
            #    （踩过：用 lead 当基数 ⇒ 前面几层已经用掉的量被漏算
            #     ⇒ 后面几层几乎拿不到东西 ⇒ 事实句全丢）
            cap = used + share[i]
            idxs = tier_units[i]
            if tier == frozenset({P_FACT}):
                # ⭐ 事实层没有别的信号 ⇒ 用**长度**当密度代理（短的先）
                idxs = sorted(idxs, key=lambda j: len(units_per[i][j]["text"]))
            for j in idxs:
                c = len(units_per[i][j]["text"]) + 1
                if used + c > cap:
                    continue
                picked[i].append(j)
                used += c
        remaining -= tier_budget

    # ⭐⭐ **按文档顺序输出**（不是按层顺序！）
    #   （踩过：层顺序输出 ⇒「Available subagents」被挤到段落后面 ⇒ 上游读到的
    #    不是一份清单 ⇒ 照着瞎猜名字 ⇒ 实测 A 臂 6/6 全猜错）
    for i in range(n):
        for j in sorted(picked[i]):
            parts[i].append(units_per[i][j]["text"])
    return [" ".join(_sentences(p)) for p in parts]


def _sentences(parts: list[str]) -> list[str]:
    """把单元拼成**读得通的句子**（缺句号就补上）。

    ⭐ 不补的话会黏成一片："…free form answers Set `multiple: true`…"
    ⇒ 上游读到的是**流水账**，不是一条条约束。
    """
    out: list[str] = []
    for p in parts:
        t = p.strip()
        if not t:
            continue
        if t[-1] not in ".!?:;":
            t += "."
        out.append(t)
    return out
