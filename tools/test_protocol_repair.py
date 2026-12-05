#!/usr/bin/env python3
"""协议修复判据：漏转义 + 标签式（2026-12-05 生产实测的两个真 bug）。

纪律①：期望值全部**硬编码**在本文件里，不从被测模块取常量。
纪律⑧：写完必须做变异测试（tools/mut_repair.py）——改坏被测对象判据必须红。
"""
import io, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_agent as A

HERE = os.path.dirname(os.path.abspath(__file__))
FD = os.path.join(HERE, "fixtures")

# ── 硬编码：opencode 真实工具清单（2026-12-05 生产 trace 里看到的 13 个）──
ALLOWED = ["edit", "glob", "grep", "question", "read", "shell", "skill",
           "subagent", "todowrite", "webfetch", "websearch", "write", "execute"]

# ── 硬编码期望 ──
WANT_BADQ_TOOL = "shell"
WANT_BADQ_SED = "sed " + chr(34) + "s|$P|.|" + chr(34)
WANT_XML_TOOL = "write"
WANT_XML_PATH = "/home/user/cxr_experiment_archive/national_final/decide_1206/judge.py"
WANT_XML_FRAG = "COST_REDLINE"

Q = chr(34)
LT = chr(60)
GT = chr(62)
BS = chr(92)

results = []


def check(ok, label):
    results.append((bool(ok), label))
    print(("  PASS  " if ok else "  FAIL  ") + label)


def read_fix(name):
    return io.open(os.path.join(FD, name), encoding="utf-8").read()


print("== R1 漏转义真实样本（2026-12-05 20:24:36 生产）==")
d = {}
kind, val = A.parse_agent_reply_safe(read_fix("bad_2024_36.txt"), ALLOWED, d)
check(kind == "calls", "R1.1 救回成 calls（线上这条 tool_calls=0）")
if kind == "calls":
    _name, _args = val[0]
    check(_name == WANT_BADQ_TOOL, "R1.2 工具名 = shell")
    _obj = json.loads(_args)
    _cmd = _obj.get("command") or ""
    check(WANT_BADQ_SED in _cmd, "R1.3 修复后 shell 命令里 sed 的引号完整")
    check("head -34" in _cmd, "R1.4 命令尾巴没被吃掉（不是半截命令）")
    check(d.get("repaired") == "bare_quote", "R1.5 diag 记 repaired=bare_quote")
    check(d.get("proto_broken") is True, "R1.6 diag 仍记 proto_broken（可观测）")
else:
    for _lb in ("R1.2 工具名 = shell", "R1.3 修复后 sed 引号完整",
                "R1.4 命令尾巴没被吃掉", "R1.5 diag repaired", "R1.6 diag proto_broken"):
        check(False, _lb + "（没救回，无法验）")

print("== R2 标签式真实样本（2026-12-05 20:14:04 生产）==")
d = {}
kind, val = A.parse_agent_reply_safe(read_fix("bad_2014_04_xml.txt"), ALLOWED, d)
check(kind == "calls", "R2.1 标签式救回成 calls（线上这条 tool_calls=0）")
if kind == "calls":
    _name, _args = val[0]
    check(_name == WANT_XML_TOOL, "R2.2 工具名 = write")
    _obj = json.loads(_args)
    check(_obj.get("path") == WANT_XML_PATH, "R2.3 path 与真样本一致")
    check(WANT_XML_FRAG in (_obj.get("content") or ""), "R2.4 content 里含 COST_REDLINE")
    check(d.get("repaired") == "xml_tags", "R2.5 diag 记 repaired=xml_tags")
else:
    for _lb in ("R2.2 工具名 = write", "R2.3 path 一致", "R2.4 content 含 COST_REDLINE",
                "R2.5 diag repaired"):
        check(False, _lb + "（没救回，无法验）")

print("== R3 合法调用行为不变（不许回归）==")
good = json.dumps({"action": "tool_call", "tool": "shell",
                   "arguments": {"command": "echo hi"}})
