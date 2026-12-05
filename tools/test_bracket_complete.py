#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_bracket_complete.py —— 「只补右括号」候选补齐的离线自检（不触网）。

⭐ 为什么要有这条判据（2026-12-05 实测真样本）：
   上游吐 `{"action": "question", "arguments": {"questions": [...]}` —— **外层少一个 `}`**，
   尾巴还挂平台装饰 ⇒ 外层候选严格解析必失败，唯一能解的是内层 `{"questions": [...]}`
   （无协议字段）⇒ `no_candidate` ⇒ **整条工具调用被当文本丢回客户端**（10:11:06 那轮）。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①）。
   · 被测对象是**真实的** _complete_brackets / _candidates / parse_agent_reply_safe。
   · ⛔ **安全边界优先**：字符串没闭合（内容截断）**一律不补** ⇒ 绝不放出半截命令。

跑法：python3 tools/test_bracket_complete.py
"""
from __future__ import annotations

import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②

import polymas_agent as A  # noqa: E402

FAILED: list[str] = []
ENV = 'POLYMAS_BRACKET_COMPLETE'


def check(name, cond, detail=''):
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + str(detail)) if detail else ''))
    if not cond:
        FAILED.append(name)


def setenv(v):
    if v is None:
        os.environ.pop(ENV, None)
    else:
        os.environ[ENV] = v


# ── 硬编码的期望（纪律①）──────────────────────────────────────────────
DECO = '</br><span style="color: #C9CDD4;">（AI生成）</span>'
REAL = ('{"action": "question", "arguments": {"questions": [{"question": "要不要推一个新内核跑一次？", '
        '"header": "T4实测", "options": [{"label": "是", "description": "立即 push 并 run"}, '
        '{"label": "等概率落地", "description": "多等约 1 小时"}], "multiple": false}]}' + DECO)
ALLOWED = ['shell', 'read', 'write', 'edit', 'grep', 'glob', 'task',
           'webfetch', 'websearch', 'todowrite', 'question', 'skill',
           'subagent', 'execute']
REAL_TOOL = 'question'
REAL_HEADER = 'T4实测'
REAL_MULTIPLE = False
REAL_OPTION_COUNT = 2
GOOD_SHELL = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}}'
SHELL_MISSING = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}' + DECO
SHELL_ARGS = {'command': 'date'}
SHELL_TRUNC = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "rm -rf /'
TWO_MISSING = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"'
EXTRA = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}}}'
TRUNC_WITH_BRACE = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "rm -rf } /'
BALANCED_BRACE_IN_STR = '{"action": "final", "content": "花括号 } 在字符串里"}'


print('[1] _complete_brackets 单元：只补右括号，内容一个字不补')
setenv('1')
check('1.1 平衡的 JSON ⇒ None（没事可做）', A._complete_brackets(GOOD_SHELL) is None)
check('1.2 少一个 } ⇒ 补出来（尾巴装饰被切掉）',
      A._complete_brackets(SHELL_MISSING) == SHELL_MISSING[:-len(DECO)] + '}')
check('1.3 完全没有右括号 ⇒ None（保守：切不掉尾巴就不补）',
      A._complete_brackets(TWO_MISSING) is None)
check('1.4 多一个右括号 ⇒ None（不匹配就不管）', A._complete_brackets(EXTRA) is None)
check('1.5 字符串没闭合 ⇒ None（内容截断绝不补）', A._complete_brackets(SHELL_TRUNC) is None)
check('1.6 非 JSON 开头 ⇒ None', A._complete_brackets('随便一段话') is None)
check('1.7 空串 ⇒ None', A._complete_brackets('') is None)
check('1.8 混合括号缺两个 ⇒ 顺序必须对（] 在前 } 在后）',
      A._complete_brackets('{"a": [{"b": 1}') == '{"a": [{"b": 1}]}')
check('1.9 字符串没闭合但串里有右括号 ⇒ None（不能靠「没有右括号」蒙对）',
      A._complete_brackets(TRUNC_WITH_BRACE) is None, A._complete_brackets(TRUNC_WITH_BRACE))
check('1.10 字符串里的右括号不参与计数（已平衡 ⇒ None）',
      A._complete_brackets(BALANCED_BRACE_IN_STR) is None, A._complete_brackets(BALANCED_BRACE_IN_STR))

print()
print('[2] 缺省关：生产行为逐字不变')
setenv(None)
check('2.1 未设 ⇒ 开关关', A._bracket_complete_on() is False)
d = {}
r = A.parse_agent_reply_safe(REAL, ALLOWED, d)
check('2.2 未设 ⇒ 真实样本仍解析不出调用（现状）', r[0] == 'text', r[0])
check('2.3 未设 ⇒ diag 记 proto_broken', bool(d.get('proto_broken')) is True)
check('2.4 未设 ⇒ json_keys 是内层的 questions', d.get('json_keys') == ['questions'], d.get('json_keys'))
setenv('0')
check('2.5 =0 ⇒ 开关关', A._bracket_complete_on() is False)
setenv('zzz')
check('2.6 非法值 ⇒ 开关关', A._bracket_complete_on() is False)

print()
print('[3] 开关开：真实样本要能派发')
setenv('1')
d = {}
r = A.parse_agent_reply_safe(REAL, ALLOWED, d)
check('3.1 结果是 calls', r[0] == 'calls', r[0])
check('3.2 工具名是 question', bool(r[1]) and r[1][0][0] == REAL_TOOL,
      r[1][:1] if r[1] else None)
args = json.loads(r[1][0][1]) if r[1] else {}
check('3.3 参数里有 questions', 'questions' in args)
q0 = (args.get('questions') or [{}])[0]
check('3.4 header 逐字对', q0.get('header') == REAL_HEADER, q0.get('header'))
check('3.5 multiple 逐字对', q0.get('multiple') is REAL_MULTIPLE, q0.get('multiple'))
check('3.6 options 条数对', len(q0.get('options') or []) == REAL_OPTION_COUNT,
      len(q0.get('options') or []))
check('3.7 不再记 proto_broken', not d.get('proto_broken'), d.get('proto_broken'))

print()
print('[4] 开关开：安全边界（比功能重要）')
d = {}
r = A.parse_agent_reply_safe(SHELL_TRUNC, ALLOWED, d)
check('4.1 字符串截断 ⇒ 不派发', r[0] != 'calls', r[0])
check('4.2 字符串截断 ⇒ 记 proto_broken', bool(d.get('proto_broken')) is True)
d = {}
r = A.parse_agent_reply_safe(TRUNC_WITH_BRACE, ALLOWED, d)
check('4.4 字符串截断且串里含右括号 ⇒ 不派发', r[0] != 'calls', r[0])
d = {}
r = A.parse_agent_reply_safe(REAL, ['shell', 'read'], d)
check('4.3 已知边界：action 位置 + 显式 arguments ⇒ 白名单外也派发（既有规则，非本次引入）',
      r[0] == 'calls' and bool(r[1]) and r[1][0][0] == 'question', r)

print()
print('[5] 开关开：无回归')
d = {}
r = A.parse_agent_reply_safe(GOOD_SHELL, ALLOWED, d)
check('5.1 完整 JSON 仍正常派发', r[0] == 'calls' and bool(r[1]) and r[1][0][0] == 'shell', r)
check('5.2 参数逐字对', bool(r[1]) and json.loads(r[1][0][1]) == SHELL_ARGS,
      r[1][0][1] if r[1] else None)
d = {}
r = A.parse_agent_reply_safe(SHELL_MISSING, ALLOWED, d)
check('5.3 少一个 } 的 shell ⇒ 派发', r[0] == 'calls' and bool(r[1]) and r[1][0][0] == 'shell', r)
check('5.4 补齐后参数逐字对', bool(r[1]) and json.loads(r[1][0][1]) == SHELL_ARGS,
      r[1][0][1] if r[1] else None)
d = {}
r = A.parse_agent_reply_safe(TWO_MISSING, ALLOWED, d)
check('5.5 完全没有右括号 ⇒ 仍被既有截断保护拦截（安全默认，不在本次范围）',
      r[0] != 'calls', r[0])
setenv(None)
d = {}
r = A.parse_agent_reply_safe(GOOD_SHELL, ALLOWED, d)
check('5.6 关掉开关后完整 JSON 依旧正常', r[0] == 'calls' and bool(r[1]) and r[1][0][0] == 'shell', r)

print()
if FAILED:
    print('FAILED %d 项：' % len(FAILED))
    for n in FAILED:
        print('  - ' + n)
    sys.exit(1)
print('ALL OK')
