#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_bracket_e2e.py —— 「只补右括号」开关的**端到端**自检（打桩上游，不触网）。

⭐ 为什么要有这条（纪律⑤⑥）：
   单元判据只证明 _complete_brackets 对；**用户可见的结果**是
   「opencode 那一轮有没有拿到 tool_calls」。
   这里用**真 Handler + 真 HTTP 服务器**，只桩上游网络 ⇒
   判据打在客户端真正收到的 SSE/JSON 上。

⭐ 期望值全部硬编码在本文件里（纪律①）。
跑法：python3 tools/test_bracket_e2e.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []
ENV = 'POLYMAS_BRACKET_COMPLETE'

# ── 硬编码的期望（纪律①）──────────────────────────────────────────────
DECO = '</br><span style="color: #C9CDD4;">（AI生成）</span>'
REAL = ('{"action": "question", "arguments": {"questions": [{"question": "要不要推一个新内核跑一次？", '
        '"header": "T4实测", "options": [{"label": "是", "description": "立即 push 并 run"}, '
        '{"label": "等概率落地", "description": "多等约 1 小时"}], "multiple": false}]}' + DECO)
REAL_TOOL = 'question'
REAL_HEADER = 'T4实测'
REAL_OPTION_COUNT = 2
GOOD_SHELL = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "date"}}'
SHELL_ARGS = {'command': 'date'}
SHELL_TRUNC = '{"action": "tool_call", "tool": "shell", "arguments": {"command": "rm -rf } /'

TOOLS = [{'type': 'function', 'function': {
    'name': 'shell', 'description': '跑命令',
    'parameters': {'type': 'object', 'properties': {'command': {'type': 'string'}},
                   'required': ['command']}}},
    {'type': 'function', 'function': {
        'name': 'question', 'description': '问用户',
        'parameters': {'type': 'object', 'properties': {
            'questions': {'type': 'array', 'items': {'type': 'object'}}},
            'required': ['questions']}}}]

MSGS = [{'role': 'user', 'content': '继续把内核推上去'}]


def check(name, cond, detail=''):
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + str(detail)) if detail else ''))
    if not cond:
        FAILED.append(name)


def setenv(v):
    if v is None:
        os.environ.pop(ENV, None)
    else:
        os.environ[ENV] = v


class FakeUp:
    def __init__(self, events):
        self._events = events
        self.cfg = types.SimpleNamespace(user_nid='u1')

    def _take_clean_time(self):
        return ''

    def _build_chat_body(self, app_code, question, model, clean_time=''):
        return P.Upstream._build_chat_body(self, app_code, question, model, clean_time)

    def _chat_events(self, body, timeout=None):
        for kind, text in self._events:
            yield (kind, text)

    def chat(self, app_code, question, model, timeout=None):
        ans = ''.join(t for k, t in self._events if k == 'answer')
        return (ans, '', '')


class E2EGW(P.Gateway):
    def __init__(self, events):
        self.cfg = P.Config()
        self.cfg.api_key = ''
        self.up = FakeUp(events)

    def resolve(self, course):
        return {'kind': 'course', 'courseId': '1',
                'courseName': '网络空间安全导论', 'botNid': '1',
                'conversationId': '1', 'appCode': 'app'}

    def is_auto(self, model):
        return False

    def split_model(self, model):
        return ('网络空间安全导论', 'kimi-k3.1-pro')

    def _breaker_open(self):
        return False

    def _breaker_ok(self):
        pass

    def _timeout_for(self, n):
        return 60

    def _take_clean_time(self):
        return ''

    def _forward_clean_time(self, ct):
        pass

    def _trace(self, kind, text, extra=None):
        pass


def _serve(gw):
    class H(P.Handler):
        pass
    H.gw = gw

    class _S(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = _S(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return 'http://127.0.0.1:%d' % srv.server_address[1], srv


def run_case(events, payload):
    gw = E2EGW(events)
    url, srv = _serve(gw)
    try:
        req = urllib.request.Request(url + '/v1/chat/completions',
                                     data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            raw = e.read().decode('utf-8', 'replace')
    finally:
        srv.shutdown()
        srv.server_close()
    return raw


def parse_calls(raw):
    """从客户端收到的原文里抽出 tool_calls（流式 SSE / 非流式 JSON 都认）。"""
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith('data:'):
            line = line[5:].strip()
        if not line or line == '[DONE]':
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        for ch in obj.get('choices') or []:
            delta = ch.get('delta') or ch.get('message') or {}
            for tc in delta.get('tool_calls') or []:
                fn = tc.get('function') or {}
                out.append((fn.get('name'), fn.get('arguments')))
    return out


def merged(calls):
    """流式会把 name/arguments 拆成多帧 ⇒ 合并成一条。"""
    if not calls:
        return None
    name = ''
    args = ''
    for n, a in calls:
        name += (n or '')
        args += (a or '')
    return (name, args)


print('[1] 开关关（缺省）：现状 —— 坏括号的工具调用整条被当文本丢回')
setenv(None)
raw = run_case([('answer', REAL)], {'model': 'polymas', 'stream': True,
                                    'messages': MSGS, 'tools': TOOLS})
check('1.1 缺省 ⇒ 客户端拿不到 tool_calls', merged(parse_calls(raw)) is None,
      raw[:200])
check('1.2 缺省 ⇒ 客户端只拿到「未派发」提示（工具调用丢了）', '未派发' in raw, raw[:200])

print()
print('[2] 开关开：客户端要真的拿到那条工具调用')
setenv('1')
raw = run_case([('answer', REAL)], {'model': 'polymas', 'stream': True,
                                    'messages': MSGS, 'tools': TOOLS})
m = merged(parse_calls(raw))
check('2.1 开 ⇒ 客户端拿到 tool_calls', m is not None, raw[:300])
check('2.2 工具名逐字对', bool(m) and m[0] == REAL_TOOL, m[0] if m else None)
args = json.loads(m[1]) if m and m[1] else {}
q0 = (args.get('questions') or [{}])[0]
check('2.3 header 逐字对', q0.get('header') == REAL_HEADER, q0.get('header'))
check('2.4 options 条数对', len(q0.get('options') or []) == REAL_OPTION_COUNT,
      len(q0.get('options') or []))
check('2.5 平台装饰没被带进 arguments', 'AI生成' not in (m[1] if m else ''))

print()
print('[3] 开关开：安全边界（字符串没闭合 ⇒ 绝不派发）')
raw = run_case([('answer', SHELL_TRUNC)], {'model': 'polymas', 'stream': True,
                                           'messages': MSGS, 'tools': TOOLS})
check('3.1 截断样本 ⇒ 客户端拿不到 tool_calls', merged(parse_calls(raw)) is None,
      raw[:300])

print()
print('[4] 无回归：完整 JSON 两种模式都正常派发')
for v in (None, '1'):
    setenv(v)
    raw = run_case([('answer', GOOD_SHELL)], {'model': 'polymas', 'stream': True,
                                             'messages': MSGS, 'tools': TOOLS})
    m = merged(parse_calls(raw))
    label = '缺省' if v is None else '开'
    check('4.%s 完整 JSON ⇒ 派发 shell' % label, bool(m) and m[0] == 'shell', m)
    check('4.%s 参数逐字对' % label, bool(m) and json.loads(m[1] or '{}') == SHELL_ARGS,
          m[1] if m else None)

setenv(None)
print()
if FAILED:
    print('FAILED %d 项：' % len(FAILED))
    for n in FAILED:
        print('  - ' + n)
    sys.exit(1)
print('ALL OK')
