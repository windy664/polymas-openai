#!/usr/bin/env python3
'''test_stream_empty_guard.py —— **流式空答复保护**的离线自检（打桩上游，不触网）。

⭐ 为什么要有这条判据（2026-12-04 实测）：
   21:56:25 那轮上游 **一个字节都没给**（answer 与 reasoning 都是空），
   而流式路径**没有** `is_bad_answer` 那道判据（只有非流式有）⇒
   空答复原样给客户端 ⇒ 用户那一轮白等，且日志记成 200/ok=1。

⭐ 判据设计：
   · **期望值全部硬编码在本文件里**（纪律①：不从被测模块的常量取期望）；
     引用 `P.STREAM_EMPTY_NOTE` 只作为**一致性交叉检查**，不算期望来源。
   · 打桩上游，三种上游形态 × 开关正负向 × agent/非 agent 两条分支。
   · 判据打在**用户可见的结果**上（客户端收到了什么 + 日志记成什么）。

跑法：python3 tools/test_stream_empty_guard.py
'''
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import isolate_state  # noqa: F401,E402  —— ⭐ 必须排在 polymas_openai 前面

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = '') -> None:
    print(('  OK   ' if cond else '  FAIL ') + name + (('  ' + detail) if detail else ''))
    if not cond:
        FAILED.append(name)


# ── 期望值（**硬编码**，不取自被测模块） ──────────────────────────
NOTE = '[网关] 上游这一轮没有返回任何内容，本轮未完成；请重试。'
PROTO = ('{' + chr(34) + 'action' + chr(34) + ': ' + chr(34) + 'tool_call' + chr(34)
         + ', ' + chr(34) + 'tool' + chr(34) + ': ' + chr(34) + 'read' + chr(34)
         + ', ' + chr(34) + 'arguments' + chr(34) + ': {' + chr(34) + 'path' + chr(34)
         + ': ' + chr(34) + '/tmp/pm/x.txt' + chr(34) + '}}')
PLAIN = '循环结构的三个关键字是 for、while、do-while。'

TOOLS = [{'type': 'function', 'function': {
    'name': 'read', 'description': '读文件',
    'parameters': {'type': 'object',
                   'properties': {'path': {'type': 'string'}},
                   'required': ['path']}}}]


class StubGateway(P.Gateway):
    '''打桩网关：`resolve` 不联网，`ask_stream` 按 `events` 逐块产出。'''

    def __init__(self):  # noqa: D107  （故意不调 super().__init__ ⇒ 不建 Upstream）
        self.cfg = P.Config()
        self.cfg.api_key = ''
        self.events: list[tuple[str, str]] = []
        self.seen: list[str] = []

    def resolve(self, course: str) -> dict:
        return {'kind': 'course', 'courseId': '1',
                'courseName': '网络空间安全导论',
                'botNid': '1', 'conversationId': '1'}

    def ask_stream(self, course: str, question: str, model: str = ''):
        self.seen.append(question)
        for kind, text in self.events:
            yield kind, text


