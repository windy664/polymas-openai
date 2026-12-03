#!/usr/bin/env python3
"""**网关协议层**的离线确定性测试（不触网、不花钱）。

为什么要有这个：
  在线比「网关返回 vs 上游直连」是**随机**的 —— 上游 LLM 同一个 prompt
  两次调用就能差 40%+（实测 jaccard≈0.53）⇒ 靠它判断保真度不可靠。
  而**协议层**（把一段文本变成合法的 OpenAI SSE、再还原回来）是**确定性的**
  ⇒ 这里做**字节级**的还原断言：
     ① 拼接后的 delta.content 必须与原文**逐字节相同**（长文本也不截断）
     ② SSE 结构合法（字段齐全、finish_reason 收尾、有 [DONE]）
     ③ reasoning_content 走独立字段、不污染 content

跑：
    python3 tools/test_gateway_protocol.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_openai as pm  # noqa: E402


def _parse_sse(chunks: list[bytes]) -> tuple[str, str, list[dict]]:
    """把 SSE 字节流还原 ⇒ (content, reasoning, 原始事件列表)。"""
    content, reasoning, events = [], [], []
    for raw in chunks:
        text = raw.decode("utf-8")
        for block in text.split("\n\n"):
            block = block.strip()
            if not block.startswith("data:"):
                continue
            payload = block[5:].strip()
            if payload == "[DONE]":
                events.append({"done": True})
                continue
            ev = json.loads(payload)
            events.append(ev)
            d = (ev.get("choices") or [{}])[0].get("delta") or {}
            if d.get("content"):
                content.append(d["content"])
            if d.get("reasoning_content"):
                reasoning.append(d["reasoning_content"])
    return "".join(content), "".join(reasoning), events


def main() -> int:
    fails: list[str] = []

    # ── ① 长文本字节级还原（10 万字符，含中文/emoji/换行）──────────
    body = ("鹈鹕骑自行车 pelican 🚲\n" * 4000) + "```svg\n<svg/>\n```\n" + "x" * 50000
    chunks = pm.to_openai_stream(body)
    content, _, events = _parse_sse(chunks)
    if content != body:
        fails.append(f"长文本还原不一致：原文 {len(body)} 字符，还原 {len(content)} 字符")
    print(f"[1] 长文本还原：原文 {len(body)} 字符 → 还原 {len(content)} 字符 "
          f"{'✅' if content == body else '❌'}（{len(chunks)} 个 chunk）")

    # ── ② 空答案不炸 ─────────────────────────────────────────────
    try:
        c2, _, _ = _parse_sse(pm.to_openai_stream(""))
        ok = c2 == ""
    except Exception as e:
        ok = False
        fails.append(f"空答案处理异常：{e}")
    print(f"[2] 空答案：{'✅' if ok else '❌'}")

    # ── ③ SSE 结构合法 ───────────────────────────────────────────
    need = {"id", "object", "created", "model", "choices"}
    bad = [e for e in events if not e.get("done") and not need.issubset(e.keys())]
    last = [e for e in events if e.get("choices") and e["choices"][0].get("finish_reason") == "stop"]
    has_done = any(e.get("done") for e in events)
    ok = (not bad) and last and has_done
    if bad:
        fails.append(f"{len(bad)} 个 chunk 缺字段")
    if not last:
        fails.append("没有 finish_reason=stop 的收尾 chunk")
    if not has_done:
        fails.append("缺少 [DONE]")
    print(f"[3] SSE 结构：字段齐全 {'✅' if not bad else '❌'}，收尾 chunk "
          f"{'✅' if last else '❌'}，[DONE] {'✅' if has_done else '❌'}")

    # ── ④ reasoning_content 独立字段，不污染 content ─────────────
    rc = pm._openai_chunk("思考中…", reasoning=True)
    ev = json.loads(rc.decode("utf-8").split("data: ", 1)[1].strip())
    d = ev["choices"][0]["delta"]
    ok = d.get("reasoning_content") == "思考中…" and "content" not in d
    if not ok:
        fails.append(f"reasoning chunk 结构不对：{d}")
    print(f"[4] reasoning_content 独立字段：{'✅' if ok else '❌'}  delta={d}")

    # ── ⑤ 混合流（content + reasoning 交替）还原正确 ─────────────
    mixed = []
    for i in range(50):
        mixed.append(pm._openai_chunk(f"答{i}", reasoning=False))
        mixed.append(pm._openai_chunk(f"想{i}", reasoning=True))
    mixed.append(pm._openai_done())
    mixed.append(b"data: [DONE]\n\n")
    c5, r5, _ = _parse_sse(mixed)
    ok = c5 == "".join(f"答{i}" for i in range(50)) and r5 == "".join(f"想{i}" for i in range(50))
    if not ok:
        fails.append("混合流还原错误")
    print(f"[5] 混合流（content+reasoning）还原：{'✅' if ok else '❌'}")

    # ── ⑥ 切块边界：40 字符切分不应丢字或重字 ─────────────────────
    tricky = "a" * 39 + "b" + "c" * 41
    c6, _, _ = _parse_sse(pm.to_openai_stream(tricky))
    ok = c6 == tricky
    if not ok:
        fails.append("切块边界丢字/重字")
    print(f"[6] 切块边界（39+1+41 字符）：{'✅' if ok else '❌'}")

    # ── ⑦ model 字段解析：别名 + 课程 + 上游模型 ─────────────────
    print("[7] model 字段解析：")
    gw = pm.Gateway.__new__(pm.Gateway)      # 不跑 __init__（免得连网）
    # ⭐ 用**实测的**上游模型码列表（含真实大小写：`Doubao-Seed-2.1-pro` 是驼峰的）
    #   ⇒ 才能验证「大小写不敏感匹配 ⇒ 返回规范写法」这条
    gw._model_codes = {"deepseek-v4.1-flash", "qwen3.8-max", "qwen3.8-flash",
                       "Doubao-Seed-2.1-pro", "Doubao-Seed-2.0-mini",
                       "doubao-seed-evolving", "Doubao-Seed-2.1-turbo",
                       "glm-5.3-flash", "glm-5.3", "qwen3.7-max"}
    gw._model_codes_at = 1e18
    gw._model_lock = __import__("threading").Lock()

    def split(s: str):
        return gw.split_model(s)

    cases = [
        # (输入, 期望课程, 期望上游模型)
        ("polymas/网络安全", "网络安全", ""),
        ("polymas/网络空间安全导论/glm-5.3", "网络空间安全导论", "glm-5.3"),
        ("glm-5.3", "", "glm-5.3"),                       # 裸模型码 ⇒ 默认课程
        ("netsec", "网络空间安全导论", ""),                 # ⭐ 扁平别名
        ("netsec-glm", "网络空间安全导论", "glm-5.3"),      # ⭐ 别名 + 上游模型
        ("NETSEC-GLM", "网络空间安全导论", "glm-5.3"),      # 别名大小写不敏感
        ("cs", "程序设计基础", ""),
        # ⭐ 别名表覆盖**全部 4 门课代表**（实测它们的上游模型列表完全相同）
        ("ideology-glm", "思想道德与法治", "glm-5.3"),
        ("security-qwen", "国家安全教育", "qwen3.8-max"),
        ("career-doubao", "职业生涯规划", "Doubao-Seed-2.1-pro"),
    ]
    for src, want_course, want_model in cases:
        got_c, got_m = split(src)
        ok = (got_c == want_course) and (got_m == want_model)
        if not ok:
            fails.append(f"model 解析 {src!r} ⇒ ({got_c!r},{got_m!r})，"
                         f"期望 ({want_course!r},{want_model!r})")
        print(f"   {'✅' if ok else '❌'} {src!r} → 课程={got_c!r} 模型={got_m!r}")

    # ⭐ 图谱课**不能切模型**（Dify workflow 固定 kg-qa-deepseek-R1）⇒ 别名表里
    #    **不该有** cs-glm / math-glm 这种组合
    for bad in ("cs-glm", "cs-qwen", "math-glm", "math-doubao"):
        ok = bad not in pm.MODEL_ALIASES
        if not ok:
            fails.append(f"图谱课不该有可切模型的别名：{bad}")
        print(f"   {'✅' if ok else '❌'} 图谱课无组合别名 {bad!r}")

    # ⭐ 4 门课代表 × 3 个强模型 = 12 个组合 + 6 个单门课 = 18 个别名
    n_combo = sum(1 for v in pm.MODEL_ALIASES.values() if "/" in v)
    n_plain = len(pm.MODEL_ALIASES) - n_combo
    ok = (n_combo == 12 and n_plain == 6)
    if not ok:
        fails.append(f"别名表规模不对：组合 {n_combo}（期望 12）、单门 {n_plain}（期望 6）")
    print(f"   {'✅' if ok else '❌'} 别名表规模：组合 {n_combo} + 单门 {n_plain} = "
          f"{len(pm.MODEL_ALIASES)}")

    print()
    if fails:
        print("❌ 协议层自检失败：")
        for f_ in fails:
            print("  - " + f_)
        return 1
    print("✅ 协议层自检全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
