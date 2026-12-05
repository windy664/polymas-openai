#!/usr/bin/env python3
# -*- coding: utf-8 -*-
'''test_compact_lite.py —— opencode 自动压缩请求走轻量路径 的离线自检（打桩上游，不触网）。

⭐ 为什么要有这条判据（2026-12-05 实测）：
   opencode 的**自动压缩（checkpoint 汇总）**请求与主请求**并发**到达
   （实测 8 小时 13 次，晚 0.05~0.11 秒），每次 20 万字 prompt、平均 287 秒
   ⇒ 今日 11 次跑完合计 52.6 分钟。
   它只要一份摘要，却被塞了 13 个工具描述 + 被逼吐 {"action": ...} JSON
   ⇒ 纯浪费；而且**万一上游对汇总请求吐了 tool_call，网关会把它派发出去**（隐患）。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块的常量取期望）。
   · 被测对象是**真实的** build_plain_question / _is_compaction_request /
     _compact_lite_mode / Handler.do_POST，只桩上游。
   · 判据打在**用户可见的结果**上：客户端流里**有没有 tool_calls 帧**、
     提问里**有没有工具块/协议**、日志 kind 记成什么。

跑法：python3 tools/test_compact_lite.py
'''
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_agent as A  # noqa: E402
import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = '') -> None:
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + str(detail)) if detail else ''))
    if not cond:
        FAILED.append(name)


# ── 硬编码的期望（纪律①）──────────────────────────────────────────────
NL = chr(10)
COMPACT_TEXT = ('Update the existing checkpoint in the conversation above '
                'into one consolidated summary.' + NL + NL +
                'Newer history always takes precedence over the existing check')
#: 只有 build_agent_question 才会产生的协议标记（轻量路径里**必须一个都没有**）
PROTO_TOOLS = '可用工具：'
PROTO_FMT = '## 输出格式'
PROTO_ACTION = 'action=tool_call'
PROTO_WHEN = '什么时候必须调工具'
PROTO_FINAL_HINT = 'action=final'
TOOL_DESC_BODY = '读文件'
#: 两条路都该有的骨架
CTX_OPEN = '<对话记录>'
CTX_CLOSE = '</对话记录>'
TASK_MARK = '当前任务：'
LABEL_USER = '[用户] 第一问'
LABEL_ASST = '[助手] 答一'
LABEL_TOOLCALL = '[助手] 调用工具 read'
SYS_SECRET = 'SYS_SECRET_DO_NOT_FORWARD'
#: 日志里压缩轻量路径的 kind
KIND_SUMMARY = 'summary'
KIND_CALLS = 'calls'
#: 上游对汇总请求「不听话」时吐的东西（轻量路径**不许**把它派发出去）
UP_TOOLCALL = '{"action": "tool_call", "tool": "read", "arguments": {"path": "/tmp/x"}}'
#: 上游正常给的摘要
UP_SUMMARY = '## Objective' + NL + '- 推进胸片多标签分类决赛交付'
#: 空答复保护给客户端的那句说明（硬编码，不从被测模块取）
NOTE_PLAIN = '[网关] 上游这一轮没有返回任何内容，本轮未完成；请重试。'

TOOLS = [{'type': 'function', 'function': {
    'name': 'read', 'description': '读文件',
    'parameters': {'type': 'object',
                   'properties': {'path': {'type': 'string'}},
                   'required': ['path']}}},
    {'type': 'function', 'function': {
        'name': 'shell', 'description': '跑命令',
        'parameters': {'type': 'object',
                       'properties': {'command': {'type': 'string'}},
                       'required': ['command']}}}]

MSGS = [{'role': 'system', 'content': SYS_SECRET},
        {'role': 'user', 'content': '第一问'},
        {'role': 'assistant', 'content': '答一'},
        {'role': 'user', 'content': COMPACT_TEXT}]

MSGS_TOOLTAIL = [{'role': 'user', 'content': '第一问'},
                 {'role': 'assistant', 'content': None,
                  'tool_calls': [{'id': 'c1', 'type': 'function',
                                  'function': {'name': 'read',
                                               'arguments': '{"path":"/tmp/x"}'}}]},
                 {'role': 'tool', 'content': '工具结果正文'},
                 {'role': 'user', 'content': COMPACT_TEXT}]

