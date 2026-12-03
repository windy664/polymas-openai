#!/usr/bin/env python3
"""**鹈鹕题目层**判据（rubric = "pelican"）：只管「这道题上上游画得好不好」。

⚠️ 这一层**不是网关的成绩**，是**上游模型的成绩**。
   同一个网关换个模型/换个课，这一层的分会变；
   网关层判据（`tools/grade_artifact.py`）不会变。
   ⇒ 报告必须分开列，否则说不清是谁的锅。

分层依据：
  * 空间关系（轮同径同高、鸟身位置、腿连踏板）大多是靠 id/class 命名去认部件
    ⇒ 属**启发式**：命名不讲究的模型会被冤枉 ⇒ 单列，不混进网关主分。
  * 运动与联动（轮↔踏板、轮↔腿、背景滚动）是**浏览器实测** ⇒ 相对硬。
"""
from __future__ import annotations

import re

from grade_artifact import _c  # noqa: F401  （共用判据构造器）

WHEEL_RE = r"wheel|tire|tyre|轮|spin"
PEDAL_RE = r"pedal|crank|踏板|曲柄"
LEG_RE = r"leg|foot|腿|脚|thigh|shin"


def _bbox_of(part: dict):
    bb = part.get("bb")
    if not bb or len(bb) != 4:
        return None
    x, y, w, h = bb
    return float(x), float(y), float(x + w), float(y + h)


def _dist(a, b) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return (dx * dx + dy * dy) ** 0.5


def wheel_pair(circles: list[dict]):
    """挑出两只轮子：找「同径同高」的一对里半径最大的；找不到就取最大的两个圆。
    ⚠️ 不能直接取前两个 circle —— 轮毂小圆会把判据带沟里（实测踩过）。"""
    real = [c for c in circles if float(c.get("r") or 0) > 0]
    if len(real) < 2:
        return (real[0] if real else None), None
    best = None
    for i in range(len(real)):
        for j in range(i + 1, len(real)):
            a, b = real[i], real[j]
            ra, rb = float(a["r"]), float(b["r"])
            ca, cb = float(a["cy"]), float(b["cy"])
            if abs(ra - rb) <= 0.10 * max(ra, rb) and abs(ca - cb) <= 8:
                score = min(ra, rb)
                if best is None or score > best[0]:
                    best = (score, a, b)
    if best:
        return best[1], best[2]
    real.sort(key=lambda c: -float(c["r"]))
    return real[0], real[1]


