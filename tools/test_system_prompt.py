#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_system_prompt.py —— POLYMAS_SYSTEM_PROMPT 开关的离线自检（打桩上游，不触网）。

⭐ 为什么要有这条判据（2026-12-05 实测）：
   上游 metadata.prompt 一直是**照抄前端抓包**的「AI 课代表」人设提示词，
   而本网关是给 opencode 用的反代 ⇒ 那句「口语化/像朋友聊天/内容精简」会推着模型
   在「有后台任务待办」的轮次选 action=final（今日待办轮 22 轮里 5 次）。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块的常量取期望）。
   · 被测对象是**真实的** _system_prompt / Upstream._build_chat_body / Handler.do_POST，
     只桩上游的**网络**（不触网）。
   · 打在**真正发出去的东西**上：上游收到的 body['metadata']['prompt']。

跑法：python3 tools/test_system_prompt.py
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

import isolate_state  # noqa: F401,E402  —— 纪律②：隔离设备会写的每一个文件

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name, cond, detail=''):
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + str(detail)) if detail else ''))
    if not cond:
        FAILED.append(name)


# ── 硬编码的期望（纪律①）──────────────────────────────────────────────
PERSONA_A = '请先抓取用户核心问题，用口语化表达直接回应，不绕弯；需补充时用简单例子或通俗语言说明、'
PERSONA_B = '避免专业术语，整体语气像朋友聊天般亲切自然，内容精简，让用户易懂且沟通轻松。'
PERSONA = PERSONA_A + PERSONA_B
TASK = ('本轮以当前任务为准：若对话记录里有未完成的任务，直接继续执行下一步；'
        '只有任务确实完成时才给最终答复。')
CUSTOM = '只回答问题本身，不要寒暄。'
META_KEYS = {'fromUserNid', 'toUserNid', 'optPlatform', 'msgId', 'msgKey', 'msgTime',
             'traceId', 'redirectVisual', 'scenarioType', 'model', 'prompt',
             'webRetrieve', 'configMsg', 'metadata', 'bizCode', 'sourceOriginQuestion'}
TOP_KEYS = {'appCode', 'userNid', 'question', 'metadata', 'msgId'}
CONFIG_MSG = {'webRetrieve': 1, 'useTools': 1, 'model': 'kimi-k3.1-pro',
              'bizCode': 'hike_teach_center', 'agentInstanceId': '',
              'useMcp': 0, 'useAgent': 0, 'mcpNidList': []}
BAK = os.path.expanduser('~/polymas_openai.py.bak-20261205-sysprompt')
ENV = 'POLYMAS_SYSTEM_PROMPT'

TOOLS = [{'type': 'function', 'function': {
    'name': 'read', 'description': '读文件',
    'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}},
                   'required': ['path']}}}]


def setenv(v):
    if v is None:
        os.environ.pop(ENV, None)
    else:
        os.environ[ENV] = v


print('[1] _system_prompt()：取值语义（缺省必须是现状）')
setenv(None)
check('1.1 未设 ⇒ 现状人设', P._system_prompt() == PERSONA)
setenv('')
check('1.2 空串 ⇒ 现状人设', P._system_prompt() == PERSONA)
setenv('persona')
check('1.3 persona ⇒ 现状人设', P._system_prompt() == PERSONA)
setenv('default')
check('1.4 default ⇒ 现状人设', P._system_prompt() == PERSONA)
setenv('task')
check('1.5 task ⇒ 任务导向', P._system_prompt() == TASK)
setenv('TASK')
check('1.6 大写 TASK ⇒ 任务导向', P._system_prompt() == TASK)
setenv('   task   ')
check('1.7 带空格 ⇒ 任务导向', P._system_prompt() == TASK)
for v in ('on', '1', 'true', 'yes'):
    setenv(v)
    check('1.8 %s ⇒ 任务导向' % v, P._system_prompt() == TASK)
setenv('custom:' + CUSTOM)
check('1.9 custom:文本 ⇒ 该文本', P._system_prompt() == CUSTOM)
setenv('custom:   ' + CUSTOM + '   ')
check('1.10 custom: 带空格 ⇒ 去首尾空白', P._system_prompt() == CUSTOM)
setenv('custom:')
check('1.11 custom: 空 ⇒ 现状人设', P._system_prompt() == PERSONA)
setenv('zzz')
check('1.12 未知值 ⇒ 现状人设（安全默认）', P._system_prompt() == PERSONA)
setenv('0')
check('1.13 0 ⇒ 现状人设（安全默认）', P._system_prompt() == PERSONA)
setenv('off')
check('1.14 off ⇒ 现状人设（安全默认）', P._system_prompt() == PERSONA)
setenv(None)


print()
print('[2] 真 Upstream._build_chat_body：开关真的落到发出去的 body 上')


class FakeUp:
    def __init__(self):
        self.cfg = types.SimpleNamespace(user_nid='u1')

    def _take_clean_time(self):
        return ''


def build_body():
    up = FakeUp()
    return P.Upstream._build_chat_body(up, 'app', '问题', 'kimi-k3.1-pro')


