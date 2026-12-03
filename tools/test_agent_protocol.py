#!/usr/bin/env python3
"""test_agent_protocol.py —— agent 协议层的**离线**单测。

⭐ 为什么要单独测：
   agent 协议是「提示词 + 宽松 JSON 解析 + 白名单消歧」三件套，
   每一件都有**反例**（上游吐错形状 ⇒ 客户端拿到不存在的工具 ⇒ 循环断）。
   ⇒ 这里逐条钉死**正例与负例**，坏样本必须被抓出来。

用例来源：
  · **照搬 aixueban-openai** 的协议用例（它在真实客户端上踩过的坑）；
  · **polymas 特有**：答案尾巴「（AI生成）」、`arguments` 里的裸换行。

跑法：
    python3 tools/test_agent_protocol.py
"""
from __future__ import annotations

import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_agent as A  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


TOOLS = [
    {"type": "function", "function": {
        "name": "read_file",
        "description": "读文件内容",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"}},
                       "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "write_file",
        "description": "把内容写进文件",
        "parameters": {"type": "object",
                       "properties": {"path": {"type": "string"},
                                      "content": {"type": "string"}},
                       "required": ["path", "content"]}}},
]
ALLOWED = A.declared_tool_names(TOOLS)


def main() -> int:
    print("=" * 64)
    print("agent 协议层单测")
    print("=" * 64)

    # ── ① 解析：各种调用形状 ────────────────────────────────────────
    print("\n[1] 调用形状解析（正例）")
    pos = [
        ("标准形状",
         '{"action":"tool_call","tool":"read_file","arguments":{"path":"/a"}}',
         "read_file"),
        ("工具名在 action 里（上游另一种形状）",
         '{"action":"write_file","arguments":{"path":"/a"}}',
         "write_file"),
        ("OpenAI 标准 tool_calls 形状",
         '{"tool_calls":[{"function":{"name":"read_file","arguments":{"path":"/a"}}}]}',
         "read_file"),
        ("套在 final 的 content 里（上游 21% 会这么干）",
         '{"action":"final","content":"{\\"action\\":\\"tool_call\\",'
         '\\"tool\\":\\"read_file\\",\\"arguments\\":{\\"path\\":\\"/a\\"}}"}',
         "read_file"),
        ("⭐ polymas 特有：答案带「（AI生成）」尾巴",
         '{"action":"tool_call","tool":"read_file","arguments":{"path":"/a"}}'
         '<br/><span style="color: #C9CDD4;">（AI生成）</span>',
         "read_file"),
        ("⭐ arguments 里有裸换行（上游塞多行代码）",
         '{"action":"tool_call","tool":"write_file","arguments":{"content":"a\\nb"}}',
         "write_file"),
    ]
    for name, raw, want in pos:
        kind, val = A.parse_agent_reply(raw, ALLOWED)
        ok = kind == "calls" and any(n == want for n, _ in val)
        if not ok:
            check(name, False, f"得到 {kind}:{str(val)[:60]}")
        else:
            check(name, True)

    print("\n[2] 调用形状解析（负例：必须**不**当成调用）")
    neg = [
        ("最终答案里的 {\"name\":\"张三\"} 不是调用",
         '{"action":"final","content":"{\\"name\\":\\"张三\\"}"}'),
        ("白名单外的工具名 + 无显式 arguments",
         '{"action":"tool_call","tool":"rm_rf","arguments":{}}'),
        ("纯散文", "我没法直接读取你机器上的文件。"),
        ("平台占位文案", "你好！我是你的课程助教。"),
    ]
    for name, raw in neg:
        kind, val = A.parse_agent_reply(raw, ALLOWED)
        ok = kind == "text"
        if not ok:
            check(name, False, f"竟判成 calls: {str(val)[:60]}")
        else:
            check(name, True)

    # ── ③ 白名单消歧 ────────────────────────────────────────────────
    print("\n[3] 白名单消歧")
    raw = '{"action":"write_file","tool":"utils.py","arguments":{"path":"utils.py"}}'
    kind, val = A.parse_agent_reply(raw, ALLOWED)
    check("上游把路径塞进 tool ⇒ 用 action 里的真工具名",
          kind == "calls" and val[0][0] == "write_file",
          f"{kind}:{str(val)[:50]}")

    raw2 = '{"action":"tool_call","tool":"not_declared","arguments":{"x":1}}'
    kind2, val2 = A.parse_agent_reply(raw2, ALLOWED)
    check("白名单没命中且 tool 位置 ⇒ 不认",
          kind2 == "text", f"{kind2}:{str(val2)[:50]}")

    kind3, val3 = A.parse_agent_reply(
        '{"action":"write_file","arguments":{"path":"/a"}}', ALLOWED)
    check("白名单没命中但 action 位置 + 显式 arguments ⇒ 认",
          kind3 == "calls" and val3[0][0] == "write_file",
          f"{kind3}:{str(val3)[:50]}")

    kind4, val4 = A.parse_agent_reply(
        '{"action":"final","content":"hi"}', [])
    check("白名单为空 ⇒ 只认协议位置（final 不算调用）",
          kind4 == "text", f"{kind4}:{str(val4)[:50]}")

    # ── ④ 工具清单渲染 ──────────────────────────────────────────────
    print("\n[4] 工具清单渲染")
    ins = A.tool_instructions(TOOLS)
    check("含工具名 read_file", "read_file" in ins)
    check("含工具名 write_file", "write_file" in ins)
    check("含描述", "读文件内容" in ins)
    check("含参数 schema", '"required"' in ins)
    check("含输出格式样例", '"action": "tool_call"' in ins)
    check("含 action=final 样例", '"action": "final"' in ins)
    check("含「直接输出 JSON」要求", "直接输出 JSON" in ins)
    check("空清单 ⇒ 空串", A.tool_instructions([]) == "")

    # ── ⑤ 对话记录拼装（顺序是实测出来的） ─────────────────────────
    print("\n[5] 对话记录拼装")
    # ⚠️ agent 循环的真实形状：user → assistant(tool_calls) → tool → 再问
    msgs = [
        {"role": "user", "content": "帮我看看这个文件"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "read_file",
                                      "arguments": "{\"path\":\"/a\"}"}}]},
        {"role": "tool", "content": "文件内容是 hello"},
    ]
    q = A.build_agent_question(msgs, TOOLS, "帮我看看这个文件")
    check("含对话记录块", "<对话记录>" in q and "</对话记录>" in q)
    check("含助手上一步调了什么", "调用工具 read_file" in q)
    check("含工具结果", "文件内容是 hello" in q)
    check("任务在前、规格在后 ⇒ 任务位置 < 输出格式位置",
          q.index("当前任务：") < q.index("## 输出格式"))
    check("含工具清单", "可用工具：" in q)
    check("含「判断够不够」续跑指令", "够不够完成任务" in q)

    q2 = A.build_agent_question(
        [{"role": "user", "content": "读 /a"}], TOOLS, "读 /a")
    check("单轮：没有对话记录块", "<对话记录>" not in q2)
    # ⚠️⚠️ **首轮绝不能**出现「直接给出最终回答（action=final）」
    #   （2026-12-01 实测踩到：放错位置 ⇒ 等于叫模型别调工具
    #    ⇒ 上游 100% 回 action=final ⇒ agent 循环起不来）
    check("首轮**不含**「直接给出最终回答」",
          "直接给出最终回答" not in q2)
    check("首轮**不含**「判断够不够」", "够不够完成任务" not in q2)
    check("首轮含工具清单", "可用工具：" in q2)

    # 回灌那一轮才允许「判断够不够」
    q2b = A.build_agent_question(
        [{"role": "user", "content": "读 /a"},
         {"role": "assistant", "content": "", "tool_calls": []},
         {"role": "tool", "content": "结果"}],
        TOOLS, "读 /a")
    check("回灌轮：含「判断够不够」", "够不够完成任务" in q2b)

    # ⭐ 本轮任务**不能**在对话记录里重复出现
    q3 = A.build_agent_question(
        [{"role": "user", "content": "读 /a"},
         {"role": "assistant", "content": "", "tool_calls": []},
         {"role": "tool", "content": "结果"}],
        TOOLS, "读 /a")
    check("任务不在对话记录里重复", q3.count("读 /a") == 1,
          f"出现 {q3.count('读 /a')} 次")

    # ── ⑥ system 消息默认不转发（aixueban 实测：转发 ⇒ persona 接管 0/5）──
    print("\n[6] system 消息处理")
    sm = [{"role": "system", "content": "你是编程助手，只用工具工作"},
          {"role": "user", "content": "读 /a"}]
    qa = A.build_agent_question(sm, TOOLS, "读 /a")
    check("默认**不透传** system", "你是编程助手" not in qa)
    qb = A.build_agent_question(sm, TOOLS, "读 /a", forward_system=True)
    check("开关打开时透传 system", "你是编程助手" in qb)

    # ── ⑦ tool_calls 形状 ───────────────────────────────────────────
    print("\n[7] tool_calls 形状")
    calls = [("read_file", '{"path":"/a"}')]
    tc = A.tool_calls_of(calls, "call")
    check("是 list", isinstance(tc, list) and len(tc) == 1)
    check("有 id", isinstance(tc[0].get("id"), str) and tc[0]["id"])
    check("type=function", tc[0].get("type") == "function")
    check("function.name", tc[0]["function"]["name"] == "read_file")
    check("function.arguments 是字符串", isinstance(tc[0]["function"]["arguments"], str))

    n1 = A.normalize_tool_calls([{"function": {"name": "x", "arguments": {"a": 1}}}])
    check("normalize：参数是 dict ⇒ 转成字符串",
          n1[0]["function"]["arguments"] == '{"a": 1}',
          n1[0]["function"]["arguments"])
    n2 = A.normalize_tool_calls([{"name": "y", "arguments": "{}"}])
    check("normalize：容忍扁平形状", n2 and n2[0]["function"]["name"] == "y")
    n3 = A.normalize_tool_calls([{"function": {"arguments": "{}"}}])
    check("normalize：没有名字 ⇒ 丢弃", n3 == [])
    n4 = A.normalize_tool_calls("not a list")
    check("normalize：非 list ⇒ 空", n4 == [])

    # ── ⑧ 宽松 JSON 抽取 ────────────────────────────────────────────
    print("\n[8] 宽松 JSON 抽取")
    check("代码围栏", A.extract_json("```json\n{\"a\":1}\n```") == {"a": 1})
    check("前后有说明文字", A.extract_json("好的：{\"a\":1} 完毕") == {"a": 1})
    check("裸换行在字符串里", A.extract_json('{"a":"x\ny"}') == {"a": "x\ny"})
    check("没有 JSON ⇒ None", A.extract_json("就是一段散文") is None)
    got = A.extract_json('{"action":"tool_call","tool":"t","arguments":{}}'
                         '<br/><span>（AI生成）</span>')
    check("polymas 尾巴不影响抽取", isinstance(got, dict) and got.get("tool") == "t")

    # ── ⑨ 工具清单压缩（2026-12-01 加）──────────────────────────────
    # ⭐ 起因：opencode 真发来 12 个工具、每个带**完整 JSON schema**
    #   ⇒ 旧渲染清单 7059 字；aixueban 同向实测：清单越长照做率越低
    #   （1818 字 10/10 vs 4178 字 2/10）⇒ 必须压。
    print("\n[9] 工具清单压缩")
    schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path to the file"},
            "content": {"type": "string", "description": "Content to write"},
            "tags": {"type": "array", "items": {"type": "string"},
                     "description": "Tag list"},
            "mode": {"enum": ["a", "b"], "description": "Mode"},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    }
    cp = A.compact_params(schema)
    check("保留参数名", '"path"' in cp and '"content"' in cp, cp)
    check("保留类型", '"path":"string"' in cp, cp)
    check("保留 required", '"required":["path","content"]' in cp, cp)
    check("数组类型带元素类型", '"tags":"array<string>"' in cp, cp)
    check("enum 归一成 enum", '"mode":"enum"' in cp, cp)
    # ⭐⭐ **负向对照**：schema 内的 description **必须被丢掉**
    #    （不丢 ⇒ 清单 7059 字 ⇒ 照做率掉进危险区）
    check("丢掉 schema 内的 description",
          "Path to the file" not in cp and "Content to write" not in cp, cp)
    check("丢掉 additionalProperties", "additionalProperties" not in cp, cp)
    check("非 dict ⇒ 空串", A.compact_params("x") == "")
    check("没有 properties ⇒ 空串", A.compact_params({"type": "object"}) == "")
    check("properties 不是 dict ⇒ 空串",
          A.compact_params({"properties": "x"}) == "")

    # 超长描述必须被截断
    long_tool = [{"type": "function", "function": {
        "name": "t", "description": "描" * 500,
        "parameters": {"type": "object", "properties": {"a": {"type": "string"}}}}}]
    ins_long = A.tool_instructions(long_tool)
    check("超长描述被截断", "描" * (A.MAX_DESC_CHARS + 1) not in ins_long)
    check("截断后仍含工具名", "- t:" in ins_long)

    # ⭐⭐⭐ **清单长度上限**（用 opencode 的**真实**载荷）
    try:
        sys.path.insert(0, os.path.join(REPO, "tools"))
        from fixtures.tool_manifests import opencode_tools, manifest_stats
        st = manifest_stats(opencode_tools())
        check("opencode 真实 12 工具 ⇒ 渲染后 ≤ 3000 字",
              st["listing"] <= 3000, f'实测 {st["listing"]} 字（原始 {st["raw"]}）')
        check("压缩比 ≥ 60%（相对旧渲染 7059 字）",
              st["listing"] <= 7059 * 0.4,
              f'实测 {st["listing"]} 字')
    except Exception as e:  # noqa: BLE001
        check("opencode 真实载荷 fixture 可用", False, f"{type(e).__name__}: {e}")

    # ── ⑩ 「什么时候必须调工具」规则（2026-12-01 晚加，A/B 验证过）──
    # ⭐ 起因（trace 抓到的上游原文）：
    #   {"action":"final","content":"…需要进一步查看该目录下的文件结构或相关说明文档…"}
    #   ⇒ 上游**明说该去看**，却选了 final ⇒ 协议里缺「我需要去看」这个动作。
    print("\n[10] 「什么时候必须调工具」规则")
    import os as _os
    old_env = _os.environ.get("POLYMAS_AGENT_TOOL_HINT")
    try:
        _os.environ.pop("POLYMAS_AGENT_TOOL_HINT", None)
        on = A.tool_instructions(TOOLS)
        _os.environ["POLYMAS_AGENT_TOOL_HINT"] = "0"
        off = A.tool_instructions(TOOLS)
        _os.environ["POLYMAS_AGENT_TOOL_HINT"] = "1"
        on2 = A.tool_instructions(TOOLS)
    finally:
        if old_env is None:
            _os.environ.pop("POLYMAS_AGENT_TOOL_HINT", None)
        else:
            _os.environ["POLYMAS_AGENT_TOOL_HINT"] = old_env

    check("默认**开启**（含「什么时候必须调工具」）",
          "什么时候必须调工具" in on)
    check("开关设 0 ⇒ 关掉", "什么时候必须调工具" not in off)
    check("开关设 1 ⇒ 开启", "什么时候必须调工具" in on2)
    check("关掉后更短", len(off) < len(on), f"{len(off)} < {len(on)}")
    check("规则点名「路径/目录/文件名」",
          "路径" in on and "目录" in on and "文件名" in on)
    # ⭐ **负向对照**：必须点名禁止「无法判断」这类文案
    #    （上游原话就是「无法判断 / 需要进一步查看」⇒ 不点名禁不掉）
    check("禁止「无法判断」这类收尾文案",
          "无法判断" in on and "信息不足" in on and "需要进一步查看" in on)
    check("规则要求这种情况先 action=tool_call",
          "action=tool_call" in on and "不许" in on)
    # ⭐ 规则**不能**破坏「首轮不给 action=final 诱导」那条约束
    q_hint = A.build_agent_question([{"role": "user", "content": "读 /a"}],
                                     TOOLS, "读 /a")
    check("首轮仍不含「直接给出最终回答」",
          "直接给出最终回答" not in q_hint)

    # ── ⑪ 非法转义（2026-12-01 晚抓到的第二个真 bug）───────────────
    # ⭐⭐⭐ **实测原文**（上游吐的 grep 正则里带「反斜杠+单引号」）：
    #   json.loads 报 `Invalid escape` ⇒ **整条工具调用被丢掉**
    #   ⇒ 客户端收到的是一段裸 JSON 字符串，而不是 tool_calls。
    print("\n[11] 非法转义（Invalid escape）")
    BAD_ESC = r'''{"action": "tool_call", "tool": "grep", "arguments": {"pattern": "password|passwd|pwd|\"[^\"]{4,}\"|\'[^\']{4,}\'", "path": ".", "include": "", "literal": false, "limit": 1000}}'''
    # ① 严格 json.loads 确实会失败（⇒ 这不是「本来就能解析」）
    import json as _json
    strict_ok = True
    try:
        _json.loads(BAD_ESC)
    except Exception:
        strict_ok = False
    check("严格 json.loads 确实失败（样本有效）", not strict_ok)
    # ② 但我们的抽取器能救回来
    got = A.extract_json(BAD_ESC)
    check("extract_json 救回来了", isinstance(got, dict), str(got)[:80])
    check("工具名对", got and got.get("tool") == "grep")
    check("参数能再解析成合法 JSON",
          got and isinstance(got.get("arguments"), dict))
    check("单引号保留下来了（模型本意就是要单引号）",
          got and "'" in got["arguments"].get("pattern", ""),
          got["arguments"].get("pattern", "")[:60] if got else "")
    # ③ 整条链路：parse_agent_reply 要认成调用
    k2, v2 = A.parse_agent_reply(BAD_ESC, ["read", "grep", "shell"])
    check("parse_agent_reply 认成 tool_call",
          k2 == "calls" and v2 and v2[0][0] == "grep", f"{k2}:{str(v2)[:60]}")
    # ④ tool_calls 形状完整
    tc2 = A.tool_calls_of(v2, "s")
    check("翻成标准 tool_calls",
          tc2 and tc2[0]["type"] == "function"
          and tc2[0]["function"]["name"] == "grep")
    check("arguments 是字符串且能被客户端再解析",
          tc2 and isinstance(tc2[0]["function"]["arguments"], str)
          and isinstance(_json.loads(tc2[0]["function"]["arguments"]), dict))
    # ⭐ 负向对照：**合法** JSON 不能被"修"坏
    GOOD = '{"action":"final","content":"他说 \\"你好\\""}'
    check("合法 JSON 不受影响",
          A.extract_json(GOOD) == {"action": "final", "content": '他说 "你好"'},
          str(A.extract_json(GOOD)))
    check("结构完好（键值对不受影响）",
          A.extract_json('{"a": 1, "b": "x"}') == {"a": 1, "b": "x"})
    # ⭐ 老 bug（裸换行）不能被新修复顶掉
    check("裸换行仍能修（老 bug 没回归）",
          A.extract_json('{"action":"tool_call","tool":"execute",'
                         '"arguments":{"code":"a\nb"}}') is not None)

    # ── ⑫ 额外提示词钩子（`POLYMAS_AGENT_EXTRA_PROMPT`）──────────────
    # ⭐ 用途：让「改提示词能不能提升 X」这类假设**能用同一套 A/B 装置**测
    #   （装置通用 ⇒ 不用每次重写探针）。默认空 ⇒ 生产行为不变。
    print("\n[12] 额外提示词钩子")
    old_extra = _os.environ.get("POLYMAS_AGENT_EXTRA_PROMPT")
    try:
        _os.environ.pop("POLYMAS_AGENT_EXTRA_PROMPT", None)
        base_ins = A.tool_instructions(TOOLS)
        _os.environ["POLYMAS_AGENT_EXTRA_PROMPT"] = "XYZ 你要亲自发出调用"
        ext_ins = A.tool_instructions(TOOLS)
    finally:
        if old_extra is None:
            _os.environ.pop("POLYMAS_AGENT_EXTRA_PROMPT", None)
        else:
            _os.environ["POLYMAS_AGENT_EXTRA_PROMPT"] = old_extra

    check("默认**不含**额外提示", "XYZ" not in base_ins)
    check("设了就有", "XYZ" in ext_ins)
    check("额外段在「## 输出格式」**之前**（格式规格必须留在最后）",
          ext_ins.index("XYZ") < ext_ins.index("## 输出格式"))
    check("格式规格仍在末尾",
          ext_ins.rstrip().endswith("emoji。"), repr(ext_ins[-30:]))
    check("变长了", len(ext_ins) > len(base_ins),
          f"{len(base_ins)} → {len(ext_ins)}")

    print("\n" + "=" * 64)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