NORMAL_MSGS = [{'role': 'user', 'content': '帮我读 /tmp/x'}]


def ctx_block(q: str) -> str:
    i = q.find(CTX_OPEN)
    j = q.find(CTX_CLOSE)
    if i < 0 or j < 0:
        return ''
    return q[i:j]


print('[1] build_plain_question：历史口径一致，但**不带工具、不带协议**')
q = A.build_plain_question(MSGS, COMPACT_TEXT)
qa = A.build_agent_question(MSGS, TOOLS, COMPACT_TEXT)
check('1.1 带对话记录骨架', CTX_OPEN in q and CTX_CLOSE in q)
check('1.2 带用户历史', LABEL_USER in q)
check('1.3 带助手历史', LABEL_ASST in q)
check('1.4 带当前任务', (TASK_MARK + COMPACT_TEXT) in q)
check('1.5 **不转发 system**', SYS_SECRET not in q)
check('1.6 不含工具块', PROTO_TOOLS not in q)
check('1.7 不含输出格式段', PROTO_FMT not in q)
check('1.8 不含 action=tool_call 提示', PROTO_ACTION not in q)
check('1.9 不含「什么时候必须调工具」', PROTO_WHEN not in q)
check('1.10 不含工具描述正文', TOOL_DESC_BODY not in q)
check('1.11 历史块与 agent 版**逐字一致**', ctx_block(q) == ctx_block(qa),
      repr(ctx_block(q)[:80]) + ' vs ' + repr(ctx_block(qa)[:80]))
check('1.12 对照：agent 版确实有工具块', PROTO_TOOLS in qa)

q2 = A.build_plain_question(MSGS_TOOLTAIL, COMPACT_TEXT)
q2a = A.build_agent_question(MSGS_TOOLTAIL, TOOLS, COMPACT_TEXT)
check('1.13 assistant 的 tool_calls 仍渲染出来', LABEL_TOOLCALL in q2, repr(q2[:200]))
check('1.14 工具结果仍进历史', '工具结果正文' in q2)
check('1.15 **不注入** action=final 提示', PROTO_FINAL_HINT not in q2)
check('1.16 对照：agent 版确实有 action=final 提示', PROTO_FINAL_HINT in q2a)
check('1.17 forward_system=True 时 system 才带上',
      SYS_SECRET in A.build_plain_question(MSGS, COMPACT_TEXT, forward_system=True))

print('[2] _is_compaction_request：只认「最后一条有正文的 user」')
check('2.1 压缩句在最后 ⇒ True', P._is_compaction_request(MSGS) is True)
check('2.2 前导空白也认', P._is_compaction_request(
    [{'role': 'user', 'content': '   ' + COMPACT_TEXT}]) is True)
check('2.3 普通问题 ⇒ False', P._is_compaction_request(NORMAL_MSGS) is False)
check('2.4 压缩句在中间、最后是别的 user ⇒ False',
      P._is_compaction_request([{'role': 'user', 'content': COMPACT_TEXT},
                                {'role': 'user', 'content': '那今天有包吗'}]) is False)
check('2.5 最后是 tool 消息、往前第一条 user 是压缩句 ⇒ True',
      P._is_compaction_request([{'role': 'user', 'content': COMPACT_TEXT},
                                {'role': 'tool', 'content': '结果'}]) is True)
check('2.6 空列表 / None ⇒ False',
      P._is_compaction_request([]) is False and P._is_compaction_request(None) is False)
check('2.7 content 是 list 形态也认', P._is_compaction_request(
    [{'role': 'user', 'content': [{'type': 'text', 'text': COMPACT_TEXT}]}]) is True)
check('2.8 空的 user 消息被跳过', P._is_compaction_request(
    [{'role': 'user', 'content': COMPACT_TEXT},
     {'role': 'user', 'content': ''}]) is True)

print('[3] _compact_lite_mode：默认关（未验证的改动不许缺省开）')
os.environ.pop('POLYMAS_COMPACT_LITE', None)
check('3.1 未设 ⇒ False', P._compact_lite_mode() is False)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
check('3.2 =1 ⇒ True', P._compact_lite_mode() is True)
os.environ['POLYMAS_COMPACT_LITE'] = '0'
check('3.3 =0 ⇒ False', P._compact_lite_mode() is False)
os.environ['POLYMAS_COMPACT_LITE'] = 'abc'
check('3.4 非法值 ⇒ False', P._compact_lite_mode() is False)
os.environ.pop('POLYMAS_COMPACT_LITE', None)