d = {}
kind, val = A.parse_agent_reply_safe(good, ALLOWED, d)
check(kind == "calls" and val[0][0] == "shell", "R3.1 合法调用仍正常派发")
check(d.get("repaired") is None, "R3.2 合法调用不被标记 repaired")

print("== R4 纯散文不许误伤 ==")
prose = "今天把模型跑完了，结论是排队要两小时。"
d = {}
kind, val = A.parse_agent_reply_safe(prose, ALLOWED, d)
check(kind == "text" and val == prose, "R4.1 纯散文原样返回")
check(not d.get("proto_broken"), "R4.2 纯散文不记 proto_broken")
check(d.get("repaired") is None, "R4.3 纯散文不记 repaired")

print("== R5 白名单外的标签式不救（宁丢不乱派发）==")
xml_bad = (LT + "tool_call" + GT + LT + "function=rmrf" + GT
           + LT + "parameter=path" + GT + "/tmp/x" + LT + "/parameter" + GT
           + LT + "/function" + GT + LT + "/tool_call" + GT)
d = {}
kind, val = A.parse_agent_reply_safe(xml_bad, ALLOWED, d)
check(kind == "text", "R5.1 白名单外工具名不救回")

print("== R6 没有 parameter 的标签式不救 ==")
xml_nop = (LT + "tool_call" + GT + LT + "function=write" + GT
           + LT + "/function" + GT + LT + "/tool_call" + GT)
d = {}
kind, val = A.parse_agent_reply_safe(xml_nop, ALLOWED, d)
check(kind == "text", "R6.1 空参数标签式不救回")

print("== R7 散文里的标签字样不误救 ==")
prose2 = "你也可以写成 " + LT + "function=write" + GT + " 这种标签，这里只是举例。"
d = {}
kind, val = A.parse_agent_reply_safe(prose2, ALLOWED, d)
check(kind == "text", "R7.1 举例用的标签不误救")

print("== R8 不许静默：认不出的调用必须明说未派发（2026-12-03 既有设计）==")
bad_name = json.dumps({"action": "tool_call", "tool": "rmrf",
                       "arguments": {"path": "/tmp/x"}})
d = {}
kind, val = A.parse_agent_reply_safe(bad_name, ALLOWED, d)
check(kind == "text", "R8.1 认不出的调用仍按 text 返回")
check("未派发" in (val or ""), "R8.2 正文里明说未派发（不伪装成功、不静默）")
check(d.get("stripped") is True, "R8.3 diag 记 stripped（日志可查）")
check(d.get("proto_broken") is True, "R8.4 diag 记 proto_broken（可观测）")

print("== R9 修复器不许改坏合法 JSON ==")
s1 = json.dumps({"a": "he said hi", "b": ["x", "y"], "c": {"d": "e"}})
fixed1 = A._repair_bare_quotes(s1)
check(fixed1 == s1, "R9.1 合法 JSON 原样不动")
check(json.loads(fixed1) == json.loads(s1), "R9.2 仍可解析且等价")
s2 = "{" + Q + "a" + Q + ": " + Q + "x" + Q + ", " + Q + "b" + Q + ": 1}"
check(A._repair_bare_quotes(s2) == s2, "R9.3 结构位置的引号不动")
s3 = "{" + Q + "a" + Q + ": " + Q + "x" + Q + "}"
check(A._repair_bare_quotes(s3) == s3, "R9.4 结尾引号不动")

print("== R10 标签式解析器不乱吃 ==")
check(A._extract_xml_calls("", ALLOWED) == [], "R10.1 空串返回空")
check(A._extract_xml_calls("no tags here", ALLOWED) == [], "R10.2 无标签返回空")

bad = [lb for ok, lb in results if not ok]
print()
print("共 %d 项，通过 %d，失败 %d" % (len(results), len(results) - len(bad), len(bad)))
if bad:
    print("失败项:")
    for lb in bad:
        print("  -", lb)
    sys.exit(1)
print("全部通过")