def pelican_criteria(task_id: str, code: str, probe: dict, analysis: dict) -> list[dict]:
    """⇒ 题目层判据列表（tier = "task"）。"""
    ana = analysis or {}
    snaps = probe.get("snapshots") or []
    s0 = snaps[0] if snaps else {}
    parts = s0.get("parts") or {}
    circles = s0.get("circles") or []
    link = ana.get("linkage") or {}
    wp = link.get("wheel_pedal") or {}
    wl = link.get("wheel_leg") or {}
    crit: list[dict] = []

    # ── 空间关系（SVG / HTML2D 能从 DOM 量几何）────────────────
    if task_id in ("svg", "html2d"):
        w1, w2 = wheel_pair(circles)
        n_circle = len([c for c in circles if float(c.get("r") or 0) > 0])
        crit.append(_c("有两只轮子", bool(w1 and w2), "behavioral",
                       f"半径>0 的圆={n_circle}，识别出轮子={w1 is not None and w2 is not None}"))
        if w1 and w2:
            r1, r2 = float(w1["r"]), float(w2["r"])
            crit.append(_c("两轮同径", abs(r1 - r2) <= 0.10 * max(r1, r2), "behavioral",
                           f"r1={r1} r2={r2}"))
            cy1, cy2 = float(w1["cy"]), float(w2["cy"])
            crit.append(_c("两轮同高", abs(cy1 - cy2) <= 8, "behavioral", f"cy1={cy1} cy2={cy2}"))
        else:
            crit.append(_c("两轮同径", False, "behavioral", "轮子不足 2 只，无法比"))
            crit.append(_c("两轮同高", False, "behavioral", "轮子不足 2 只，无法比"))
        np_ = int(s0.get("paths") or 0) + int(s0.get("lines") or 0) + int(s0.get("polys") or 0)
        crit.append(_c("有车架结构", np_ >= 2, "behavioral", f"path/line/polygon 合计={np_}"))

    # ── 运动与联动 ────────────────────────────────────────────
    if task_id in ("svg", "html2d"):
        moving = bool(ana.get("moving"))
        crit.append(_c("车轮与踏板联动", bool(wp.get("linked")), "behavioral",
                       "; ".join(wp.get("evidence") or []) or "没找到联动证据",
                       applicable=moving or task_id == "html2d"))
        crit.append(_c("腿部与车轮联动", bool(wl.get("linked")), "behavioral",
                       "; ".join(wl.get("evidence") or []) or "没找到联动证据",
                       applicable=(moving or task_id == "html2d") and bool(link.get("has_leg"))))

    if task_id == "html2d":
        crit.append(_c("背景在滚动", bool(ana.get("bg_moved")), "behavioral",
                       f"bg 层在动={ana.get('bg_moved')} 背景动画={ana.get('bg_anim_running')} 条"))

    if task_id == "threejs":
        src_three = bool(re.search(r"\bTHREE\b|from\s+['\"]three", code))
        crit.append(_c("Three.js 已接入", bool(ana.get("has_three_global")) or src_three,
                       "behavioral+static",
                       f"window.THREE={ana.get('has_three_global')} 源码引用 THREE={src_three}"))
        crit.append(_c("3D 场景在动", float(ana.get("max_frame_diff") or 0) > 0.002
                       or bool(ana.get("canvas_changed")), "behavioral",
                       f"逐帧差分 max={ana.get('max_frame_diff')}（WebGL 读回空白 ⇒ 只能靠截图差分）"))
        has_loop = bool(re.search(r"setAnimationLoop|requestAnimationFrame", code))
        crit.append(_c("有动画循环", has_loop, "static",
                       "找到 setAnimationLoop/requestAnimationFrame" if has_loop else "没有动画循环"))
        derived = re.findall(r"(\w*[Aa]ngle\w*)\s*=\s*(\w*[Aa]ngle\w*)\s*[*/+\-]", code)
        crit.append(_c("车轮与踏板联动（角度同源）", bool(derived), "static",
                       f"角度派生关系={derived[:3]}" if derived else "没找到「轮角由踏板角派生」这类写法"))
        inter = bool(re.search(r"OrbitControls|TrackballControls|FlyControls|"
                               r"pointerdown|pointermove|mousedown|mousemove|"
                               r"addEventListener\s*\(\s*['\"]click", code, re.I))
        crit.append(_c("有交互相机（启发式）", inter, "static",
                       "源码里有 controls/指针事件" if inter else "没找到 controls/指针事件"))

    # ── 启发式：靠 id/class 命名认部件（不混进网关主分）────────
    if task_id in ("svg", "html2d"):
        crit.append(_c("鸟身有元素", len(parts.get("body") or []) >= 1, "behavioral",
                       f"匹配 body/bird/pelican 的元素={len(parts.get('body') or [])}"))
        crit.append(_c("有喙", len(parts.get("beak") or []) >= 1, "behavioral",
                       f"匹配 beak/bill 的元素={len(parts.get('beak') or [])}"))
        crit.append(_c("有腿/脚", len(parts.get("leg") or []) >= 1, "behavioral",
                       f"匹配 leg/foot 的元素={len(parts.get('leg') or [])}"))
        crit.append(_c("有踏板/曲柄", len(parts.get("pedal") or []) >= 1, "behavioral",
                       f"匹配 pedal/crank 的元素={len(parts.get('pedal') or [])}"))
        bodies = [p for p in (parts.get("body") or []) if _bbox_of(p)]
        w1, w2 = wheel_pair(circles)
        if bodies and w1:
            wy = min(float(w1["cy"]), float(w2["cy"]) if w2 else float(w1["cy"]))
            bot = max(_bbox_of(b)[3] for b in bodies)
            crit.append(_c("鸟身没沉到轮轴以下", bot <= wy + 12, "behavioral",
                           f"鸟身下沿={round(bot)} 轮心y={round(wy)}"))
            crit.append(_c("鸟身没飘离车身", bot >= wy - 160, "behavioral",
                           f"鸟身下沿={round(bot)} 轮心y={round(wy)}"))
        legs = [p for p in (parts.get("leg") or []) if _bbox_of(p)]
        peds = [p for p in (parts.get("pedal") or []) if _bbox_of(p)]
        if legs and peds:
            d = min(_dist(_bbox_of(l), _bbox_of(p)) for l in legs for p in peds)
            crit.append(_c("腿连着踏板（距离够近）", d <= 45, "behavioral",
                           f"腿与踏板最近距离={round(d)}px（阈值 45）"))
        else:
            crit.append(_c("腿连着踏板（距离够近）", False, "behavioral",
                           "腿或踏板元素没被识别到"))
    return crit
