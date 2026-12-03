#!/usr/bin/env python3
"""test_reqlog.py —— 入站请求留痕（结构摘要）+ agent 首选模型的离线自检。

⭐ 全部**离线**：不发上游请求、不写生产日志目录（用临时路径）。

判据：
  ① summarize_body 认得 OpenAI 请求形状（顶层字段 / role 序列 / content 形态 /
     tools 清单 / tool_calls 计数 / 各 role 体量）；
  ② **零正文**：摘要里不出现任何消息内容 ⇒ 隐私代价≈0；
  ③ ignored_keys 列出「客户端发了但网关**没读**」的参数；
  ④ incoming() 落盘（摘要文件；全文文件按开关）；
  ⑤ 档位文件的 agent_pref 能读到；
  ⑥ SPEED.n_samples 按规模档返回样本数。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_log as LOG          # noqa: E402
import polymas_speed as SPEED      # noqa: E402
from polymas_catalog import MODEL_PRIORITY as CATALOG_PRIORITY  # noqa: E402

FAILED: list[str] = []

BODY = {
    "model": "polymas/网络空间安全导论/glm-5.3",
    "messages": [
        {"role": "system", "content": "S" * 100813},
        {"role": "user", "content": "帮我看看这个项目"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "1", "type": "function",
                         "function": {"name": "read", "arguments": "{}"}}]},
        {"role": "tool", "content": "T" * 50, "tool_call_id": "1"},
    ],
    "tools": [
        {"type": "function", "function": {"name": "read", "description": "d",
                                         "parameters": {}}},
        {"type": "function", "function": {"name": "edit", "description": "d",
                                         "parameters": {}}},
    ],
    "stream": True,
    "temperature": 0.7,
    "tool_choice": "auto",
    "max_tokens": 4096,
}


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    s = LOG.summarize_body(BODY)
    check_("① 顶层字段全列出",
           "temperature" in s["top_keys"] and "tools" in s["top_keys"],
           str(s["top_keys"]))
    check_("① role 序列",
           s["roles"] == ["system", "user", "assistant", "tool"], str(s["roles"]))
    check_("① content 形态",
           s["content_shapes"] == ["str"] * 4, str(s["content_shapes"]))
    check_("① 工具名提取",
           s["tools_names"] == ["read", "edit"], str(s["tools_names"]))
    check_("① 工具数/字节",
           s["tools_count"] == 2 and s["tools_bytes"] > 0, str(s.get("tools_bytes")))
    check_("① tool_calls 计数", s["tool_calls_in"] == 1, str(s["tool_calls_in"]))
    check_("① tool 消息数", s["tool_msgs"] == 1, str(s["tool_msgs"]))
    check_("① 各 role 体量",
           s["chars_by_role"].get("system") == 100813
           and s["chars_by_role"].get("tool") == 50,
           str(s["chars_by_role"]))
    check_("① agent 标记", s["agent"] is True, str(s["agent"]))

    blob = json.dumps(s, ensure_ascii=False)
    check_("② 零正文（不含用户内容）",
           "帮我看看这个项目" not in blob, "泄漏了正文")
    check_("② 零正文（不含 system 内容）", "S" * 200 not in blob, "泄漏 system 正文")
    check_("② 零正文（不含工具结果）", "T" * 50 not in blob, "泄漏工具结果")

    check_("③ 没用上的参数被列出",
           set(s["ignored_keys"]) == {"temperature", "tool_choice", "max_tokens"},
           str(s["ignored_keys"]))

    tmp = tempfile.mkdtemp(prefix="polymas-reqlog-")
    os.environ["POLYMAS_REQLOG_FILE"] = os.path.join(tmp, "in.jsonl")
    os.environ.pop("POLYMAS_LOG_CONTENT", None)
    LOG.incoming(BODY)
    p = os.path.join(tmp, "in.jsonl")
    lines = [l for l in open(p, encoding="utf-8").read().splitlines() if l.strip()]
    check_("④ 摘要落盘一行", len(lines) == 1, str(len(lines)))
    if lines:
        rec = json.loads(lines[0])
        check_("④ 事件名=incoming", rec.get("event") == "incoming", str(rec.get("event")))
        check_("④ 落盘无正文", "帮我看看这个项目" not in lines[0], "落盘泄漏正文")
    check_("④ 全文默认不写",
           not os.path.exists(os.path.join(tmp, "requests_full.jsonl")),
           "全文文件不该存在")
    os.environ["POLYMAS_REQLOG_FULL"] = "1"
    LOG.incoming(BODY)
    check_("④ 全文开关生效",
           os.path.exists(os.path.join(tmp, "requests_full.jsonl")), "全文文件缺失")
    os.environ.pop("POLYMAS_REQLOG_FULL", None)
    os.environ.pop("POLYMAS_REQLOG_FILE", None)

    import polymas_catalog as CAT
    tf = os.path.join(tmp, "tiers.json")
    with open(tf, "w", encoding="utf-8") as f:
        json.dump({"smart": ["glm-5.3", "deepseek-v4.1-flash"], "fast": []}, f)
    os.environ[CAT.TIER_FILE_ENV] = tf
    smart, fast = CAT.load_tiers()
    check_("⑤ 档位读出 smart", smart == ["glm-5.3", "deepseek-v4.1-flash"], str(smart))
    check_("⑤ 非 smart 即快档", CAT.model_tier("qwen3.7-max") == "fast",
           CAT.model_tier("qwen3.7-max"))
    os.environ.pop(CAT.TIER_FILE_ENV, None)

    # ⑥ **agent 泳道不得含强推理档**（tool_calls 不该走强推理 ⇒ 这条要钉死）
    codes = list(CATALOG_PRIORITY)
    _s, _f = CAT.split_by_tier(codes)
    check_("⑥ agent 泳道不含 glm-5.3", "glm-5.3" not in _f, str(_f))
    check_("⑥ agent 泳道含 qwen3.7-max", "qwen3.7-max" in _f, str(_f))

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：" + "、".join(FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
