#!/usr/bin/env python3
"""判据自检：网关层 + 题目层都做**正/负向对照**。

为什么必须写这个：
  判据自己会错（本项目反复踩的坑）。判据恒过 ⇒ 分数全是废的。
  每条判据配一个「坏样本」，坏样本必须被抓出来 ⇒ 等价于变异测试。

两个正样本：
  GOOD_SVG  静态 SVG（经典鹈鹕测试形态）—— 不要求会动 ⇒ 动/联动判 N/A
  GOOD_HTML HTML + CSS @keyframes 动画（最常见的真实形态）

跑：
    python3 tools/test_grade_artifact.py
"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from grade_artifact import extract_code, gateway_criteria, summarize   # noqa: E402
from render_probe import analyse, render_probe                          # noqa: E402
from rubric_pelican import pelican_criteria                            # noqa: E402

GOOD_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="800" height="500" viewBox="0 0 800 500">
  <rect id="bg" x="0" y="0" width="800" height="500" fill="#cfe8ff"/>
  <g id="bike">
    <circle id="wheel-rear" cx="220" cy="380" r="70" fill="none" stroke="#111" stroke-width="6"/>
    <circle id="wheel-front" cx="560" cy="380" r="70" fill="none" stroke="#111" stroke-width="6"/>
    <g id="frame">
      <line x1="220" y1="380" x2="330" y2="380" stroke="#c33" stroke-width="6"/>
      <line x1="330" y1="380" x2="430" y2="270" stroke="#c33" stroke-width="6"/>
      <line x1="430" y1="270" x2="560" y2="380" stroke="#c33" stroke-width="6"/>
      <line x1="430" y1="270" x2="330" y2="380" stroke="#c33" stroke-width="6"/>
    </g>
    <g id="pedal"><circle id="pedal-dot" cx="330" cy="380" r="9" fill="#333"/></g>
  </g>
  <g id="pelican-body">
    <ellipse id="body" cx="370" cy="250" rx="90" ry="55" fill="#f6f1e3" stroke="#333" stroke-width="3"/>
    <path id="beak" d="M455 240 L580 255 L455 272 Z" fill="#f2a03d" stroke="#333" stroke-width="3"/>
    <path id="wing" d="M320 235 q60 -35 100 5 q-50 45 -100 -5 Z" fill="#ded5bf" stroke="#333" stroke-width="3"/>
  </g>
  <line id="leg" x1="370" y1="300" x2="330" y2="380" stroke="#333" stroke-width="7"/>
</svg>
"""

