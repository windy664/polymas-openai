#!/usr/bin/env python3
"""**网关层**判据：题目无关，衡量「反代网关有没有把上游的产物原样、完整、可用地送到客户端」。

⭐ 这一层是**网关自己的成绩**，与题目无关：
  换一道题、换一个课、换一个上游模型，这层的判据都不变。
  题目层（鹈鹕画得对不对）见 `tools/rubric_pelican.py`，那是**上游模型的成绩**，
  两者必须分开报 —— 混在一起就说不清是谁的锅了。

网关层判据清单
  1  产物非空            上游确实给了代码（网关不能把空当成功）
  2  单个完整代码块      没被拆成多文件（网关不该改结构）
  3  没有被省略号截断    上游没偷懒写 `...`（网关不该中途截断）
  4  无乱码              UTF-8 完好（网关不能把编码搞坏）
  5  语法有效            SVG 合法 XML / HTML 有 html+body（网关不该破坏语法）
  6  渲染无 JS 报错      浏览器实测（产物真的能用）
  7  无资源加载失败      CDN 之类资源都拿到了（网关不该吞资源错误）
  8  画面非空            真的画出了东西
  9  上游产物零损耗      网关返回 == 上游直连返回（逐字节）—— 由 `check_fidelity.py` 单独验
  10 流式 == 非流式      两条协议路径产物一致 —— 由跑分器的流式对照给出
  11 错误如实上报        上游报错时网关不伪造答案 —— 由 `check_fidelity.py` 单独验
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

_FENCE_RE = re.compile(r"```[ \t]*([A-Za-z0-9_+-]*)[ \t]*\r?\n(.*?)(?:```|\Z)", re.S)
_TRUNC_RE = re.compile(r"(?m)^[ \t]*(?://|#|<!--|/\*|\*)?[ \t]*\.\.\.[ \t]*(?:-->|\*/)?[ \t]*$")


def extract_code(text: str) -> tuple[str, int, str]:
    """从回答里抽出代码 ⇒ (代码, 代码块数, 语言标注)。没有围栏就整段当代码。"""
    if not text:
        return "", 0, ""
    blocks = _FENCE_RE.findall(text)
    if not blocks:
        return text.strip(), 0, ""
    lang, body = max(blocks, key=lambda b: len(b[1]))
    return body.strip(), len(blocks), lang.strip()


def _c(cid: str, ok: bool, basis: str, detail: str = "", applicable: bool = True) -> dict:
    return {"id": cid, "pass": bool(ok), "basis": basis, "detail": detail,
            "tier": "gateway", "applicable": applicable}


def svg_wellformed(code: str) -> tuple[bool, str]:
    m = re.search(r"<svg\b.*</svg>", code.strip(), re.S)
    if not m:
        return False, "没找到 <svg>…</svg>"
    try:
        ET.fromstring(m.group(0))
        return True, "XML 合法"
    except ET.ParseError as e:
        return False, f"XML 解析失败: {e}"


def gateway_criteria(task_kind: str, code: str, answer: str | None,
                     probe: dict, analysis: dict) -> list[dict]:
    """题目无关的网关层判据。

    `task_kind`: "svg" | "html"（只影响「语法有效」那一条怎么查）
    `answer`  : 上游**原始回答**（判代码块数/截断要用带围栏的原文）
    """
    ana = analysis or {}
    img = ana.get("image") or {}
    src = answer if answer is not None else code

    crit: list[dict] = []
    crit.append(_c("产物非空", len(code.strip()) > 0, "structural",
                   f"{len(code)} 字符"))
    _c2, nblocks, lang = extract_code(src)
    crit.append(_c("单个完整代码块", nblocks == 1, "structural",
                   f"代码块数={nblocks} 语言={lang or '-'}"
                   + ("" if nblocks == 1 else "（多个块 ⇒ 可能被拆成多文件）")))
    trunc = bool(_TRUNC_RE.search(src))
    crit.append(_c("没有被省略号截断", not trunc, "structural",
                   "检出 `...` 占位" if trunc else "无占位符"))
    moji = "\ufffd" in code
    crit.append(_c("无乱码", not moji, "structural",
                   "检出 U+FFFD" if moji else "UTF-8 正常"))
    if task_kind == "svg":
        ok, why = svg_wellformed(code)
        crit.append(_c("SVG 是合法 XML", ok, "structural", why))
    else:
        has = bool(re.search(r"<\s*html\b", code, re.I)) or bool(re.search(r"<\s*body\b", code, re.I))
        crit.append(_c("是完整 HTML 文档", has, "structural",
                       "找到 <html>/<body>" if has else "缺 <html>/<body>"))
    crit.append(_c("渲染无 JS 报错", not ana.get("js_errors"), "behavioral",
                   "; ".join(ana.get("js_errors") or [])[:300] or "无"))
    crit.append(_c("无资源加载失败", not ana.get("net_errors"), "behavioral",
                   "; ".join(ana.get("net_errors") or [])[:300] or "无"))
    crit.append(_c("画面非空", float(img.get("content_ratio") or 0) >= 0.005, "behavioral",
                   f"非背景像素占比={img.get('content_ratio')}（色数={img.get('distinct_colors')}）"))
    return crit


def summarize(criteria: list[dict]) -> dict:
    ap = [c for c in criteria if c.get("applicable", True)]
    p = sum(1 for c in ap if c["pass"])
    return {"passed": p, "total": len(ap),
            "score": round(p / max(1, len(ap)), 4),
            "failed": [c["id"] for c in ap if not c["pass"]]}