setenv(None)
b0 = build_body()
check('2.1 未设 ⇒ body 里的 prompt 是现状人设', b0['metadata']['prompt'] == PERSONA)
check('2.2 metadata 键集合没变', set(b0['metadata'].keys()) == META_KEYS,
      sorted(set(b0['metadata'].keys()) ^ META_KEYS))
check('2.3 顶层键集合没变', set(b0.keys()) == TOP_KEYS, sorted(set(b0.keys()) ^ TOP_KEYS))
check('2.4 configMsg 逐字没变', b0['metadata']['configMsg'] == CONFIG_MSG,
      b0['metadata']['configMsg'])
setenv('task')
b1 = build_body()
check('2.5 task ⇒ body 里的 prompt 是任务导向', b1['metadata']['prompt'] == TASK)


def scrub(b):
    b = json.loads(json.dumps(b))
    m = b['metadata']
    for k in ('msgId', 'msgKey', 'msgTime', 'traceId'):
        m.pop(k, None)
    b.pop('msgId', None)
    return b


check('2.6 除了 prompt，两种模式的 body 逐字相同',
      {k: v for k, v in scrub(b0).items() if k != 'metadata'} ==
      {k: v for k, v in scrub(b1).items() if k != 'metadata'} and
      {k: v for k, v in scrub(b0)['metadata'].items() if k != 'prompt'} ==
      {k: v for k, v in scrub(b1)['metadata'].items() if k != 'prompt'})
setenv(None)

print()
print('[3] 缺省 = 补丁前的现状（拿备份文件对账）')
if os.path.exists(BAK):
    with open(BAK, encoding='utf-8') as f:
        old = f.read()
    check('3.1a 备份里有前半句', PERSONA_A in old)
    check('3.1b 备份里有后半句', PERSONA_B in old)
    check('3.1c 两半拼起来就是缺省返回值', PERSONA_A + PERSONA_B == P._system_prompt())
    check('3.2 补丁前 body 直接用 SYSTEM_PROMPT 常量',
          '"prompt": SYSTEM_PROMPT,' in old)
    check('3.3 缺省仍返回同一句', P._system_prompt() == PERSONA)
else:
    check('3.1 备份文件存在', False, BAK)

print()
print('[4] 端到端：真 Handler + 真 HTTP 服务器，只桩上游网络')


class RealBodyUp:
    def __init__(self, events):
        self._events = events
        self.bodies = []
        self.cfg = types.SimpleNamespace(user_nid='u1')

    def _take_clean_time(self):
        return ''

    def _build_chat_body(self, app_code, question, model, clean_time=''):
        body = P.Upstream._build_chat_body(self, app_code, question, model, clean_time)
        self.bodies.append(body)
        return body

    def _chat_events(self, body, timeout=None):
        for kind, text in self._events:
            yield (kind, text)

    def chat(self, app_code, question, model, timeout=None):
        self._build_chat_body(app_code, question, model)
        ans = ''.join(t for k, t in self._events if k == 'answer')
        return (ans, '', '')


class E2EGW(P.Gateway):
    def __init__(self, events):
        self.cfg = P.Config()
        self.cfg.api_key = ''
        self.up = RealBodyUp(events)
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


def run_case(events, payload):
    gw = E2EGW(events)
    url, srv = _serve(gw)
    try:
        body = _raw_post(url, payload)
    finally:
        srv.shutdown()
        srv.server_close()
    return gw.up.bodies, body


PLAIN = [('answer', '你好')]
FINAL = [('answer', '{"action": "final", "content": "已完成"}')]
MSGS = [{'role': 'user', 'content': '读 /tmp/x'}]

setenv(None)
bodies, raw = run_case(PLAIN, {'model': 'polymas', 'stream': True, 'messages': MSGS})
check('4.1 未设 + 流式：上游收到现状人设', bodies and bodies[-1]['metadata']['prompt'] == PERSONA)
check('4.2 客户端拿到答复', '你好' in raw)
setenv('task')
bodies, raw = run_case(PLAIN, {'model': 'polymas', 'stream': False, 'messages': MSGS})
check('4.3 task + 非流式：上游收到任务导向', bodies and bodies[-1]['metadata']['prompt'] == TASK)
check('4.4 客户端拿到答复', '你好' in raw)
bodies, raw = run_case(FINAL, {'model': 'polymas', 'stream': True,
                              'messages': MSGS, 'tools': TOOLS})
check('4.5 task + agent 轮：上游收到的还是任务导向',
      bodies and bodies[-1]['metadata']['prompt'] == TASK)
check('4.6 agent 轮客户端拿到最终答复', '已完成' in raw)
setenv(None)
bodies, raw = run_case(FINAL, {'model': 'polymas', 'stream': True,
                              'messages': MSGS, 'tools': TOOLS})
check('4.7 未设 + agent 轮：上游收到现状人设',
      bodies and bodies[-1]['metadata']['prompt'] == PERSONA)

print()
if FAILED:
    print('FAILED %d 项：' % len(FAILED))
    for n in FAILED:
        print('  - ' + n)
    sys.exit(1)
print('ALL OK')
