#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_param_enum.py —— **工具参数 enum 合法取值不许被压缩掉**（2026-12-04）。

⭐⭐⭐ 起因（生产实测，18:47 真实请求）：
   opencode 的 `todowrite` 的 `status` 是
     {"type":"string","enum":["pending","in_progress","completed","cancelled"]}
   而 `_prop_type` **先返回 type** ⇒ `enum` 分支永远轮不到
   ⇒ 上游只看到 `status:string` ⇒ **不知道只能填哪 4 个值**
   ⇒ 可能填 `doing` / `done` / 中文 ⇒ 清单状态错乱或被 opencode 拒收。

⭐ 判据打在「**上游真正看到的清单**」上（`tool_instructions` 的输出），
   不是只断言某个内部函数的返回值。

⭐ 全离线：**不触网**（不产生任何上游会话）。
"""
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_agent as A  # noqa: E402

FAILED: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  PASS  " if cond else "  FAIL  ") + name
          + (("  | " + str(detail)[:260]) if (detail and not cond) else ""))
    if not cond:
        FAILED.append(name)


STATUS = ["pending", "in_progress", "completed", "cancelled"]

TODO_SCHEMA = {
    "type": "object",
    "properties": {
        "todos": {
            "type": "array",
            "description": "The updated todo list",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string",
                                "description": "Brief description of the task"},
                    "status": {"type": "string", "enum": list(STATUS),
                               "description": "Current status of the task: "
                                              "pending, in_progress, completed, cancelled"},
                },
                "required": ["content", "status"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["todos"],
    "additionalProperties": False,
}

TODO_TOOL = [{"type": "function", "function": {
    "name": "todowrite",
    "description": "Create and update a todo list for the current session.",
    "parameters": TODO_SCHEMA,
}}]


def main() -> int:
    print("[1] 有 type 的 enum ⇒ 取值必须可见")
    t = A._prop_type({"type": "string", "enum": list(STATUS)})
    check("4 个取值全在", all(v in t for v in STATUS), t)
    check("仍保留类型 string", t.startswith("string"), t)

    print("\n[2] 嵌套 array<object> 里的 enum（todowrite 真形状）")
    cp = A.compact_params(TODO_SCHEMA)
    check("compact_params 带 4 个取值", all(v in cp for v in STATUS), cp)
    check("status 仍是 string 且带取值", "status:string<" in cp, cp)
    check("子字段名没被吃掉", "content:string" in cp, cp)
    check("嵌套必填仍在", "content,status" in cp, cp)

    print("\n[3] 端到端：上游真正看到的工具清单")
    ins = A.tool_instructions(TODO_TOOL)
    line = [l for l in ins.splitlines() if l.startswith("- todowrite:")]
    check("清单里有 todowrite 这一行", len(line) == 1, ins[:200])
    if line:
        check("那一行带 4 个取值", all(v in line[0] for v in STATUS), line[0])

    print("\n[4] 没有 type 的 enum")
    t2 = A._prop_type({"enum": ["a", "b"]})
    check("取值可见", "a" in t2 and "b" in t2, t2)

    print("\n[5] 回归：没有 enum 的参数渲染不变")
    plain = {"type": "object", "properties": {
        "path": {"type": "string", "description": "Path to the file"}},
        "required": ["path"]}
    cpp = A.compact_params(plain)
    check("不带尖括号", "<" not in cpp, cpp)
    check("类型与语义锚点照旧", '"path":"string' in cpp and "Path to the file" in cpp, cpp)
    arr = A._prop_type({"type": "array", "items": {"type": "string"}})
    check("array<标量> 照旧", arr == "array<string>", arr)

    print("\n[6] 脏值必须回退（宁可不给取值，也不给错取值）")
    for bad in (["a|b"], ["a,b"], ["a<b"], ['a"b'], ["a\nb"], [""], ["x" * 41]):
        r = A._prop_type({"type": "string", "enum": bad})
        check("脏值 %r 不渲染取值" % (bad,), "<" not in r, r)

    print("\n[7] 取值过多 ⇒ 截断并标明还有多少")
    many = ["v%d" % i for i in range(12)]
    r = A._prop_type({"type": "string", "enum": many})
    check("前 8 个在", all(("v%d" % i) in r for i in range(8)), r)
    check("第 9 个不在", "v8" not in r, r)
    check("标明还有 4 个", "+4" in r, r)

    print("\n[8] 空 enum / 非字符串 enum")
    check("空 enum ⇒ 旧行为", A._prop_type({"type": "string", "enum": []}) == "string",
          A._prop_type({"type": "string", "enum": []}))
    r = A._prop_type({"type": "integer", "enum": [1, 2]})
    check("数字取值可见", "1" in r and "2" in r, r)

    print("\n[9] 长度护栏：新格式不能把参数撑到被截断")
    check("todowrite 参数 ≤ MAX_PARAMS_CHARS",
          len(cp) <= A.MAX_PARAMS_CHARS, "%d > %d" % (len(cp), A.MAX_PARAMS_CHARS))

    print("\n[10] 判据自检（负向对照）：复刻旧 bug ⇒ 上面的判据必须不通过")
    def _old_render(schema):
        props = schema.get("properties") or {}
        out = {}
        for k, v in props.items():
            if isinstance(v, dict) and v.get("type") == "array":
                it = v.get("items") or {}
                sub = it.get("properties") or {}
                inner = ",".join("%s:%s" % (kk, (vv or {}).get("type") or "any")
                                 for kk, vv in sub.items())
                req = it.get("required") or []
                if req:
                    inner += "|" + ",".join(req)
                out[k] = "array<{" + inner + "}>"
            else:
                out[k] = (v or {}).get("type") or "any"
        return out
    old = _old_render(TODO_SCHEMA)
    old_s = str(old)
    check("旧渲染确实丢了取值（证明判据有鉴别力）",
          not any(v in old_s for v in STATUS), old_s)

    print()
    if FAILED:
        print("❌ 失败 %d 项：%s" % (len(FAILED), FAILED))
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
