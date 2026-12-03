#!/usr/bin/env python3
"""test_speed_merge.py —— **状态文件并发写**的离线自检。

⭐⭐ **修的是什么**（2026-12-02 实测发现）：
   旧版 `save()` 是**整文件覆盖写** ⇒ 两个进程各写各的 ⇒
   后写的把先写的样本数**盖掉**（实测 deepseek 的 n 从 9 掉到 6）
   ⇒ 排序依据被并发写坏 ⇒ `auto` 的选择开始飘。

⭐ **判据**：两个实例交替写同一个文件 ⇒ **磁盘上的 n 只增不减**。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_speed as SPEED  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def disk_n(path: str, model: str) -> int:
    try:
        with open(path, encoding="utf-8") as f:
            j = json.load(f)
        return int((j.get("stats") or {}).get(model, {}).get("n", 0))
    except Exception:
        return -1


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "speed.json")
        a = SPEED.SpeedRegistry(path=p)
        b = SPEED.SpeedRegistry(path=p)   # 第二个「进程」：启动时 n=0
        a.record("glm-5.3", 1.0, ok=True)
        check_("第一个实例写盘 ⇒ n=1", disk_n(p, "glm-5.3") == 1,
               str(disk_n(p, "glm-5.3")))
        b.record("glm-5.3", 2.0, ok=True)
        check_("第二个实例（内存 n=1）写盘 ⇒ 磁盘 n 不倒退（=1）",
               disk_n(p, "glm-5.3") >= 1, str(disk_n(p, "glm-5.3")))
        a.record("glm-5.3", 1.0, ok=True)
        n_a = disk_n(p, "glm-5.3")
        b.record("glm-5.3", 1.0, ok=True)
        n_b = disk_n(p, "glm-5.3")
        check_("交错写 ⇒ 磁盘 n 不倒退", n_b >= n_a, f"{n_a} → {n_b}")
        check_("交错写 ⇒ n 至少到 2", n_b >= 2, str(n_b))

        # ── 合并规则本身 ──
        m = SPEED.SpeedRegistry._merge(
            {"x": {"n": 9, "ema": 1.0, "ts": 100}},
            {"x": {"n": 6, "ema": 2.0, "ts": 200}})
        check_("n 大的那份胜出", m["x"]["n"] == 9, str(m["x"]))
        m2 = SPEED.SpeedRegistry._merge(
            {"x": {"n": 6, "ema": 1.0, "ts": 100}},
            {"x": {"n": 6, "ema": 2.0, "ts": 200}})
        check_("n 相同 ⇒ ts 新的那份胜出", m2["x"]["ema"] == 2.0, str(m2["x"]))
        m3 = SPEED.SpeedRegistry._merge({"x": {"n": 3}}, {"y": {"n": 1}})
        check_("不同模型各留各的", set(m3) == {"x", "y"}, str(m3))

    print(f"\n{len(FAILED)} 失败" if FAILED else "\n全部通过")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