GOOD_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
:root { --cycle: 2s; }
body { margin:0; overflow:hidden; background:#cfe8ff; }
svg { width:100vw; height:100vh; }
.wheel { transform-box: fill-box; transform-origin: center; animation: spin var(--cycle) linear infinite; }
.leg { transform-box: fill-box; transform-origin: top center; animation: legSwing var(--cycle) ease-in-out infinite; }
.pedal { transform-box: fill-box; transform-origin: center; animation: spin var(--cycle) linear infinite; }
.bg-layer { animation: scrollBg var(--cycle) linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@keyframes legSwing { 0%,100% { transform: rotate(-20deg); } 50% { transform: rotate(20deg); } }
@keyframes scrollBg { from { transform: translateX(0); } to { transform: translateX(-200px); } }
</style></head><body>
<svg viewBox="0 0 800 500" xmlns="http://www.w3.org/2000/svg">
  <rect class="bg-layer" x="-200" y="0" width="1200" height="500" fill="#cfe8ff"/>
  <rect x="0" y="430" width="800" height="70" fill="#9ac97a"/>
  <circle class="wheel" id="wheel-rear" cx="220" cy="380" r="70" fill="none" stroke="#111" stroke-width="6"/>
  <circle class="wheel" id="wheel-front" cx="560" cy="380" r="70" fill="none" stroke="#111" stroke-width="6"/>
  <g id="frame">
    <line x1="220" y1="380" x2="330" y2="380" stroke="#c33" stroke-width="6"/>
    <line x1="330" y1="380" x2="430" y2="270" stroke="#c33" stroke-width="6"/>
    <line x1="430" y1="270" x2="560" y2="380" stroke="#c33" stroke-width="6"/>
  </g>
  <g class="pedal" id="pedal"><circle id="pedal-dot" cx="330" cy="380" r="9" fill="#333"/></g>
  <g id="pelican-body">
    <ellipse id="body" cx="370" cy="250" rx="90" ry="55" fill="#f6f1e3" stroke="#333" stroke-width="3"/>
    <path id="beak" d="M455 240 L580 255 L455 272 Z" fill="#f2a03d" stroke="#333" stroke-width="3"/>
  </g>
  <line class="leg" id="leg" x1="370" y1="300" x2="330" y2="380" stroke="#333" stroke-width="7"/>
</svg>
</body></html>
"""


def _mutate_all(src: str, pairs: list[tuple[str, str]]) -> str:
    out = src
    for old, new in pairs:
        assert old in out, f"样本里找不到 {old!r}"
        out = out.replace(old, new)
    return out


BIRD_UP = [
    ('<ellipse id="body" cx="370" cy="250" rx="90" ry="55"',
     '<ellipse id="body" cx="370" cy="40" rx="90" ry="55"'),
    ('<path id="beak" d="M455 240 L580 255 L455 272 Z"',
     '<path id="beak" d="M455 30 L580 45 L455 62 Z"'),
    ('<path id="wing" d="M320 235 q60 -35 100 5 q-50 45 -100 -5 Z"',
     '<path id="wing" d="M320 25 q60 -35 100 5 q-50 45 -100 -5 Z"'),
]
BIRD_DOWN = [
    ('<ellipse id="body" cx="370" cy="250" rx="90" ry="55"',
     '<ellipse id="body" cx="370" cy="420" rx="90" ry="55"'),
    ('<path id="beak" d="M455 240 L580 255 L455 272 Z"',
     '<path id="beak" d="M455 410 L580 425 L455 442 Z"'),
    ('<path id="wing" d="M320 235 q60 -35 100 5 q-50 45 -100 -5 Z"',
     '<path id="wing" d="M320 405 q60 -35 100 5 q-50 45 -100 -5 Z"'),
]

# (样本名, 代码, 任务, 层, 期望被抓出的判据)
BAD_CASES = [
    # ── 网关层负样本 ───────────────────────────────────────────
    ("网关层 产物为空", "", "svg", "gateway", "产物非空"),
    ("网关层 被省略号截断", GOOD_SVG.replace("</svg>", "    ...\n</svg>"), "svg", "gateway", "没有被省略号截断"),
    ("网关层 有乱码", GOOD_SVG.replace("鹈鹕", "???") + "\n<!-- 乱码：\ufffd -->",
     "svg", "gateway", "无乱码"),
    ("网关层 XML 非法", GOOD_SVG.replace("</g>", "", 1), "svg", "gateway", "SVG 是合法 XML"),
    ("网关层 HTML 不完整", "<svg viewBox='0 0 10 10'><circle r='5'/></svg>", "html2d", "gateway", "是完整 HTML 文档"),
    ("网关层 JS 报错",
     GOOD_HTML.replace("</body>", "<script>throw new Error('boom');</script></body>"),
     "html2d", "gateway", "渲染无 JS 报错"),
    ("网关层 资源加载失败",
     GOOD_HTML.replace("</body>", "<script src='https://cdn.invalid.example/nope.js'></script></body>"),
     "html2d", "gateway", "无资源加载失败"),
    # ── 题目层负样本 ───────────────────────────────────────────
    ("题目层 SVG 两轮不同径",
     _mutate_all(GOOD_SVG, [('id="wheel-front" cx="560" cy="380" r="70"',
                             'id="wheel-front" cx="560" cy="380" r="30"')]),
     "svg", "task", "两轮同径"),
    ("题目层 SVG 鸟飘到天上", _mutate_all(GOOD_SVG, BIRD_UP), "svg", "task", "鸟身没飘离车身"),
    ("题目层 SVG 鸟陷进地面", _mutate_all(GOOD_SVG, BIRD_DOWN), "svg", "task", "鸟身没沉到轮轴以下"),
    ("题目层 SVG 腿离踏板太远",
     _mutate_all(GOOD_SVG, [('<line id="leg" x1="370" y1="300" x2="330" y2="380"',
                             '<line id="leg" x1="700" y1="120" x2="720" y2="140"')]),
     "svg", "task", "腿连着踏板（距离够近）"),
    ("题目层 HTML 腿不联动",
     GOOD_HTML.replace(".leg { transform-box: fill-box; transform-origin: top center;"
                       " animation: legSwing var(--cycle) ease-in-out infinite; }", ""),
     "html2d", "task", "腿部与车轮联动"),
    ("题目层 HTML 轮腿不同周期",
     GOOD_HTML.replace("animation: legSwing var(--cycle)", "animation: legSwing 3.7s"),
     "html2d", "task", "腿部与车轮联动"),
    ("题目层 HTML 背景不滚",
     GOOD_HTML.replace(".bg-layer { animation: scrollBg var(--cycle) linear infinite; }", ""),
     "html2d", "task", "背景在滚动"),
]


def render_and_grade(code: str, task: str) -> tuple[dict, dict, dict]:
    with tempfile.TemporaryDirectory(prefix="artifact-selftest-") as d:
        path = os.path.join(d, "a." + ("svg" if task == "svg" else "html"))
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        probe = render_probe(path)
        ana = analyse(probe)
        answer = f"这是产物：\n```{'svg' if task == 'svg' else 'html'}\n{code}\n```\n"
        gw = gateway_criteria(task, code, answer, probe, ana)
        tk = pelican_criteria(task, code, probe, ana)
        return {"criteria": gw, **summarize(gw)}, {"criteria": tk, **summarize(tk)}, ana


def main() -> int:
    fails: list[str] = []

    for task, code in (("svg", GOOD_SVG), ("html2d", GOOD_HTML)):
        gw, tk, ana = render_and_grade(code, task)
        print(f"\n[正向 {task}] 网关层 {gw['passed']}/{gw['total']}"
              f"  题目层 {tk['passed']}/{tk['total']}"
              f"  运动证据={ana.get('motion_evidence')}")
        for c in gw["criteria"]:
            mark = "✅" if c["pass"] else ("➖" if not c.get("applicable", True) else "❌")
            print(f"   {mark} [网关] {c['id']}  {c['detail']}")
        for c in tk["criteria"]:
            mark = "✅" if c["pass"] else ("➖" if not c.get("applicable", True) else "❌")
            print(f"   {mark} [题目] {c['id']}  {c['detail']}")
        if gw["passed"] != gw["total"]:
            fails.append(f"正向 {task} 网关层没全过：{gw['failed']}")

    for name, code, task, layer, expect in BAD_CASES:
        gw, tk, _ = render_and_grade(code, task)
        grp = gw if layer == "gateway" else tk
        ok = expect in grp["failed"]
        print(f"[负向] {name}: {'✅ 抓到 ' + expect if ok else '❌ 没抓到 ' + expect}"
              f"（失败={grp['failed']}）")
        if not ok:
            fails.append(f"负向样本「{name}」没抓到「{expect}」")

    c1, n1, l1 = extract_code("前面是废话\n```svg\n<svg></svg>\n```\n后面")
    c2, n2, l2 = extract_code("没有围栏的裸代码 <svg></svg>")
    if (n1, l1) != (1, "svg") or "<svg>" not in c1:
        fails.append(f"extract_code 围栏解析不对：{(n1, l1, c1[:40])}")
    if n2 != 0 or "<svg>" not in c2:
        fails.append(f"extract_code 无围栏解析不对：{(n2, c2[:40])}")
    print(f"\n[抽取] 围栏={n1}/{l1} 裸代码={n2}")

    print()
    if fails:
        print("❌ 判据自检失败：")
        for f_ in fails:
            print("  - " + f_)
        return 1
    print("✅ 判据自检全部通过（正向全过 + 每个负向样本都被抓到）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
