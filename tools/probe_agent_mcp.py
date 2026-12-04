#!/usr/bin/env python3
"""probe_agent_mcp.py —— 探针：打开 useAgent / useMcp 能不能拿到原生 TOOL_REQUEST。

⭐ 为什么值得试（2026-12-04 挖到的）：
   · 上游请求体 `metadata.configMsg` 里一直带着 `useMcp:0 / useAgent:0 / mcpNidList:[]`
   · 12-01 那 6 种实测（metadata.tools / configMsg.tools / functionCall=1）**全都没试过这三个字段**
   · 上游平台 AI 课代表页面上有「Agent调用」「MCP调用」两个开关 ⇒ 平台侧确实有这能力
   · 若能拿到 `TOOL_REQUEST` 事件 ⇒ 网关就不用「提示词逼 JSON」了

⚠️ **代价（不可撤销）**：每臂 1 条真请求 ⇒ 在课代表账号留一条删不掉的会话。
   ⇒ 默认**拒绝执行**，必须 `POLYMAS_LIVE=1` 显式放行。

⚠️ **不碰生产端口 8402**：直连上游 `cloudapi.polymas.com`，不影响正在跑的 opencode。

跑法：
    POLYMAS_LIVE=1 python3 -u tools/probe_agent_mcp.py
"""
from __future__ import annotations

import os
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, 'tools'))

import live_guard  # noqa: E402

live_guard.require_live(
    'https://cloudapi.polymas.com/chatim/v1/robot/chat',
    'useAgent/useMcp 能否拿到原生 TOOL_REQUEST 的探针',
)

import polymas_openai as G  # noqa: E402

APP = 'YGDPffRC7I'          # 网络空间安全导论课代表（今天 10:07 用的是同一个）
MODEL = 'qwen3.7-max'
QUESTION = '现在北京时间几点？请用工具查一下当前系统时间。'

ARMS = [
    ('基线  useAgent=0 useMcp=0', {}),
    ('A      useAgent=1', {'useAgent': 1}),
    ('B      useMcp=1  nid=[]', {'useMcp': 1}),
    ('C      useAgent=1 useMcp=1', {'useAgent': 1, 'useMcp': 1}),
]


def main() -> int:
    cfg = G.Config()
    src = cfg.load_credentials()
    print(f'凭证来源: {src}  | user_nid 长度 {len(cfg.user_nid)}')
    assert cfg.cookie and cfg.token and cfg.user_nid, '凭证不全'
    up = G.Upstream(cfg)
    print('=' * 72)
    print('useAgent / useMcp 探针  （每臂 1 条真请求，留一条删不掉的会话）')
    print('=' * 72)
    hits = 0
    fails: list[str] = []
    for name, patch in ARMS:
        body = up._build_chat_body(APP, QUESTION, MODEL,
                                   clean_time=time.strftime('%Y-%m-%d %H:%M:%S',
                                                             time.localtime()))
        body['metadata']['configMsg'].update(patch)
        t0 = time.time()
        evs: list[str] = []
        ans = rea = ''
        try:
            for kind, text in up._chat_events(body, 150):
                if kind == 'answer':
                    ans += text
                elif kind == 'reasoning':
                    rea += text
                else:
                    evs.append(kind)
        except Exception as e:
            evs.append('EXC:' + repr(e)[:140])
        dt = time.time() - t0
        got = 'TOOL_REQUEST' in evs or 'TOOL_RESPONSE' in evs
        # ⚠️ 请求失败（HTTP 错误/凭证问题）≠ 「没有 TOOL_REQUEST」
        failed = (not ans and not rea and not evs)
        if failed:
            print('  ⚠️ 这条臂**没有拿到任何内容** ⇒ 请求失败，不计入结论')
        hits += 1 if got else 0
        if failed:
            fails.append(name)
        print()
        print(f'[{name}]  {dt:.1f}s')
        print(f'  事件集合 : {sorted(set(evs))}')
        print(f'  TOOL_REQUEST/TOOL_RESPONSE : {"✅ 有" if got else "❌ 无"}')
        print(f'  answer {len(ans)} 字 / reasoning {len(rea)} 字')
        print(f'  answer 前 240 : {ans[:240]!r}')
    print()
    print('=' * 72)
    print(f'拿到原生工具调用事件的臂数：{hits} / {len(ARMS)}')
    if fails:
        print(f'⚠️ 请求失败（无内容）的臂：{fails} ⇒ 这些臂不能算「没有 TOOL_REQUEST」')
    print('判据：SSE 事件里出现 TOOL_REQUEST / TOOL_RESPONSE')
    return 0


if __name__ == '__main__':
    sys.exit(main())
