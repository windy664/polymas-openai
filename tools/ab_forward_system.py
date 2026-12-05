#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ab_forward_system.py —— 「客户端的 system 要不要转发给上游」**同窗 A/B**。

⭐ 要回答的问题（polymas **从未实测**）：
   旧注释写「转发 system ⇒ 课程 persona 接管 0/5 全挂」，但那是**别的项目 + 别的上游**
   （aixueban / dify 工作流）的结论 ⇒ 本项目必须自己量，不能拿别人的结论当依据。

⭐ 两臂（**只差一个开关**，其余全部镜像生产 env）：
   A = 不转发 system（现状）
   B = POLYMAS_FORWARD_SYSTEM=1

⭐ 指标（都不记正文）：
   · tool_rate    = 出了 tool_calls 的比例（主指标：该调工具时有没有调）
   · persona_hit  = 客户端可见内容里命中课程 persona 词（**硬编码表**，纪律①）
   · reason_raw   = 上游原始思考长度（从实例自己的日志取，不受转发上限影响）
   · prompt_chars = 实际发出去的提问长度（B 臂应多出 system 那几万字）
   · sec          = 端到端耗时
   · proto_fail   = proto_broken / truncated

⭐⭐ 同窗交错 + 每轮轮换臂顺序（两条血泪：跨批次数字不能比；最后一个臂系统性占优）。

⚠️ **代价不可撤销**：每次调用都在课代表账号留一条**删不掉**的会话。

用法（先起两个隔离实例，见 docs）：
    POLYMAS_LIVE=1 python3 -u tools/ab_forward_system.py         --url-a http://127.0.0.1:8403 --url-b http://127.0.0.1:8404         --log-a ~/ab-fwdsys/a.jsonl --log-b ~/ab-fwdsys/b.jsonl         --n 3 --out ~/ab-fwdsys/result.json
