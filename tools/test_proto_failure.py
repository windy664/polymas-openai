#!/usr/bin/env python3
"""test_proto_failure.py —— **协议失败**（工具调用未派发）的离线自检。

⭐⭐⭐ **判据来自真实故障**（2026-12-04 生产实测）：
   上游把一条**超长脚本**塞进一次 shell 调用 ⇒ 答复在 JSON **中途**被截断
   ⇒ 网关的「截断修复」本可救回该调用，**但被一个假候选挡住了**：
      extract_json 抽到正文里的 [3] ⇒ 返回值不是 None
      ⇒ 而截断修复分支**只在 extract_json 返回 None 时**才跑
      ⇒ 本可救回的调用被丢掉 ⇒ 客户端只看到
         「[网关] 上游返回的工具调用无法解析或未通过工具白名单校验…」
   ⇒ 真样本只留本地（~/.local/share/polymas-openai/fixtures/），
     仓库里放**同形状的合成样本**。

用法：python3 tools/test_proto_failure.py
"""
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

import polymas_agent as A  # noqa: E402
from fixtures.tool_manifests import opencode_tools  # noqa: E402

FAILED: list[str] = []
ALLOWED = sorted({(t.get("function") or t).get("name") for t in opencode_tools()})
REAL_LOCAL = ("/home/user/.local/share/polymas-openai/fixtures/"
              "proto_truncated_answer.json")


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print("OK   " + name)
    else:
        print("FAIL " + name + "  " + detail)
        FAILED.append(name)


def parse(text: str):
    diag: dict = {}
    kind, val = A.parse_agent_reply_safe(text, ALLOWED, diag)
    return kind, val, diag


def main() -> int:
    print("=" * 66)
    print("协议失败自检（工具调用未派发）")
    print("=" * 66)

    fx_path = os.path.join(REPO, "tools", "fixtures", "proto_truncated_answer.json")
    with open(fx_path, encoding="utf-8") as f:
        cases = json.load(f)["cases"]

    # ── 1. 被截断的调用：拦截 + 明确说明（**不派发半截命令**）──
    print("\n[1] 答复在 JSON 中途被截断")
    kind, val, diag = parse(cases["truncated"])
    check("不派发（kind=text，不是 calls）", kind == "text", str(kind))
    check("诊断标出 truncated", diag.get("truncated") is True, str(diag))
    check("诊断给出形状 truncated_json",
          diag.get("proto_shape") == "truncated_json", str(diag))
    check("诊断记下上游想调的工具", diag.get("tool_names") == ["shell"], str(diag))
    check("回吐里说明了「拆短重试」", "拆成几次较短的调用" in val, repr(val[-160:]))
    check("回吐里说了不执行半截命令", "不执行半截命令" in val, repr(val[-160:]))
    check("上游的散文被保留（不是只剩一句提示）",
          "开始执行" in val and len(val) > 80, repr(val[:120]))

    # ⭐⭐ **负向对照**：旧行为会把**半截命令**派发出去（危险）
    #    ⇒ 现在的判据必须有鉴别力：明确断言「没有派发」
    check("负向对照：没有 tool_calls 被产出",
          not isinstance(val, list) and kind != "calls", str(kind))

    # ── 2. 工具名不认识 ──
    print("\n[2] 上游用了白名单外的工具名")
    kind, val, diag = parse(cases["bad_tool_name"])
    check("不派发", kind == "text", str(kind))
    check("诊断形状 = name_rejected",
          diag.get("proto_shape") == "name_rejected", str(diag))
    check("诊断记下了上游用的名字",
          "bash" in (diag.get("tool_names") or []), str(diag))
    check("诊断记下 JSON 顶层键",
          "action" in (diag.get("json_keys") or []), str(diag))
    check("回吐里有「未派发」说明", "未派发" in val, repr(val[-160:]))

    # ── 3. 正文有假候选（rows[0]）时，真正的 JSON 不能被抢 ──
    print("\n[3] 假候选不能抢占真调用")
    kind, val, diag = parse(cases["decoy_then_real"])
    check("假候选场景下诊断到名字",
          diag.get("proto_shape") in ("name_rejected", "no_call", "no_candidate"),
          str(diag))

    # ── 4. 正常调用不受影响 ──
    print("\n[4] 正常调用照旧派发")
    good = json.dumps({"action": "tool_call", "tool": "shell",
                       "arguments": {"command": "ls -la"}}, ensure_ascii=False)
    kind, val, diag = parse(good)
    check("正常调用 ⇒ calls", kind == "calls", str(kind) + " " + str(diag))
    check("工具名正确", val and val[0][0] == "shell", str(val))
    check("没有多余标记", "__truncated__" not in (val[0][1] if val else ""), str(val))

    # ── 5. 正常 final 答复**不该**被当成故障 ──
    print("\n[5] 正常 final 答复不该报警")
    fin = json.dumps({"action": "final", "content": "搞定了"}, ensure_ascii=False)
    kind, val, diag = parse(fin)
    check("final ⇒ 纯文本", kind == "text", str(kind))
    check("final ⇒ 没有故障标记",
          not diag.get("proto_broken"), str(diag))
    check("final ⇒ 没有「未派发」提示", "未派发" not in val, repr(val))

    # ── 6. 真样本（本地留存；没留就跳过）──
    print("\n[6] 真实上游答复（本地留存）")
    if os.path.exists(REAL_LOCAL):
        with open(REAL_LOCAL, encoding="utf-8") as f:
            real = json.load(f)["text"]
        kind, val, diag = parse(real)
        check("真样本：判为截断", diag.get("truncated") is True, str(diag))
        check("真样本：形状 truncated_json",
              diag.get("proto_shape") == "truncated_json", str(diag))
        check("真样本：工具名 = shell",
              diag.get("tool_names") == ["shell"], str(diag))
        check("真样本：不派发", kind == "text", str(kind))
        check("真样本：给出拆短建议",
              "拆成几次较短的调用" in val, repr(val[-160:]))
    else:
        print("（本地没有真样本 ⇒ 跳过）")

    print()
    if FAILED:
        print("❌ " + str(len(FAILED)) + " 项失败：" + str(FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
