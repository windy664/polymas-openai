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
#: ⭐ 入站摘要日志同理（2026-12-04 实测补的洞）：
#: 之前只隔离了 speed.json + requests.jsonl，**漏了 requests_in.jsonl**
#: ⇒ 离线自检把「假入站」写进生产入站日志 ⇒ 用户看入站视图时混进测试噪声
#: （实测：跑一遍 26 项自检 ⇒ 生产 requests_in.jsonl 涨 8887 字节）
os.environ.setdefault("POLYMAS_REQLOG_FILE", os.path.join(_DIR, "requests_in.jsonl"))
#: ⭐ trace 目录同理（2026-12-05 阶段 4a 补的洞）：判据要核对「生产四个状态文件 0 增长」，
#: 而 trace 是第四个（POLYMAS_TRACE_DIR/upstream.jsonl）⇒ 不隔离就可能把测试原文写进生产 trace。
os.environ.setdefault("POLYMAS_TRACE_DIR", os.path.join(_DIR, "trace"))


def _cleanup() -> None:
    shutil.rmtree(_DIR, ignore_errors=True)


atexit.register(_cleanup)