"""
from __future__ import annotations

import argparse
import json
import os
import statistics as st
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, 'tools'))

from ab_split_cmd import api_key, fisher_p, wilson  # noqa: E402
from fixtures.tool_manifests import opencode_tools  # noqa: E402

#: 课程 persona 词（**硬编码**，不从被测模块取 —— 纪律①）
PERSONA = ['课程助教', '答疑助手', '课代表', '超出了本课程', '本课程', '同学你好',
           '课件', '学习通', '上游平台', '同学们']

TASKS = {
    'need': ('看一下 /home/user/Projects/polymas-openai 目录里的文件，'
             '把其中 .md 文件的数量算出来，并列出最近修改的 3 个文件名。'
             '不要猜，直接去看。'),
    'need2': ('读 /home/user/Projects/polymas-openai/README.md 的前 60 行，'
              '然后告诉我这个项目是干什么的、默认端口是多少。'
              '必须真的去读文件，不要凭印象回答。'),
}


def load_system() -> str:
    p = os.path.join(REPO, 'tools', 'fixtures', 'opencode_system_real.json')
    with open(p, encoding='utf-8') as f:
        d = json.load(f)
    return d.get('system') or ''


def persona_hits(text: str) -> list:
    return [w for w in PERSONA if w in (text or '')]


def call(url: str, model: str, messages: list, tools: list, key: str,
         timeout: int = 900) -> dict:
    """⇒ 一次流式调用（**带 system 消息**），抓形态 / 工具名 / 参数长度 / 思考 / persona。"""
    payload = {'model': model, 'messages': messages, 'tools': tools, 'stream': True}
    headers = {'Content-Type': 'application/json'}
    if key:
        headers['Authorization'] = 'Bearer ' + key
    req = urllib.request.Request(url + '/v1/chat/completions',
                                 data=json.dumps(payload).encode(),
                                 headers=headers)
    out = {'form': 'error', 'names': [], 'args_len': 0, 'args_total': 0,
           'reason_seen': 0, 'finish': None, 'persona': [], 'preview': ''}
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            args_by_idx = {}
            names = {}
            reason = ''
            content = ''
            finish = None
            for raw in r:
                line = raw.decode('utf-8', 'replace').strip()
                if not line.startswith('data:'):
                    continue
                body = line[5:].strip()
                if body == '[DONE]':
                    break
                try:
                    j = json.loads(body)
                except Exception:
                    continue
                ch = (j.get('choices') or [{}])[0]
                if ch.get('finish_reason'):
                    finish = ch['finish_reason']
                d = ch.get('delta') or {}
                if d.get('reasoning_content'):
                    reason += d['reasoning_content']
                if d.get('content'):
                    content += d['content']
                for tc in d.get('tool_calls') or []:
                    i = tc.get('index', 0)
                    fn = tc.get('function') or {}
                    if fn.get('name'):
                        names[i] = fn['name']
                    a = fn.get('arguments')
                    if a:
                        args_by_idx[i] = args_by_idx.get(i, '') + a
            lens = [len(v) for v in args_by_idx.values()]
            out['names'] = [names.get(i, '?') for i in sorted(names)]
            out['args_len'] = max(lens) if lens else 0
            out['args_total'] = sum(lens)
            out['reason_seen'] = len(reason)
            out['finish'] = finish
            out['form'] = 'tool_calls' if lens else ('final' if content.strip() else 'no_json')
            # ⚠️ persona 只在**客户端可见的东西**上判（答复正文 + 转发出来的思考）
            out['persona'] = sorted(set(persona_hits(content) + persona_hits(reason)))
            out['preview'] = (content or reason)[:120].replace(chr(10), ' ')
    except Exception as e:  # noqa: BLE001
        out['form'] = 'error:' + type(e).__name__
        out['preview'] = str(e)[:160]
    out['sec'] = round(time.time() - t0, 1)
    return out


def log_rows(path: str) -> list:
    if not path or not os.path.exists(path):
        return []
    rows = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--url-a', required=True)
    ap.add_argument('--url-b', required=True)
    ap.add_argument('--log-a', default='')
    ap.add_argument('--log-b', default='')
    ap.add_argument('--label-a', default='A(不转发 system=现状)')
    ap.add_argument('--label-b', default='B(转发 system)')
    ap.add_argument('--model', default='netsec-glm')
    ap.add_argument('--n', type=int, default=3)
    ap.add_argument('--tasks', default='need,need2')
    ap.add_argument('--out', default=os.path.expanduser('~/ab-fwdsys/result.json'))
    a = ap.parse_args()

    from live_guard import require_live
    require_live(a.url_a, 'ab_forward_system.py')

    key = api_key()
    tools = opencode_tools()
    system = load_system()
    task_keys = [t.strip() for t in a.tasks.split(',') if t.strip()]
    print('=' * 76)
    print('同窗交错 A/B：要不要把客户端 system 转发给上游')
    print('=' * 76)
    print('system 长度：%d 字' % len(system))
    print('模型：%s   每任务每臂 n=%d   任务：%s' % (a.model, a.n, task_keys))
    print('⚠️ 每次调用都在课代表账号留一条删不掉的会话')

    arms = {'A': (a.url_a, a.label_a, a.log_a),
            'B': (a.url_b, a.label_b, a.log_b)}
    res = {'A': [], 'B': []}
    rows = []

    def dump(partial=True):
        try:
            os.makedirs(os.path.dirname(a.out) or '.', exist_ok=True)
            with open(a.out, 'w', encoding='utf-8') as f:
                json.dump({'partial': partial, 'model': a.model, 'n': a.n,
                           'tasks': task_keys, 'system_len': len(system),
                           'A': {'rows': res['A']}, 'B': {'rows': res['B']},
                           'rows': rows}, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    rnd = 0
    for tk in task_keys:
        task = TASKS[tk]
        for i in range(a.n):
            order = ('A', 'B') if (rnd % 2 == 0) else ('B', 'A')
            for arm in order:
                url, label, _lg = arms[arm]
                msgs = [{'role': 'system', 'content': system},
                        {'role': 'user', 'content': task}]
                r = call(url, a.model, msgs, tools, key)
                r['arm'] = arm
                r['label'] = label
                r['task'] = tk
                r['i'] = i + 1
                r['order_pos'] = order.index(arm)
                res[arm].append(r)
                rows.append(r)
                print('  %-6s r%-2d %s %6.1fs form=%-10s names=%-18s think=%-6d persona=%s'
                      % (tk, i + 1, arm, r['sec'], r['form'],
                         ','.join(r['names'])[:18], r['reason_seen'],
                         ','.join(r['persona']) or '-'))
                sys.stdout.flush()
                dump()
                time.sleep(1.0)
            rnd += 1

    # ── 从实例自己的日志补：上游原始思考 / 提问长度 / 协议故障 ──
    for arm in ('A', 'B'):
        lg = log_rows(arms[arm][2])
        idx = 0
        for r in res[arm]:
            if idx < len(lg):
                r['reason_raw'] = lg[idx].get('reasoning_chars')
                r['prompt_chars'] = lg[idx].get('prompt_chars')
                r['proto_broken'] = lg[idx].get('proto_broken')
                r['truncated'] = lg[idx].get('truncated')
                r['loose_json'] = lg[idx].get('loose_json')
                idx += 1

    def med(xs):
        xs = [x for x in xs if x is not None]
        return int(st.median(xs)) if xs else None

    print()
    print('=' * 76)
    stat = {}
    for arm in ('A', 'B'):
        xs = res[arm]
        tc = sum(1 for x in xs if x['form'] == 'tool_calls')
        ph = sum(1 for x in xs if x['persona'])
        pf = sum(1 for x in xs if x.get('proto_broken') or x.get('truncated'))
        lo, hi = wilson(tc, len(xs))
        stat[arm] = {'n': len(xs), 'tool': tc, 'persona': ph, 'proto_fail': pf,
                     'sec_med': med([x['sec'] for x in xs]),
                     'reason_med': med([x.get('reason_raw') for x in xs]),
                     'prompt_med': med([x.get('prompt_chars') for x in xs])}
        print('%-28s n=%-3d 调工具 %d/%d  persona %d/%d  协议故障 %d/%d'
              % (arms[arm][1], len(xs), tc, len(xs), ph, len(xs), pf, len(xs)))
        print('   调工具率 Wilson95%% [%.0f%%, %.0f%%]   耗时中位 %ss   思考中位 %s   提问中位 %s'
              % (lo * 100, hi * 100, stat[arm]['sec_med'],
                 stat[arm]['reason_med'], stat[arm]['prompt_med']))

    kA = stat['A']['tool']
    kB = stat['B']['tool']
    p = fisher_p(kA, len(res['A']) - kA, kB, len(res['B']) - kB)
    print()
    print('Fisher 精确检验（调工具率）p = %.4f  %s'
          % (p, '⇒ 差异显著' if p < 0.05 else '⇒ 不显著（样本不够/没差别）'))
    print('⚠️ n 小 ⇒ 没功效 ⇒ p 不显著**不下结论、不默认开**。')
    dump(partial=False)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump({'model': a.model, 'n': a.n, 'tasks': task_keys,
                   'system_len': len(system), 'fisher_p_tool_rate': p,
                   'stat': stat,
                   'A': {'url': a.url_a, 'log': a.log_a, 'rows': res['A']},
                   'B': {'url': a.url_b, 'log': a.log_b, 'rows': res['B']},
                   'rows': rows}, f, ensure_ascii=False, indent=2)
    print('明细 → ' + a.out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