def serve(gw):
    class H(P.Handler):
        pass
    H.gw = gw

    class _Server(ThreadingHTTPServer):
        request_queue_size = 32
        daemon_threads = True
        allow_reuse_address = True

    srv = _Server(('127.0.0.1', 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return 'http://127.0.0.1:%d' % srv.server_address[1], srv


def post_stream(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url + '/v1/chat/completions',
                                 data=json.dumps(payload).encode(),
                                 headers={'Content-Type': 'application/json'})
    out = {'content': '', 'reasoning': '', 'tool_names': [], 'finish': None,
           'status': 0}
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out['status'] = r.status
            body = r.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        out['status'] = e.code
        body = e.read().decode('utf-8', 'replace')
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
                out['content'] += d['content']
            if d.get('reasoning_content'):
                out['reasoning'] += d['reasoning_content']
            for tc in d.get('tool_calls') or []:
                fn = (tc.get('function') or {}).get('name')
                if fn:
                    out['tool_names'].append(fn)
            if c.get('finish_reason'):
                out['finish'] = c['finish_reason']
    return out


def log_path() -> str:
    return os.environ['POLYMAS_LOG_FILE']


def log_count() -> int:
    try:
        with open(log_path(), encoding='utf-8') as f:
            return sum(1 for _ in f)
    except FileNotFoundError:
        return 0


def wait_last_log(prev: int, timeout: float = 5.0) -> dict:
    '''等日志多出一行（handler 在 [DONE] 之后才写 ⇒ 有竞态）。'''
    t0 = time.time()
    while time.time() - t0 < timeout:
        if log_count() > prev:
            with open(log_path(), encoding='utf-8') as f:
                lines = [x for x in f.read().splitlines() if x.strip()]
            for ln in reversed(lines):
                try:
                    rec = json.loads(ln)
                except Exception:
                    continue
                if 'status' in rec:
                    return rec
        time.sleep(0.05)
    return {}


def run_case(url, gw, *, agent: bool, events, guard: str) -> tuple[dict, dict]:
    os.environ['POLYMAS_STREAM_EMPTY_GUARD'] = guard
    gw.events = events
    payload = {'model': 'polymas', 'stream': True,
               'messages': [{'role': 'user', 'content': '测试'}]}
    if agent:
        payload['tools'] = TOOLS
    prev = log_count()
    res = post_stream(url, payload)
    rec = wait_last_log(prev)
    return res, rec


def main() -> int:
    gw = StubGateway()
    url, srv = serve(gw)
    print('== 流式空答复保护 ==')

    # ① 开关**关** + 上游完全空 + agent ⇒ 逐字保持旧行为（无说明 / 200 / ok=1）
    res, rec = run_case(url, gw, agent=True, events=[], guard='0')
    check('① 关+空+agent ⇒ 客户端无说明（保持旧行为）',
          NOTE not in res['content'], repr(res['content'][:80]))
    check('① 关+空+agent ⇒ 日志 200/ok=1（保持旧行为）',
          rec.get('status') == 200 and rec.get('ok') == 1,
          'status=%s ok=%s' % (rec.get('status'), rec.get('ok')))

    # ② 开关**开** + 上游完全空 + agent ⇒ 明说失败 + 502/ok=0
    res, rec = run_case(url, gw, agent=True, events=[], guard='1')
    check('② 开+空+agent ⇒ 客户端收到说明', res['content'] == NOTE,
          repr(res['content'][:80]))
    check('② 开+空+agent ⇒ 日志 502/ok=0',
          rec.get('status') == 502 and rec.get('ok') == 0,
          'status=%s ok=%s' % (rec.get('status'), rec.get('ok')))
    check('② 开+空+agent ⇒ error 写明 empty_answer',
          'empty_answer' in str(rec.get('error') or ''), str(rec.get('error')))

    # ③ 开关开 + 上游**只给思考** + agent ⇒ 同样判空
    res, rec = run_case(url, gw, agent=True,
                        events=[('reasoning', '我在想')], guard='1')
    check('③ 开+只有思考+agent ⇒ 客户端收到说明', res['content'] == NOTE,
          repr(res['content'][:80]))
    check('③ 开+只有思考+agent ⇒ 思考流仍在', res['reasoning'] != '',
          repr(res['reasoning'][:40]))
    check('③ 开+只有思考+agent ⇒ 日志 502', rec.get('status') == 502,
          'status=%s' % rec.get('status'))

    # ④ 开关开 + 正常 tool_call + agent ⇒ **不受影响**
    res, rec = run_case(url, gw, agent=True,
                        events=[('reasoning', '想'), ('answer', PROTO)], guard='1')
    check('④ 开+正常调用+agent ⇒ 没有说明', NOTE not in res['content'],
          repr(res['content'][:80]))
    check('④ 开+正常调用+agent ⇒ 工具照常派发', res['tool_names'] == ['read'],
          str(res['tool_names']))
    check('④ 开+正常调用+agent ⇒ finish=tool_calls', res['finish'] == 'tool_calls',
          str(res['finish']))
    check('④ 开+正常调用+agent ⇒ 日志 200/ok=1',
          rec.get('status') == 200 and rec.get('ok') == 1,
          'status=%s ok=%s' % (rec.get('status'), rec.get('ok')))

    # ⑤ 开关开 + 正常文本 + 非 agent ⇒ **不受影响**
    res, rec = run_case(url, gw, agent=False,
                        events=[('answer', PLAIN)], guard='1')
    check('⑤ 开+正常文本+非agent ⇒ 正文逐字不变', res['content'] == PLAIN,
          repr(res['content'][:80]))
    check('⑤ 开+正常文本+非agent ⇒ 日志 200/ok=1',
          rec.get('status') == 200 and rec.get('ok') == 1,
          'status=%s ok=%s' % (rec.get('status'), rec.get('ok')))

    # ⑥ 开关开 + 上游完全空 + 非 agent ⇒ 也要判空
    res, rec = run_case(url, gw, agent=False, events=[], guard='1')
    check('⑥ 开+空+非agent ⇒ 客户端收到说明', res['content'] == NOTE,
          repr(res['content'][:80]))
    check('⑥ 开+空+非agent ⇒ 日志 502/ok=0',
          rec.get('status') == 502 and rec.get('ok') == 0,
          'status=%s ok=%s' % (rec.get('status'), rec.get('ok')))

    # ⑦ 开关开 + 上游只给**空白** ⇒ 也判空（strip 语义）
    res, rec = run_case(url, gw, agent=True,
                        events=[('answer', '   ' + chr(10) + '  ')], guard='1')
    check('⑦ 开+纯空白+agent ⇒ 判空', res['content'] == NOTE,
          repr(res['content'][:80]))

    # ⑧ 缺省（不设环境变量）⇒ 等价于开
    os.environ.pop('POLYMAS_STREAM_EMPTY_GUARD', None)
    gw.events = []
    prev = log_count()
    res = post_stream(url, {'model': 'polymas', 'stream': True,
                            'messages': [{'role': 'user', 'content': '测试'}],
                            'tools': TOOLS})
    rec = wait_last_log(prev)
    check('⑧ 缺省 ⇒ 等价于开（收到说明 + 502）',
          res['content'] == NOTE and rec.get('status') == 502,
          'content=%r status=%s' % (res['content'][:40], rec.get('status')))

    # ⑨ 一致性交叉检查（**不是**期望来源，只防两边漂移）
    check('⑨ 交叉检查：模块常量与判据期望一致',
          getattr(P, 'STREAM_EMPTY_NOTE', None) == NOTE,
          repr(getattr(P, 'STREAM_EMPTY_NOTE', None)))

    srv.shutdown()
    print()
    if FAILED:
        print('FAIL %d 项: %s' % (len(FAILED), FAILED))
        return 1
    print('ALL OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
