#!/usr/bin/env python3
"""tools/isolate_state.py —— **让离线装置别污染生产的统计与日志**。

⭐⭐⭐ **为什么必须有这个**（2026-12-02 实测踩到）：

   自检里的**桩网关**（打桩上游、不触网）走的是**和 production 一样的 Handler**
   ⇒ 于是它把「**假延迟**（1~3ms）+ **故意的错误用例**」也记进了
   **生产的 speed.json** ⇒ 最快的模型 deepseek-v4.1-flash 成功率被算成
   **48%** ⇒ 被成功率门槛降级 ⇒ `auto` 一直挑**最慢的 glm-5.3**
   （实测它的 EMA 是 **251 秒**！）⇒ 用户体验就是「等好久才出结果」。

   ⇒ 装置（自检/桩）**必须**用独立的统计与日志文件 ⇒ 在**导入网关模块之前**
   把路径指到临时目录。

用法（在 import polymas_openai **之前**）：
    import isolate_state  # noqa: F401  —— 必须排在 polymas_openai 前面

⚠️ 用 setdefault ⇒ 外部显式设置的环境变量**优先**（A/B 两臂各用各的）。
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_DIR = tempfile.mkdtemp(prefix="polymas-isolated-")

os.environ.setdefault("POLYMAS_SPEED_FILE", os.path.join(_DIR, "speed.json"))
os.environ.setdefault("POLYMAS_LOG_FILE", os.path.join(_DIR, "requests.jsonl"))


def _cleanup() -> None:
    shutil.rmtree(_DIR, ignore_errors=True)


atexit.register(_cleanup)
