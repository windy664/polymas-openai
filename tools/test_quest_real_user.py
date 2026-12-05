#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_quest_real_user.py —— POLYMAS_QUEST_REAL_USER 开关的离线自检（不触网）。

⭐ 为什么要有这条（2026-12-05 实测）：
   网关把「最后一条 user 消息」当**本轮任务**摆在提示词最后（权重最高），
   但 opencode 的**工具输出也是以 user 角色发来的**（<background-result …>）
   ⇒ 实测 89 轮里 **70 轮（79%）**的「当前任务」是一段 shell 输出
   ⇒ 模型每轮被告知「你的任务是这堆 shell 输出」⇒ 持续跑偏。

⭐ 开关语义：
   · 缺省 / 空 / 0 / 非法值 ⇒ **现状逐字不变**（最后一条有正文的 user）
   · 1 / on / true / yes     ⇒ 任务取**最后一条真实用户输入**；
     工具输出（background-result）与 checkpoint 摘要**不当任务**；
     它们留在对话记录里，且标签从 [用户] 改成 [工具结果]
   · ⚠️ 整段历史里**没有**真实用户输入 ⇒ **回落现状**（不许把任务弄丢）

⭐ 期望值全部硬编码在本文件里（纪律①）。
   「缺省 = 补丁前」用**补丁前的模块副本**逐字对账（独立产物，不是被测对象自己）。

⭐⭐ 2026-12-05 修判据自身 4 处错（实现是对的，是判据写错了）：
   ① BAK 原先指到 bracket 备份（早于注释修订）⇒ 改成 quest 备份并 glob 取最新
   ② 备份文件名不是 .py 结尾 ⇒ spec_from_file_location 返回 None
      ⇒ 显式给 SourceFileLoader
   ③ q_of 没截断到下一个段落（任务后面还跟着工具清单 / 输出协议）
   ④ e2e 的 FakeUp.chat 没调 _build_chat_body ⇒ bodies 一直是空的（假绿温床）