# ── 端到端：真 Handler + 真 HTTP 服务器，只桩上游 ──────────────────────
class StubUp:
    def __init__(self, events):
        self._events = events
        self.questions: list[str] = []

    def _build_chat_body(self, app_code, question, model, clean_time=''):
        self.questions.append(question)
        return {}

    def _chat_events(self, body, timeout=None):
        for kind, text in self._events:
            yield (kind, text)

    def chat(self, app_code, question, model, timeout=None):
        self.questions.append(question)
        ans = ''
        for kind, text in self._events:
            if kind == 'answer':
                ans += text
        return (ans, '', '')


class E2EGW(P.Gateway):
    def __init__(self, events):
        self.cfg = P.Config()
        self.cfg.api_key = ''
        self.up = StubUp(events)
        self.traced = []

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
        self.traced.append((kind, text, extra))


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


def _raw_post(url, payload):
    req = urllib.request.Request(url + '/v1/chat/completions',
                                 data=json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        return e.read().decode('utf-8', 'replace')


def _post_stream(url, payload):
    body = _raw_post(url, payload)
    content = ''
    tool_frames = 0
    finish = ''
    for line in body.splitlines():
        if not line.startswith('data: '):
            continue
        data = line[6:].strip()
        if data == '[DONE]':
            continue
        try:
            ch = json.loads(data)
        except Exception:
            continue
        for c in ch.get('choices') or []:
            d = c.get('delta') or {}
            if d.get('content'):
                content += d['content']
            if d.get('tool_calls'):
                tool_frames += 1
            if c.get('finish_reason'):
                finish = c['finish_reason']
    return content, tool_frames, finish


def _post_json(url, payload):
    body = _raw_post(url, payload)
    try:
        obj = json.loads(body)
    except Exception:
        return {}, body
    ch = (obj.get('choices') or [{}])[0]
    return ch, body


def _payload(msgs, stream=True):
    return {'model': 'polymas', 'stream': stream, 'messages': msgs,
            'tools': TOOLS}


def _last_log_row():
    p = os.environ.get('POLYMAS_LOG_FILE') or ''
    if not p or not os.path.exists(p):
        return {}
    last = {}
    with open(p, encoding='utf-8', errors='replace') as f:
        for line in f:
            if line.strip():
                try:
                    last = json.loads(line)
                except Exception:
                    pass
    return last


print('[4] 端到端（流式）：开关关 ⇒ 压缩请求行为**逐字不变**')
gw = E2EGW([('answer', UP_TOOLCALL)])
url, srv = _serve(gw)
os.environ.pop('POLYMAS_COMPACT_LITE', None)
try:
    content, tf, fin = _post_stream(url, _payload(MSGS))
finally:
    srv.shutdown()
q = gw.up.questions[-1]
check('4a.1 开关关 ⇒ 提问仍含工具块', PROTO_TOOLS in q)
check('4a.2 开关关 ⇒ 提问仍含输出格式', PROTO_FMT in q)
check('4a.3 开关关 ⇒ 上游 tool_call **被派发**（既有行为）', tf > 0, str(tf))
check('4a.4 开关关 ⇒ finish=tool_calls', fin == 'tool_calls', fin)
check('4a.5 开关关 ⇒ 日志 kind=calls', _last_log_row().get('kind') == KIND_CALLS,
      str(_last_log_row().get('kind')))

print('[5] 端到端（流式）：开关开 ⇒ 压缩请求走轻量路径')
gw = E2EGW([('answer', UP_TOOLCALL)])
url, srv = _serve(gw)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
try:
    content, tf, fin = _post_stream(url, _payload(MSGS))
finally:
    os.environ.pop('POLYMAS_COMPACT_LITE', None)
    srv.shutdown()
q = gw.up.questions[-1]
check('5.1 提问**不含**工具块', PROTO_TOOLS not in q)
check('5.2 提问**不含**输出格式段', PROTO_FMT not in q)
check('5.3 提问**不含** action=tool_call 提示', PROTO_ACTION not in q)
check('5.4 提问**不含**工具描述正文', TOOL_DESC_BODY not in q)
check('5.5 提问仍带对话记录', CTX_OPEN in q)
check('5.6 提问仍带当前任务', (TASK_MARK + COMPACT_TEXT) in q)
check('5.7 **不派发** tool_calls（0 帧）', tf == 0, str(tf))
check('5.8 finish=stop', fin == 'stop', fin)
check('5.9 上游原文当**文本**给客户端（不解析、不派发）',
      'tool_call' in content, repr(content[:120]))
check('5.10 日志 kind=summary', _last_log_row().get('kind') == KIND_SUMMARY,
      str(_last_log_row().get('kind')))
check('5.11 日志仍记 agent=1（它确实是 agent 形状的请求）',
      _last_log_row().get('agent') == 1, str(_last_log_row().get('agent')))
check('5.12 日志 answer_chars 记的是**真实正文长度**（不是 0）',
      _last_log_row().get('answer_chars') == len(content),
      '%s vs %s' % (_last_log_row().get('answer_chars'), len(content)))

print('[6] 端到端（流式）：开关开 + 普通 agent 请求 ⇒ 协议**不受影响**（回归）')
gw = E2EGW([('answer', UP_TOOLCALL)])
url, srv = _serve(gw)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
try:
    content, tf, fin = _post_stream(url, _payload(NORMAL_MSGS))
finally:
    os.environ.pop('POLYMAS_COMPACT_LITE', None)
    srv.shutdown()
q = gw.up.questions[-1]
check('6.1 普通请求仍含工具块', PROTO_TOOLS in q)
check('6.2 普通请求仍含输出格式', PROTO_FMT in q)
check('6.3 普通请求仍派发 tool_calls', tf > 0, str(tf))
check('6.4 普通请求 finish=tool_calls', fin == 'tool_calls', fin)
check('6.5 普通请求日志 kind=calls', _last_log_row().get('kind') == KIND_CALLS,
      str(_last_log_row().get('kind')))

print('[7] 端到端（流式）：开关开 + 压缩请求 + 上游空答复 ⇒ 空答复保护仍生效')
gw = E2EGW([])
url, srv = _serve(gw)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
try:
    content, tf, fin = _post_stream(url, _payload(MSGS))
finally:
    os.environ.pop('POLYMAS_COMPACT_LITE', None)
    srv.shutdown()
check('7.1 客户端收到空答复说明', NOTE_PLAIN in content, repr(content[:160]))
check('7.2 没有 tool_calls 帧', tf == 0, str(tf))

print('[8] 端到端（非流式）：开关开 ⇒ 同样不派发、kind=summary')
gw = E2EGW([('answer', UP_SUMMARY)])
url, srv = _serve(gw)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
try:
    ch, body = _post_json(url, _payload(MSGS, stream=False))
finally:
    os.environ.pop('POLYMAS_COMPACT_LITE', None)
    srv.shutdown()
msg = ch.get('message') or {}
check('8.1 提问不含工具块', PROTO_TOOLS not in gw.up.questions[-1])
check('8.2 响应里**没有** tool_calls', not msg.get('tool_calls'), str(msg)[:160])
check('8.3 内容就是上游摘要原文', UP_SUMMARY in str(msg.get('content') or ''),
      repr(str(msg.get('content'))[:120]))
check('8.4 finish=stop', ch.get('finish_reason') == 'stop', str(ch.get('finish_reason')))
check('8.5 日志 kind=summary', _last_log_row().get('kind') == KIND_SUMMARY,
      str(_last_log_row().get('kind')))

gw = E2EGW([('answer', UP_TOOLCALL)])
url, srv = _serve(gw)
os.environ['POLYMAS_COMPACT_LITE'] = '1'
try:
    ch, body = _post_json(url, _payload(MSGS, stream=False))
finally:
    os.environ.pop('POLYMAS_COMPACT_LITE', None)
    srv.shutdown()
msg = ch.get('message') or {}
check('8.6 上游吐 tool_call JSON ⇒ 非流式也**不派发**',
      not msg.get('tool_calls'), str(msg)[:160])
check('8.7 日志 kind 仍是 summary', _last_log_row().get('kind') == KIND_SUMMARY,
      str(_last_log_row().get('kind')))

print('')
if FAILED:
    print('FAILED: ' + ', '.join(FAILED))
    sys.exit(1)
print('ALL OK')