跑法：python3 tools/test_quest_real_user.py
"""
from __future__ import annotations

import glob as _glob
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— 纪律②

import polymas_agent as A  # noqa: E402

FAILED: list[str] = []
ENV = 'POLYMAS_QUEST_REAL_USER'

# ⚠️ 必须用**第 ① 条补丁之前**的那份（quest 备份）：
#    bracket 备份早于注释修订与本补丁 ⇒ 逐字对账会夹进无关差异。
BAKS = sorted(_glob.glob(os.path.expanduser('~/polymas_agent.py.bak-*-quest')))
BAK = BAKS[-1] if BAKS else ''

# ── 硬编码的期望（纪律①）──────────────────────────────────────────────
REAL = '把 cxr_challenge 的 T4 实测跑完，别动提交材料'
BG1 = ('<background-result kind="shell" id="sh_1" state="completed" command="date">'
       + chr(10) + 'now: 2026-12-05 14:00:00' + chr(10) + '</background-result>')
BG2 = ('<background-result kind="shell" id="sh_2" state="completed" command="ls">'
       + chr(10) + 'README.md' + chr(10) + '</background-result>')
CP = ('<conversation-checkpoint> The following is a summary and serialized record of '
      'earlier conversation.' + chr(10) + '目标：跑完 T4 实测' + chr(10) + '</conversation-checkpoint>')
SYS = '你是编程助手'
TOOLRESULT = 'Command moved to the background (shell ID: sh_1).'

MSGS = [
    {'role': 'system', 'content': SYS},
    {'role': 'user', 'content': CP},
    {'role': 'assistant', 'content': '好的，我先看一下目录'},
    {'role': 'user', 'content': REAL},
    {'role': 'assistant', 'content': '', 'tool_calls': [
        {'type': 'function', 'function': {'name': 'shell', 'arguments': '{"command":"date"}'}}]},
    {'role': 'tool', 'content': TOOLRESULT},
    {'role': 'user', 'content': BG1},
    {'role': 'user', 'content': BG2},
]
TOOLS = [{'type': 'function', 'function': {
    'name': 'shell', 'description': '跑命令',
    'parameters': {'type': 'object', 'properties': {'command': {'type': 'string'}},
                   'required': ['command']}}}]
TOOLS_JSON = json.dumps(TOOLS, ensure_ascii=False)


def check(name, cond, detail=''):
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + str(detail)) if detail else ''))
    if not cond:
        FAILED.append(name)


def setenv(v):
    if v is None:
        os.environ.pop(ENV, None)
    else:
        os.environ[ENV] = v


def q_of(text):
    """从拼好的 question 里取出「当前任务：」后面**那一段**。

    ⚠️ 任务后面还跟着工具清单 / 输出协议（build_agent_question 的尾部），
    所以必须截到下一个段落分隔（空行）为止，不能一路读到结尾。
    """
    key = '当前任务：'
    i = text.rfind(key)
    if i < 0:
        return None
    rest = text[i + len(key):]
    j = rest.find(chr(10) + chr(10))
    return rest[:j] if j >= 0 else rest


print('[1] pick_quest 单元：开关语义')
setenv(None)
i, t = A.pick_quest(MSGS, 'FALLBACK')
check('1.1 未设 ⇒ 取最后一条 user（现状）', t == BG2, repr(t)[:60])
check('1.2 未设 ⇒ 下标是最后那条 user', i == len(MSGS) - 1, i)
for v in ('0', 'off', 'zzz', ''):
    setenv(v)
    _i, t2 = A.pick_quest(MSGS, 'FALLBACK')
    check('1.3 %r ⇒ 仍是现状' % v, t2 == BG2, repr(t2)[:40])
setenv('1')
i, t = A.pick_quest(MSGS, 'FALLBACK')
check('1.4 =1 ⇒ 取最后一条**真实用户输入**', t == REAL, repr(t)[:60])
check('1.5 =1 ⇒ 下标指向那条真实输入', i == 3, i)
for v in ('on', 'true', 'yes', ' 1 '):
    setenv(v)
    _i, t3 = A.pick_quest(MSGS, 'FALLBACK')
    check('1.6 %r ⇒ 真实用户输入' % v, t3 == REAL, repr(t3)[:40])

ONLY_BG = [{'role': 'user', 'content': BG1}, {'role': 'user', 'content': BG2}]
setenv('1')
_i, t4 = A.pick_quest(ONLY_BG, 'FALLBACK')
check('1.7 整段没有真实用户输入 ⇒ 回落现状（不许把任务弄丢）', t4 == BG2, repr(t4)[:60])
_i, t5 = A.pick_quest([], 'FALLBACK')
check('1.8 空消息 ⇒ 用 fallback', t5 == 'FALLBACK', t5)

ONLY_CP = [{'role': 'user', 'content': CP}, {'role': 'user', 'content': BG1}]
setenv('1')
_i, t6 = A.pick_quest(ONLY_CP, 'FALLBACK')
check('1.9 只有 checkpoint 摘要 + 工具输出 ⇒ 回落现状（摘要也不当任务）',
      t6 == BG1, repr(t6)[:60])
TWO_REAL = [{'role': 'user', 'content': '第一条真实指令'},
            {'role': 'user', 'content': BG1},
            {'role': 'user', 'content': '第二条真实指令'},
            {'role': 'user', 'content': BG2}]
_i, t7 = A.pick_quest(TWO_REAL, 'FALLBACK')
check('1.10 有多条真实输入 ⇒ 取**最后**那条（不是最早那条）',
      t7 == '第二条真实指令', repr(t7)[:60])
setenv(None)

print()
print('[2] build_agent_question：缺省 = 补丁前（拿补丁前模块副本逐字对账）')
q_new_off = A.build_agent_question(MSGS, TOOLS, BG2)
if BAK and os.path.exists(BAK):
    code = (
        'import importlib.machinery, importlib.util, json, os, sys' + chr(10) +
        'sys.path.insert(0, %r)' % REPO + chr(10) +
        # ⚠️ 备份文件名不是 .py 结尾 ⇒ spec_from_file_location 直接返回 None
        #    ⇒ 必须显式给 SourceFileLoader（首跑就栽在这）
        '_ld = importlib.machinery.SourceFileLoader("bak_agent", %r)' % BAK + chr(10) +
        '_sp = importlib.util.spec_from_loader("bak_agent", _ld)' + chr(10) +
        'm = importlib.util.module_from_spec(_sp); _ld.exec_module(m)' + chr(10) +
        'os.environ.pop(%r, None)' % ENV + chr(10) +
        'MSGS = json.loads(sys.stdin.readline())' + chr(10) +
        'TOOLS = json.loads(sys.stdin.readline())' + chr(10) +
        'sys.stdout.write(m.build_agent_question(MSGS, TOOLS, %r))' % BG2
    )
    _env = dict(os.environ)
    _env.pop(ENV, None)          # 子进程也必须是「缺省关」
    r = subprocess.run([sys.executable, '-c', code],
                       input=json.dumps(MSGS, ensure_ascii=False) + chr(10)
                       + TOOLS_JSON + chr(10),
                       capture_output=True, text=True, timeout=120, env=_env)
    q_bak = r.stdout
    check('2.0 补丁前的模块副本能加载并跑通', r.returncode == 0,
          (r.stderr or '').strip()[-200:])
    check('2.1 缺省关 ⇒ 与补丁前实现**逐字相同**', q_new_off == q_bak,
          '新 %d 字 / 旧 %d 字' % (len(q_new_off), len(q_bak)))
    check('2.2 缺省关 ⇒ 任务仍是最后一条 user', q_of(q_new_off) == BG2,
          repr(q_of(q_new_off))[:60])
    check('2.3 缺省关 ⇒ 工具输出标签仍是 [用户]', ('[用户] ' + BG1) in q_new_off)
else:
    check('2.1 备份文件存在', False, BAK or '(没有 ~/polymas_agent.py.bak-*-quest)')

setenv('1')
q_on = A.build_agent_question(MSGS, TOOLS, REAL)
check('2.4 开 ⇒ 任务换成真实用户输入', q_of(q_on) == REAL, repr(q_of(q_on))[:60])
check('2.5 开 ⇒ 工具输出标签变成 [工具结果]', ('[工具结果] ' + BG1) in q_on)
check('2.6 开 ⇒ 工具输出不再是 [用户]', ('[用户] ' + BG1) not in q_on)
check('2.7 开 ⇒ 工具输出仍在对话记录里（没被吞）', BG2 in q_on)
check('2.8 开 ⇒ checkpoint 摘要仍在对话记录里', CP in q_on)
check('2.9 开 ⇒ system 依旧不转发', SYS not in q_on)
check('2.10 开 ⇒ 任务不重复出现在对话记录里', q_on.count(REAL) == 1, q_on.count(REAL))
setenv(None)

# ⚠️ 本判据只验 quest ⇒ 其它会改写 question 的开关一律关掉，免得互相干扰
for _k in ('POLYMAS_INJECT_ENV', 'POLYMAS_FORWARD_SYSTEM'):
    os.environ.pop(_k, None)

print()
print('[3] 端到端：真 Handler + 真 HTTP 服务器，只桩上游网络')
import threading  # noqa: E402
import types  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

import polymas_openai as P  # noqa: E402


class FakeUp:
    def __init__(self):
        self.cfg = types.SimpleNamespace(user_nid='u1')
        self.bodies = []

    def _take_clean_time(self):
        return ''

    def _build_chat_body(self, app_code, question, model, clean_time=''):
        body = P.Upstream._build_chat_body(self, app_code, question, model, clean_time)
        self.bodies.append(body)
        return body

    def _chat_events(self, body, timeout=None):
        yield ('answer', '{"action": "final", "content": "已完成"}')

    def chat(self, app_code, question, model, timeout=None):
        # ⚠️ 必须真的走一遍 _build_chat_body，否则 bodies 一直是空的
        #    （首跑 3.1/3.3/3.4 全挂就是栽在这；不修的话这条判据是假绿温床）
        self._build_chat_body(app_code, question, model)
        return ('{"action": "final", "content": "已完成"}', '', '')


class E2EGW(P.Gateway):
    def __init__(self):
        self.cfg = P.Config()
        self.cfg.api_key = ''
        self.up = FakeUp()

    def resolve(self, course):
        return {'kind': 'course', 'courseId': '1', 'courseName': '网络空间安全导论',
                'botNid': '1', 'conversationId': '1', 'appCode': 'app'}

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


def run_case(msgs=None):
    gw = E2EGW()

    class H(P.Handler):
        pass
    H.gw = gw

    class _S(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = _S(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(
            'http://127.0.0.1:%d/v1/chat/completions' % srv.server_address[1],
            data=json.dumps({'model': 'polymas', 'stream': False,
                             'messages': MSGS if msgs is None else msgs,
                             'tools': TOOLS}).encode(),
            headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as e:
            raw = e.read().decode('utf-8', 'replace')
    finally:
        srv.shutdown()
        srv.server_close()
    return gw.up.bodies, raw


setenv(None)
bodies, raw = run_case()
check('3.0 端到端真的走到了上游 body（不是空桩）', len(bodies) >= 1, len(bodies))
q = bodies[-1]['question'] if bodies else ''
check('3.1 缺省关 ⇒ 上游收到的任务仍是最后一条 user', q_of(q) == BG2, repr(q_of(q))[:60])
check('3.2 缺省关 ⇒ 客户端拿到答复', '已完成' in raw, raw[:120])

setenv('1')
bodies, raw = run_case()
check('3.0b 开 ⇒ 端到端真的走到了上游 body', len(bodies) >= 1, len(bodies))
q = bodies[-1]['question'] if bodies else ''
check('3.3 开 ⇒ 上游收到的任务是真实用户输入', q_of(q) == REAL, repr(q_of(q))[:60])
check('3.4 开 ⇒ 上游收到的对话记录里工具输出标 [工具结果]', ('[工具结果] ' + BG1) in q)
check('3.5 开 ⇒ 客户端照样拿到答复', '已完成' in raw, raw[:120])
setenv(None)

print()
print('[4] 压缩请求路径（compact_lite）：本补丁**不该**改变它的行为')
# ⚠️ 压缩指令不是工具输出 ⇒ 开关开/关都该取它自己 ⇒ 两条路径必须逐字相同
COMPACT = ('Update the existing checkpoint in the conversation above '
           'into one consolidated summary')
CMSGS = [
    {'role': 'system', 'content': SYS},
    {'role': 'user', 'content': CP},
    {'role': 'user', 'content': REAL},
    {'role': 'assistant', 'content': '好的'},
    {'role': 'user', 'content': COMPACT},
]
os.environ['POLYMAS_COMPACT_LITE'] = '1'
setenv(None)
b_off, raw_off = run_case(CMSGS)
setenv('1')
b_on, raw_on = run_case(CMSGS)
os.environ.pop('POLYMAS_COMPACT_LITE', None)
setenv(None)
q_off = b_off[-1]['question'] if b_off else ''
q_on2 = b_on[-1]['question'] if b_on else ''
check('4.1 压缩请求确实走了轻量路径（没注入工具清单）',
      ('shell' not in q_off) and q_off != '', repr(q_off)[:60])
check('4.2 压缩路径的任务就是那句压缩指令',
      q_of(q_off) == COMPACT, repr(q_of(q_off))[:60])
check('4.3 开关开 ⇒ 压缩路径的任务不变（仍是那句压缩指令）',
      q_of(q_on2) == COMPACT, repr(q_of(q_on2))[:60])
# ⚠️ 开关开时压缩路径**唯一的**差别 = checkpoint 摘要的标签 [用户] → [工具结果]
#    （首跑我写成「逐字不变」是期望写错：296 字 vs 298 字正好差这 2 个字）
check('4.3b 开关开 ⇒ 压缩路径只差标签，内容一字未丢',
      q_on2.replace('[工具结果] ', '[用户] ') == q_off,
      '%d 字 vs %d 字' % (len(q_off), len(q_on2)))
check('4.4 压缩请求客户端照样拿到答复', '已完成' in raw_off, raw_off[:100])

print()
if FAILED:
    print('FAILED %d 项：' % len(FAILED))
    for n in FAILED:
        print('  - ' + n)
    sys.exit(1)
print('ALL OK')
