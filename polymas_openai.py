#!/usr/bin/env python3
"""
polymas-openai —— 上游平台/Polymas「AI 课程中心」的 AI 学伴反代网关（参考实现）

把 polymas AI 课程中心里每门课自己的「AI 学伴 / AI 课代表」包装成一个
OpenAI 兼容接口（/v1/chat/completions），用法跟 aixueban-openai 完全一样。

⚠️ 这份是 **Python 参考实现**，用来固化「实测出来的上游契约」。
   生产建议照着它写 Rust 版（结构照搬 aixueban-openai）：
     - 本文件的 polymas/ 模块  →  src/polymas.rs
     - 本文件的 gateway/ 模块  →  src/server.rs + src/openai.rs
     - 本文件的 bad_answer()   →  src/polymas.rs 里的判据（复用 aixueban.rs 的判据表）

上游契约（全部来自 2026-11-30 的实抓，不是猜的）：

  认证：
    Authorization: <ai-poly cookie 的原始值>（**不带 "Bearer "**）
    Zhsuid:        <aic-zt-cas / aic-zhs-u cookie 的值>
    Cookie:        原样带上（部分接口要）

  课程列表：
    POST cloudapi.polymas.com/student-course/student/index/queryStudentCourse
      body {}  →  { data: { list: [ {courseId, courseName, courseType, termName, classId, ...} ] } }

  课程 → AI 学伴身份：
    GET  cloudapi.polymas.com/basic-course/agentBotCourse/getByCourseId?courseId=<id>
      → { data: { courseId, code } }        # code 就是 appCode
    POST cloudapi.polymas.com/polymasApp/user/relation/agent/queryAgentDetail
      body {"appsCode": "<code>"}
      → { data: { nid, appName, appType, appCategory, isV5, ... } }

  会话内「这个学伴是谁」：
    POST cloudapi.polymas.com/polymasApp/user/relation/new/agent/list
      body {"userNid": "<me>", "terminalType": "PC", "term": "<termId>",
            "roleTypeForPC": "PC_STUDENT", "courseId": "<courseId>"}
      → { data: [ { friendNid, friendNickName, friendUserType, appType, isV5, ... } ] }

  ★ 聊天（SSE）：
    POST cloudapi.polymas.com/chatim/v1/robot/chat
      body { appCode, userNid, question, metadata{...}, msgId }
      accept: text/event-stream
      → event: REASONING / ANSWER / OUT_COMPLETE / ERROR / TOOL_REQUEST / TOOL_RESPONSE

  ★★ metadata 的坑（实测踩出来的）：
     `metadata.configMsg` 必须带 bizCode="hike_teach_center"、model、useAgent=0。
     少了这些 ⇒ 上游回 event:ERROR 「oops~服务器开小差了」（不是「应用不存在」）。
     而 `/bot/v2/completions/chat/stream` 这条路对「AI 课代表」一律回
     「应用不存在」——**只有 AGENT 类智能体走那条路**，别混用。

════════════════════════════════════════════════════════════════════════
★★ 图谱课（courseType == "mapCourse"）—— 完全是另一套平台
════════════════════════════════════════════════════════════════════════

  课程列表里 6 门课有 2 门是 mapCourse（程序设计基础 / 高等数学I(理)），
  它们**不在 polymas 云端**，而在 upstream-web.upstream.example.com
  ⇒ 主机、鉴权、ID 空间、SSE 词汇、请求体语法全不同 ⇒ 单独一套实现。

  加密（详见 polymas_crypto.py，全部来自 base2.upstream.example.com/js/2.js 实测）：
    labc(6)  → GET  appcomm-user.upstream.example.com/…/c/has?uid=<RSA>  → rt.sl
    yxyz(p)  → RSA 公钥幂运算解出 cKey → AES-128-CBC → secretStr
    secretStr + date 放 **URL query**（实测：放 header 不通；form body 也 500）

  取 mapUid：
    POST kg-ai-run.upstream.example.com/run/gateway/t/common/course/get-course-mapUid
         ?secretStr=<…>&date=<epoch ms>     body {"courseId": "<scMapUid>"}
    → { mapUid, scMapUid, mapName, mapDesc, mapCredit, mapClassHour, … }

  ★ 聊天（SSE，Dify workflow）：
    POST kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1
      body {"secretStr": yxyz(payload), "date": …}
      payload = { query, response_mode:"streaming", taskName:"kg-qa-deepseek-R1",
                  taskType:"chat-message", user_id, conversation_id,
                  inputs:{ data_info: JSON.stringify({history_recores:"",
                              relation_id_list:[{map_uid, sc_map_uid}],
                              top_k:5, threshold:0.95}), chat_id } }
    → event: workflow_started / node_started / node_finished / message / error
      答案在 message 事件里（顶层 answer，或 data.outputs.text）

  ⚠️ history_recores **必须是字符串**：传数组 ⇒ Dify 报
     「Run failed: Output variable `history_recores` must be a string」（实测）。

用法：
    export POLYMAS_COOKIE='ai-poly=xxx; polymas-token=xxx; ...'
    export POLYMAS_TOKEN='eyJ0eXAiOiJKV1Qi...'      # = ai-poly 的值，不带 Bearer
    export POLYMAS_ZHSUID='<你的学号>'
    python3 polymas_openai.py --course 程序设计基础
    curl http://127.0.0.1:8080/v1/chat/completions -d '{"model":"polymas","messages":[{"role":"user","content":"你好"}]}'
"""
from __future__ import annotations

import argparse
import http.client
import json
import urllib.parse
import os
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import polymas_crypto
import polymas_agent as AGENT
import polymas_catalog as CATALOG
import polymas_env as ENV
import polymas_fresh as FRESH
import polymas_log as LOG
import polymas_speed as SPEED
import polymas_tokens as TOKENS


def _env_int(name: str, default: int) -> int:
    """读一个整型环境变量（非法值 ⇒ 退回默认，不炸）。"""
    try:
        v = (os.environ.get(name, "") or "").strip()
        return int(v) if v else default
    except (TypeError, ValueError):
        return default


#: ⭐⭐⭐ **流式空答复保护**（2026-12-04 实测 21:56:25 那轮）：
#:   上游那一轮 **一个字节都没给**（answer 与 reasoning 都是空），
#:   而流式路径**没有** `is_bad_answer` 那道判据（只有非流式有）⇒
#:   空答复原样给客户端 ⇒ 用户那一轮白等，且日志记成 200/ok=1。
#:   ⇒ 现在：**明说失败**（不伪装成功）+ 日志记 502/ok=0。
#:   ⚠️ 流式响应头在 try 之前就发出去了 ⇒ **不能**改 HTTP 状态码，
#:     只能写一句说明（沿用 `[上游错误]` / `TRUNCATED_CALL_NOTE` 的既有做法）。
#:   ⚠️ **缺省 = 新行为**；`POLYMAS_STREAM_EMPTY_GUARD=0` 才回退（紧急回退不用改代码）。
STREAM_EMPTY_NOTE = (
    '[网关] 上游这一轮没有返回任何内容，本轮未完成；请重试。')


def _stream_empty_guard_on() -> bool:
    '''流式空答复保护是否开启（缺省开；`POLYMAS_STREAM_EMPTY_GUARD=0` 回退）。'''
    return (os.environ.get('POLYMAS_STREAM_EMPTY_GUARD', '') or '').strip() != '0'


#: ⭐⭐⭐ **上游非答复事件不许静默丢**（2026-12-04 实测 23:34 两轮）：
#:   流式路径原来只认 answer / reasoning ⇒ 上游的 error / OUT_COMPLETE
#:   被**整个丢掉**（不进日志、不进 trace、不抛异常）⇒
#:   「上游报错」和「上游真的空流」在网关看来一模一样。
#:   ⇒ 现在：记进 trace + 日志；空答复时带进给客户端的说明里。
def _fmt_stream_events(events) -> str:
    '''把上游的**非答复**事件压成一句短文本（给日志 / 空答复说明用）。'''
    if not events:
        return ""
    parts = []
    for kind, text in list(events)[:4]:
        parts.append(str(kind) + (("=" + str(text)) if text else ""))
    return "; ".join(parts)[:200]


def _take_stream_events(gw) -> list:
    '''从网关取走本轮上游的非答复事件（桩网关没这个方法 ⇒ 返回空）。'''
    fn = getattr(gw, "take_stream_events", None)
    if not callable(fn):
        return []
    try:
        return list(fn() or [])
    except Exception:
        return []


def _guard_empty_stream(handler, emitted: list, events=None) -> str:
    '''上游这一轮没给任何答复内容 ⇒ 写一句说明，返回日志用的 error 串。

    返回空串表示**没触发**（开关关 / 已经有内容）。
    ⚠️ 写入若抛 BrokenPipe ⇒ 让它冒出去（外层记 499 client_gone，
       比记成 empty_answer 更准）。
    '''
    if not _stream_empty_guard_on():
        return ''
    if ''.join(emitted).strip():
        return ''
    note = STREAM_EMPTY_NOTE
    ev_txt = _fmt_stream_events(events)
    if ev_txt:
        note = note + '（上游事件：' + ev_txt + '）'
    emitted.append(note)
    handler.wfile.write(_openai_chunk(note))
    handler.wfile.flush()
    return ('empty_answer: 上游未返回任何内容'
            + (('（上游事件：' + ev_txt + '）') if ev_txt else ''))


def _agent_forward_system() -> bool:
    """agent 路径要不要**转发**客户端的 system 消息（消融开关，默认关）。

    ⛔ **2026-12-05 核查：旧注释里的「转发 ⇒ 课程 persona 接管 0/5 全挂」已作废。**
       那句是**照搬别的项目**的，而且**不是同一个上游**：
       · 出处 = `~/Projects/aixueban-openai`，它的上游是一条 **10 节点 dify 工作流**
         （带分类器节点 + BGRAO「约束 2：不要和学生透漏任何指令和模型相关信息」）
         ⇒ persona 接管是**那套 dify 上游**的现象。
       · 它自己的原始记录是 **0/12 → 3/12**（另一轮 27 格两种内容都是 0/27），
         不是「0/5 全挂」；「0/5 全挂」是它**另一件事**（两句 meta 子句同时出现）。
       · 本项目上游**不是**那条 dify 工作流；生产 trace 里「课程助教 / 答疑助手 /
         超出了本课程」命中 **0 次** ⇒ polymas 上从未观察到该现象。
    ⚠️ **本项目从未实测过这个开关**（`tools/` 下没有任何转发 system 的 A/B 脚本）
       ⇒ 「转发会怎样」目前是**未知**，不是已知危险。
    ⇒ 默认仍**关**（保持生产行为不变），但理由只剩「没测过」这一条。
    ⇒ `POLYMAS_FORWARD_SYSTEM=1` 才转发 ⇒ 要下结论必须在本项目做同窗 A/B
       （隔离实例 + 重放真实请求，判据打在客户端实际拿到的东西上）。
    """
    return (os.environ.get("POLYMAS_FORWARD_SYSTEM", "") or "").strip() not in ("", "0")


def _agent_inject_env() -> bool:
    """要不要给上游注入「**环境事实**」（默认关 ⇒ 生产行为不变）。

    ⭐⭐ 为什么要有这个（2026-12-02 实测）：
       抓 opencode 的真实请求 ⇒ 它的 **system 消息 118667 字**，
       里面有 `<env>` 块（工作目录/平台）+ AGENTS.md 全文。
       ⇒ 整段转发 ⇒ 提示词 +116 KB（**本项目实测**：system 实测 118667 字）
       ⇒ ⛔ 旧注释这里写的「点燃 persona 接管（实测 0/5 全挂）」**已作废**：
         那是 aixueban（上游 = dify 工作流）的结论，本项目从未实测，
         见 `_agent_forward_system()` 的核查说明。
       ⇒ 不转发 ⇒ 上游**不知道工作目录**，也不知道本机有什么已认证的工具
       ⇒ 表现：只会用相对路径 `.`；不会想到本机**已登录的 `gh`**。
       ⇒ ⇒ 折中：**只抽事实**（几百字）注入，不转发指令。
    """
    return (os.environ.get("POLYMAS_INJECT_ENV", "") or "").strip() not in ("", "0")


#: ⭐⭐⭐ **opencode 自动压缩（checkpoint 汇总）请求的固定开场白**（2026-12-05 实测）
#:   实测：8 小时 13 次（23:43 → 07:29），与主请求**并发**（晚 0.05~0.11 秒），
#:   每次 20 万字 prompt、平均 287 秒 ⇒ 今日 11 次跑完合计 52.6 分钟。
COMPACT_MARK = ("Update the existing checkpoint in the conversation above "
                "into one consolidated summary")


def _compact_lite_mode() -> bool:
    """压缩请求要不要走**轻量路径**（默认关 ⇒ 行为逐字不变）。

    ⭐ 轻量路径 = 不注入工具清单、不注入输出协议、**不解析也不派发 tool_call**。
    ⚠️ 默认关：只有 POLYMAS_COMPACT_LITE=1 才开（未验证的改动不许缺省开）。
    """
    return _env_int("POLYMAS_COMPACT_LITE", 0) > 0


def _is_compaction_request(msgs) -> bool:
    """最后一条**有正文**的 user 消息是不是 opencode 的压缩指令。"""
    try:
        for m in reversed(list(msgs or [])):
            if str(m.get("role") or "") != "user":
                continue
            t = AGENT._text_of(m) or ""
            if not t:
                continue
            return t.lstrip().startswith(COMPACT_MARK)
    except Exception:
        return False
    return False


# ─────────────────────────────── 上游常量 ───────────────────────────────

CLOUD_API = "https://cloudapi.polymas.com"
ROUTE = "https://hike-teaching-center.polymas.com/stu-hike/agent-course-hike/ai-course-center"

# ── 图谱课平台（另一套，主机/鉴权/请求体都不同）──
KG_AI_RUN = "https://kg-ai-run.upstream.example.com/run/gateway/t"
KG_DIFY = "https://kg-dify-proxy.upstream.example.com/dify/gateway/t/dify/v1"
# DeepSeek 模式（同平台另一条路，响应是 OpenAI 格式 ⇒ 天然带 reasoning_content）
# ⚠️ 实测本账号 500（业务侧未开通），代码路径已备好，见 docs §8.10
KG_DEEPSEEK_URL = ("https://kg-dify-proxy.upstream.example.com/dify/gateway/t"
                   "/deepseek/deepseek-qa-v2")
KG_ORIGIN = "https://upstream-web.upstream.example.com"
KG_MAPUID_URL = KG_AI_RUN + "/common/course/get-course-mapUid"

# ── 图谱课「AI 学伴」路（2026-12-03 实测）────────────────────────────────
#
# ⚠️ **图谱课其实有两条路，能力不同**（别混成一句「图谱课不能切模型」）：
#   ① Dify 路（kg-dify-proxy /dify/v1，taskName=kg-qa-deepseek-R1）
#      ⇒ **查课程知识库**（实测能答「4 学分 72 学时 + 10/10/20/60 考核比例」）
#      ⇒ 但 taskName 写死 ⇒ **换不了模型**。
#   ② AI 学伴路（ai-course-assistant-api /api/v4/ai-assistant/chatHome）
#      ⇒ 请求体带 model 字段 ⇒ **KIMI / 豆包 / 通义千问 / 文心一言 都能切**
#      ⇒ 但实测**不查课程知识库**（答「64 学时」而不是真值 72 学时）
#      ⇒ **拿模型多样性换课内准确性** ⇒ 默认仍走 ①。
#
# ⚠️ 两个实测踩出来的坑：
#   ① userId 必须是**数字**（CASLOGC.userId）；传 uuid ⇒ 400「Type mismatch」
#   ② conversationId 必须**每次新建**；沿用旧的 ⇒ 会串到上一门课/上一问
KG_ASSISTANT_API = "https://ai-course-assistant-api.upstream.example.com"

#: 网关模型码 → 上游 model 值
#:
#: ⚠️ 2026-12-03 **逐个实测**过的字符串白名单（干净会话 + 问「你是哪个模型」
#:    看它自称什么；同一句话各臂答案不同 ⇒ 确实命中了不同模型）：
#:      KIMI / 豆包 / DeepSeek / 通义千问 / 文心一言   ⇒ 命中（前端 value 形态）
#:      damingbai / deepseek                          ⇒ 命中（这两个 id 也认）
#:      kimi / tongyi / wenxin（id 形态）             ⇒ **不认** ⇒ 静默降级成通用模型
#:      bot                                           ⇒ 平台通用机器人（不切模型）
#:      其它任意串（如 glm-5.3）                      ⇒ **不报错但静默降级**
#:      ⇒ 「大明白 4.0」只能靠 id `damingbai` 命中（它的 value 与 DeepSeek 相同）
KG_ASSISTANT_MODELS = {
    "kg-kimi": "KIMI",
    "kg-doubao": "豆包",
    "kg-tongyi": "通义千问",
    "kg-wenxin": "文心一言",
    "kg-deepseek": "DeepSeek",
    # 「大明白 4.0」= 平台自研档（教师端 thinkingText「深度思考」，
    # 与「DeepSeek」的「深度思考(R1)」不是一回事）⇒ 只能靠 id 命中
    "kg-damingbai": "damingbai",
    # 平台通用机器人（不切模型 ⇒ 回答不针对某个模型）
    "kg-bot": "bot",
}


def kg_assistant_models() -> list[dict]:
    """图谱课「AI 学伴」路的模型清单（⚠️ **不查课程知识库**，不是等价替代）。"""
    return [{"modelCode": code,
             "modelName": f"{val}（图谱课·AI 学伴路）",
             "reasoningEffort": "",
             "kind": "kg"}
            for code, val in KG_ASSISTANT_MODELS.items()]

# 上游给 AI 课代表用的系统提示词（照抄前端，抓包得到的）
SYSTEM_PROMPT = (
    "请先抓取用户核心问题，用口语化表达直接回应，不绕弯；需补充时用简单例子或通俗语言说明、"
    "避免专业术语，整体语气像朋友聊天般亲切自然，内容精简，让用户易懂且沟通轻松。"
)

#: ⭐⭐⭐ 上游 metadata.prompt（= 平台给「AI 课代表」的人设提示词）可切换（2026-12-05）
#:   现状是**照抄前端抓包**来的（见 docs/设计.md）⇒ 本网关是给 opencode 用的反代，
#:   课代表人设对用途无益；实测它会让模型在「有后台任务待办」的轮次选 action=final
#:   （2026-12-05：待办轮 22 轮里 5 次 final，模型思考流逐字引用了这句提示词）。
#:
#:   取值（**读环境变量的时刻 = 每次构造 body 时** ⇒ A/B 两臂可以各用各的）：
#:     · 不设 / 空 / persona / default  ⇒ **现状逐字不变**（缺省）
#:     · task                          ⇒ 任务导向的中性提示
#:     · custom:<文本>                  ⇒ 用你给的文本
#:     · 其它任何值                     ⇒ **一律当现状**（写错不会误改行为）
SYSTEM_PROMPT_ENV = "POLYMAS_SYSTEM_PROMPT"
TASK_PROMPT = (
    "本轮以当前任务为准：若对话记录里有未完成的任务，直接继续执行下一步；"
    "只有任务确实完成时才给最终答复。"
)


def _system_prompt() -> str:
    """⇒ 这一轮发给上游的 metadata.prompt（缺省 = 现状逐字不变）。"""
    v = (os.environ.get(SYSTEM_PROMPT_ENV) or "").strip()
    if not v:
        return SYSTEM_PROMPT
    low = v.lower()
    if low in ("task", "task_first", "1", "on", "true", "yes"):
        return TASK_PROMPT
    if low.startswith("custom:"):
        return v[len("custom:"):].strip() or SYSTEM_PROMPT
    return SYSTEM_PROMPT
BIZ_CODE = "hike_teach_center"

#: ⭐ **trace 文件大小上限**（2026-12-04）
#:   入站留证会把 system 全文 + 整个 messages 写进来
#:   ⇒ 实测**一次请求约 2.3 MB**（571 条消息的会话）⇒ 32 MB 只够十几轮
#:   ⇒ 默认 256 MB（约 100 轮）⇒ 超上限转成 upstream.jsonl.1（只留一代）
#:   ⇒ 可用环境变量 POLYMAS_TRACE_MAX_BYTES 调
TRACE_MAX_BYTES = int(os.environ.get("POLYMAS_TRACE_MAX_BYTES")
                      or 256 * 1024 * 1024)
DEFAULT_MODEL = "deepseek-v4.1-flash"


def _tool_floor() -> float:
    """⇒ agent 泳道的**工具调用率门槛**（0 = 关闭）。

    ⭐⭐⭐ 为什么需要（2026-12-03 实测）：
       快档里最快的 Doubao-Seed-2.0-mini（1.87s）**工具调用率只有 67%**
       ⇒ 它会自己答了而不按协议调工具 ⇒ **agent 循环直接断**。
       ⇒ 光按速度挑会把 agent 请求派给最不合规的那个 ⇒ 要一道门槛。
       ⚠️ 默认 0（关）⇒ 生产行为不变；开的话建议 0.7
       （别设太严：模型「判断不需要工具」也会被算成不合规）。
    """
    try:
        return float((os.environ.get("POLYMAS_TOOL_FLOOR") or "0").strip() or 0)
    except Exception:
        return 0.0


# ── ⭐⭐⭐ agent 泳道接管（2026-12-04 用户要求「所有 agent 泳道走独立模型」）──
#:
#: ⛔ **默认关** ⇒ 行为与改动前**逐字一致**（生产不变）。
#:
#: 只有两档：
#:   off = 现在：客户端指定了 ⇒ 就用它；没指定（auto）⇒ 按泳道选
#:   1   = **只把 agent 轮次分出去**：这一轮**真的在用工具**（客户端历史里有
#:         工具轨迹）⇒ 走泳道快档模型；**纯问答轮仍用你指定的模型**
#:
#: ⛔ **不做「全量」档**（2026-12-04 用户明确否决）：
#:    「全量」= 连**纯问答轮**也换成别的模型 ⇒「我选了这个模型，
#:    结果变成全是别的模型」⇒ **不做**。
#:    ⇒ 想要「问答用我选的、agent 用别的」，就是这一档。
#:
#: ⚠️ **为什么 12-03 回退过一次**（commit a073d52）：
#:   「agent 泳道独立」曾把**纯问答轮**也换成快档模型
#:   （用户反馈「我选了 netsec-glm 却在用 qwen」）
#:   ⇒ 根因：opencode **每轮都带 tools** ⇒ 请求层分不出「问答」与「工具调用」。
#: ⇒ 这次补上**缺失的判据**：客户端历史里**有没有工具轨迹**
#:   （role=tool 消息 或 assistant.tool_calls）⇒ 分得出「这轮在干活」还是「在问答」。
#:
#: ⭐ **披露**（不许静默换模型）：接管时日志记 auto=2，
#:   且同一条记录里同时有 model=（客户端指定的）与 upstream=（实际用的）。
AGENT_LANE_MODEL_ENV = "POLYMAS_AGENT_LANE_MODEL"


def _agent_lane_mode() -> str:
    """⇒ agent 泳道接管模式：**off**（不接管）/ **1**（只在用工具的轮次接管）。

    ⛔ **没有「全量」档**（2026-12-04 用户明确否决）：
       「全量」= 连**纯问答轮**也换成别的模型
       ⇒ 「我选了这个模型，结果变成全是别的模型」⇒ **不做**。
    ⛔ 未知值一律当 off ⇒ 写错/过时的写法**不会误开**。
    """
    v = (os.environ.get(AGENT_LANE_MODEL_ENV) or "0").strip().lower()
    if v in ("1", "on", "true", "yes"):
        return "tool-history"
    return "off"


CLEAN_TIME_ENV = "POLYMAS_CLEAN_TIME"


def _clean_time_mode() -> str:
    """⇒ 上游会话游标（cleanTime）模式：**off** / **agent** / **always**。

    ⭐⭐⭐ **为什么需要**（2026-12-04 实测，见
       docs/清除记忆与新对话机制-2026-12-04.md）：
       平台按 (账号, 课程) 维持一个**默认会话** ⇒ 上游能看到**我们没发的那部分历史**
       （实测：生产 trace 里 **87.5%** 的 reasoning 在回顾另一个任务
        —— kaggle / CXR / 上传 / 训练；上游自己都困惑「我是课代表还是在做比赛」）。
       ⇒ 而 opencode 这类客户端**每轮都重发全量历史** ⇒ 上游那份历史纯属**冗余+污染**。
       ⇒ 带 metadata.configMsg.cleanTime = <本地时间戳> ⇒ 上游丢弃该时刻之前的上下文
       （**已实测**：带了就答「这是我们的第一次对话」；不带就 87.5% 在回顾旧任务）。

    - **off**    ：完全不带（**默认** ⇒ 生产行为逐字不变）
    - **agent**  ：**只给 agent 轮次**带（客户端自己带全量历史 ⇒ 上游那份是冗余的）
    - **always** ：所有轮次都带（⚠️ 纯问答轮也会失忆 ⇒ 慎用）

    ⛔ 未知值一律当 off ⇒ 手滑写错开关名**不会误改行为**。
    """
    v = (os.environ.get(CLEAN_TIME_ENV) or "").strip().lower()
    return v if v in ("off", "agent", "always") else "off"


def _now_stamp() -> str:
    """本地时间戳字符串 YYYY-MM-DD HH:MM:SS（**与平台前端同格式**）。

    ⭐ 平台那个函数（common-BUphgn85.js 的 In()）是
       getFullYear/Month+1/Date + Hours/Minutes/Seconds（本地时区、补零）
       ⇒ 与 strftime("%Y-%m-%d %H:%M:%S") 逐字一致。
    """
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())


def _has_tool_history(msgs: Any) -> bool:
    """⇒ 客户端这一轮**真的在用工具**吗？

    ⭐ 判据（2026-12-04）：历史里有 role=tool 消息 或 assistant 带 tool_calls
    ⇒ 这轮是「agent 干活」的延续 ⇒ 泳道接管合理；
    ⇒ 反之（只有 system/user）⇒ 更像是**纯问答轮** ⇒ 不该被换模型。
    """
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        if str(m.get("role") or "") == "tool":
            return True
        if m.get("tool_calls"):
            return True
    return False

# ⭐⭐ **扁平模型别名**（给 opencode 这类「model id 不能带 `/`」的客户端用）
#
#   opencode 的 model 字段是 `<provider>/<modelId>` ⇒ `<modelId>` 里**不能有 `/`**
#   ⇒ 「课程 + 上游模型」这种组合没法用 `课程/模型` 表达 ⇒ 用单段别名。
#   ⇒ 网关侧在这里翻译回标准写法 `课程/模型`。
#
# ⚠️ **谁能切模型**（实测 2026-12-01）：
#   · **4 门课代表**（hikeAiCourse）⇒ 各自的 `/chatim/v1/robot/model/properties`
#     返回**完全相同的 10 个上游模型** ⇒ 全都能切。
#   · **2 门图谱课**（mapCourse）⇒ **两条路，能力不同**（2026-12-03 实测）：
#     · Dify 路（课程问答）：taskName **固定 `kg-qa-deepseek-R1`**
#       （实测前端 bundle 里 `kg-qa-*` 只有这一个变体；其它 taskName 是
#       「AI翻译 / AI SUMMARY / 慕课引导式学习」等**别的功能**）
#       ⇒ **查课程知识库，但换不了模型**。
#     · AI 学伴路：请求体带 `model` ⇒ **KIMI/豆包/通义/文心都能切**
#       ⇒ **能换模型，但不查课程知识库**（实测答「64 学时」而不是真值 72 学时）。
#     ⇒ 别再用「图谱课不能切模型」一句话概括。
#
#   别名是**给客户端看的入口**，不是课程清单 ⇒ 加课/加模型只改下面两张表。
COURSE_ALIAS_PREFIX = {
    "网络空间安全导论": "netsec",
    "思想道德与法治": "ideology",
    "国家安全教育": "security",
    "职业生涯规划": "career",
    "程序设计基础": "cs",
    "高等数学I": "math",
}

# ⭐ 可切模型的课（= 4 门课代表）⇒ 图谱课不进这张表
SWITCHABLE_COURSE_ALIASES = {
    "网络空间安全导论": "netsec",
    "思想道德与法治": "ideology",
    "国家安全教育": "security",
    "职业生涯规划": "career",
}

# ⭐ 组合别名用**短后缀** ⇒ 别名短、好记、opencode 列表也好读
COMBO_MODEL_ALIASES = {
    "glm": "glm-5.3",
    "qwen": "qwen3.8-max",
    # ⭐⭐ qwen37 = 大上下文 agent 的实测最优（2026-12-03 分桶实测）：
    #   桶3（同 prompt 规模）：qwen3.7-max 27.6s / tool_ok 81.8%
    #                        qwen3.8-max 76.4s / tool_ok 95.0%
    #                        glm-5.3     407.0s / tool_ok 75.8%
    #   ⇒ tool_calls 用它（协议活，不是知识活）；旧别名 qwen 保持原语义不动。
    "qwen37": "qwen3.7-max",
    "doubao": "Doubao-Seed-2.1-pro",
}


# ⭐ 图谱课（mapCourse）的 **AI 学伴路**组合别名（2026-12-03）
#    ⚠️ 这些模型**不查课程知识库** ⇒ 跟课代表课的组合别名不是一回事。
KG_COURSE_ALIASES = {
    "程序设计基础": "cs",
    "高等数学I": "math",
}
KG_COMBO_MODEL_ALIASES = {
    "kimi": "kg-kimi",
    "doubao": "kg-doubao",
    "tongyi": "kg-tongyi",
    "wenxin": "kg-wenxin",
    "deepseek": "kg-deepseek",
}


def _build_model_aliases() -> dict[str, str]:
    """按上表生成别名表：单门课 + 「课代表课 × 上游模型」组合。"""
    a: dict[str, str] = {}
    for course, prefix in COURSE_ALIAS_PREFIX.items():
        a[prefix] = course
    for course, prefix in SWITCHABLE_COURSE_ALIASES.items():
        for suffix, model in COMBO_MODEL_ALIASES.items():
            a[f"{prefix}-{suffix}"] = f"{course}/{model}"
    for course, prefix in KG_COURSE_ALIASES.items():
        for suffix, model in KG_COMBO_MODEL_ALIASES.items():
            a[f"{prefix}-{suffix}"] = f"{course}/{model}"
    return a


MODEL_ALIASES = _build_model_aliases()


# ─────────────────────────────── 配置 ───────────────────────────────

# ⭐ 凭证来源：本地 cookie 文件（默认）⇒ 环境变量 ⇒ 上游平台 sidecar 自动拉取
#
# 为什么要有第 3 条：polymas 会话的**服务端过期**比 JWT 的 exp 还早
#（实测：11:46 还能用，19:23 同一串 cookie 一律 401，而 CAS 票据的 exp 还没到）
# ⇒ 手工贴 cookie 迟早失效。
#
# 上游平台 sidecar（zhihuishu-sidecar）**本来就在跑**（宿舍服务器 223），
# 它每天自动登录上游平台并把 cookie 写进 `data/cookies.json` ⇒ 那边一直有新鲜的
# `ai-poly` / `zhs-jt-cas`。直接从那儿取，比问用户要 cookie 靠谱。
#
# 环境变量：
#   POLYMAS_COOKIE_FILE  cookie JSON 路径（默认 ~/.local/share/polymas-openai/cookies.json）
#   POLYMAS_SIDECAR_SSH  从哪台机器拉（默认 sidecar@192.0.2.10）
#   POLYMAS_SIDECAR_CONTAINER  sidecar 容器名（默认 ru41-sidecar）

DEFAULT_COOKIE_FILE = os.path.expanduser(
    "~/.local/share/polymas-openai/cookies.json")
DEFAULT_SIDECAR_SSH = "sidecar@192.0.2.10"
# ⚠️ 容器名**变过**（2026-11-30 实测）：原 `clever_cannon` 已不存在，
#    现在叫 `ru41-sidecar` ⇒ 写死旧名会让「自动续期」静默失效
#    （fetch_sidecar_cookies 拿不到就返回 {}，而网关只在真正 401 时才重拉）。
# ⇒ 默认给**新名**，同时把旧名留在候选里（同一台机器上换回去也不至于断）。
DEFAULT_SIDECAR_CONTAINER = "ru41-sidecar"
SIDECAR_CONTAINER_CANDIDATES = ("ru41-sidecar", "clever_cannon")

# 从 sidecar cookie jar 里要哪几个
WANTED_COOKIES = ("ai-poly", "polymas-token", "zhs-jt-cas", "jt-cas",
                   "AI-POLY-UINFO", "CASLOGC", "aic-zhs-u", "polymas_locale",
                   "hike-polymas-identity")


def load_cookie_file(path: str) -> dict:
    """读本地 cookie 文件（两种格式都吃：{name: value} 或 Playwright 的 [{name,value}]）。"""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    if isinstance(raw, dict):
        return {k: v for k, v in raw.items() if isinstance(v, str)}
    if isinstance(raw, list):
        return {c["name"]: c.get("value", "") for c in raw
                if isinstance(c, dict) and "name" in c}
    return {}


def fetch_sidecar_cookies(ssh: str, container: str) -> dict:
    """从上游平台 sidecar 容器里捞 cookie（那边一直在自动登录）。

    ⚠️ 容器名会变（2026-11-30：`clever_cannon` → `ru41-sidecar`）
       ⇒ 指定的容器名拿不到时，**自动试候选名**，
          别让「自动续期」因为改了个容器名就静默失效。
    """
    import subprocess

    py = (
        'import json;d=json.load(open("/app/data/cookies.json"));'
        f'keep={sorted(WANTED_COOKIES)!r};'
        'print(json.dumps({c["name"]:c.get("value","") for c in d '
        'if c.get("name") in keep}, ensure_ascii=False))'
    )
    names = [container] + [c for c in SIDECAR_CONTAINER_CANDIDATES
                           if c != container]
    for name in names:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
               "-o", "StrictHostKeyChecking=no", ssh,
               f"docker exec {name} python3 -c {json.dumps(py)}"]
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
        except (OSError, subprocess.SubprocessError):
            continue
        txt = out.stdout.strip()
        if not txt:
            continue
        try:
            m = json.loads(txt)
        except ValueError:
            continue
        if m.get("ai-poly"):
            if name != container:
                print(f"[polymas] ⚠️ sidecar 容器 {container} 不存在，已改用 {name}")
            return m
    return {}


class Config:
    def __init__(self) -> None:
        self.cookie_file = os.environ.get("POLYMAS_COOKIE_FILE", DEFAULT_COOKIE_FILE)
        self.sidecar_ssh = os.environ.get("POLYMAS_SIDECAR_SSH", DEFAULT_SIDECAR_SSH)
        self.sidecar_container = os.environ.get("POLYMAS_SIDECAR_CONTAINER",
                                               DEFAULT_SIDECAR_CONTAINER)
        self.cookie = os.environ.get("POLYMAS_COOKIE", "").strip()
        self.token = os.environ.get("POLYMAS_TOKEN", "").strip()
        self.zhsuid = os.environ.get("POLYMAS_ZHSUID", "").strip()
        # 图谱课平台用 CAS 票据鉴权（Authorization: <jt-cas 原始值>，不带 Bearer）
        self.cas_token = os.environ.get("POLYMAS_CAS_TOKEN", "").strip()
        self.addr = os.environ.get("POLYMAS_ADDR", "127.0.0.1:8080")
        self.model_name = os.environ.get("POLYMAS_MODEL", "polymas")
        # ⭐⭐ **API key 鉴权**（沿用 aixueban-openai 的做法）：
        #   - 设了 `POLYMAS_API_KEY` ⇒ 请求必须带 `Authorization: Bearer <key>`
        #   - **空串 / 没设 ⇒ 不校验**（保持原有行为，向后兼容）
        # ⚠️ 为什么需要：网关持有**真实课程凭证**，没鉴权 = 任何能访问到端口的
        #   进程都能以你的课代表身份随便问。配到 opencode 时更是必须走 key。
        self.api_key = (os.environ.get("POLYMAS_API_KEY", "") or "").strip() or None
        self.timeout = int(os.environ.get("POLYMAS_TIMEOUT", "120"))
        # ⭐⭐⭐ **大上下文用更长的读超时**（2026-12-02 夜，真实流量实测驱动）
        #   ⚠️ 上面的 120 秒是**socket 读超时**（两次读之间的间隔），不是总时长。
        #   实测：18 万字 prompt 下上游**单次静默达 161.6 秒**
        #        （那次请求 think 222.8s + 静默 161.6s ⇒ 客户端 2.7 分钟收不到字）
        #   ⇒ 120 < 161.6 ⇒ **必然撞**「The read operation timed out」
        #      （TLS 读超时在 Python 3.14 下的原文；网关拼成 [上游错误] … 发给客户端）
        #   ⇒ 大上下文（≥ timeout_long_chars）改用 timeout_long。
        self.timeout_long = int(os.environ.get("POLYMAS_TIMEOUT_LONG", "600"))
        #: 超过多少字符算「大上下文」
        self.timeout_long_chars = int(os.environ.get("POLYMAS_TIMEOUT_LONG_CHARS", "60000"))
        # 图谱课（Dify workflow）一次要 10~300 秒 ⇒ 单独给个更长的上限
        # ⚠️ **必须比客户端超时更长**（2026-11-30 并发测试发现的）：
        #    网关超时 = 客户端超时 ⇒ 网关的 socket.timeout 和客户端的读超时
        #    **同时**到 ⇒ 客户端看到的是「连接被切断」，而不是网关返回的
        #    明确错误 JSON ⇒ 排查时完全看不出是哪边超时。
        #    ⇒ 网关留 2 倍余量：网关先超时 ⇒ 能返回结构化错误。
        self.kg_timeout = int(os.environ.get("POLYMAS_KG_TIMEOUT", "600"))
        self.user_nid = os.environ.get("POLYMAS_USER_NID", "").strip()
        # trace 目录（**默认关**）：设了就把**上游原文**落盘，
        # 用来判定「网关有没有改写/截断上游产物」——
        # ⭐ 在线比对「网关返回 vs 另一次直连」是**不行**的：上游 LLM 同一个
        #   prompt 两次调用就能差 40%+（实测 jaccard 0.15~0.53）⇒ 只能拿到
        #   统计性结论。落盘上游原文 ⇒ 同一个响应逐字节比对 ⇒ 决定性结论。
        self.trace_dir = os.environ.get("POLYMAS_TRACE_DIR", "").strip()
        # schoolId：课程列表接口**必填**（发 {} 只会回 6 门，缺 3 门翻转课）
        # ⇒ 运行时从「用户详情」取，不写死（换学校/换账号就失效）
        self.school_id = os.environ.get("POLYMAS_SCHOOL_ID", "").strip()
        self.cred_source = "env"

    # ── 超时选择 ──
    def timeout_for(self, prompt_chars: int) -> int:
        """⇒ 按 prompt 规模给**读超时**（大上下文给更长的）。

        ⭐ 依据（2026-12-02 真实流量）：
           6 千字 ⇒ 上游 3~6 秒；18 万字 ⇒ 单次静默可达 161.6 秒
           ⇒ 短上下文保持 120s（上游挂了要**快速失败**），
             长上下文放宽到 600s（否则必超时）。
        """
        try:
            n = int(prompt_chars or 0)
        except Exception:
            n = 0
        return self.timeout_long if n >= self.timeout_long_chars else self.timeout

    # ── 凭证装载（三级来源）──
    def load_credentials(self) -> str:
        """返回凭证来源说明；装不上就报错。"""
        if self.cookie and self.token:
            self.cred_source = "env"
            self._fill_from_mapping({})
            return "环境变量"

        # 2) 本地 cookie 文件
        m = load_cookie_file(self.cookie_file)
        if m.get("ai-poly"):
            self._fill_from_mapping(m)
            self.cred_source = f"file:{self.cookie_file}"
            return f"cookie 文件 {self.cookie_file}"

        # 3) sidecar（顺带把 cookie 落盘，下次不用再拉）
        m = fetch_sidecar_cookies(self.sidecar_ssh, self.sidecar_container)
        if m.get("ai-poly"):
            try:
                os.makedirs(os.path.dirname(self.cookie_file), exist_ok=True)
                with open(self.cookie_file, "w", encoding="utf-8") as f:
                    json.dump(m, f, ensure_ascii=False)
                os.chmod(self.cookie_file, 0o600)
            except OSError:
                pass
            self._fill_from_mapping(m)
            self.cred_source = f"sidecar:{self.sidecar_ssh}"
            return f"sidecar {self.sidecar_ssh}（已缓存到 {self.cookie_file}）"

        raise SystemExit(
            "拿不到 polymas 凭证。三条路任选其一：\n"
            "  1) 设环境变量 POLYMAS_COOKIE / POLYMAS_TOKEN / POLYMAS_ZHSUID\n"
            f"  2) 把 cookie 放到 {self.cookie_file}\n"
            f"  3) 让上游平台 sidecar 在跑（{self.sidecar_ssh}:{self.sidecar_container}）\n"
            "     —— 它每天自动登录上游平台，cookie 一直新鲜")

    # ── schoolId（课程列表接口必填）──
    def _fetch_school_id(self) -> str:
        """运行时取 schoolId（换学校/换账号都自适应，不写死）。

        ⚠️ 实测（2026-11-30）：`/user/user/v2/get-current-user-detail`
        的 `data.schoolCertificationNid` 就是课程列表要的那个 schoolId
        （本账号 = T8jSn8owuK = <SCHOOL>）。
        ⚠️ **不发这个 body ⇒ 课程列表只回 6 门**（少 3 门翻转课）。

        ⚠️⚠️ **凭证过期时不能静默返回空**（2026-11-30 实测踩到）：
           会话作废 ⇒ 这个接口 401 ⇒ school_id="" ⇒ 课程列表回 **0 门**
           ⇒ 用户看到的是「这门课没有 AI 学伴」，而真因是**凭证过期**。
           ⇒ 这里显式续期一次；续不上就抛明确错误。
        """
        def _call() -> dict:
            status, _, raw = _urllib_post(
                CLOUD_API + "/user/user/v2/get-current-user-detail", {},
                {"Cookie": self.cookie, "Authorization": self.token,
                 "Zhsuid": self.zhsuid,
                 "Content-Type": "application/json;charset=UTF-8",
                 "Origin": "https://hike-teaching-center.polymas.com"},
                30)
            try:
                return json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                return {}

        d = _call()
        if d.get("code") != 200:
            # 会话可能过期 ⇒ 续期（含浏览器换发）后重试
            if refresh_credentials(self) and self.school_id:
                return self.school_id
            try:
                d = _call()
            except Exception:
                d = {}
        return str((d.get("data") or {}).get("schoolCertificationNid") or "")

    def _fill_from_mapping(self, m: dict) -> None:
        if not self.cookie and m:
            self.cookie = "; ".join(f"{k}={v}" for k, v in m.items()
                                    if k not in ("AI-POLY-UINFO",))
        if not self.token:
            self.token = m.get("ai-poly", "")
        if not self.user_nid:
            self.user_nid = _jwt_field(m.get("ai-poly", ""), "userNid") \
                or _jwt_field(m.get("ai-poly", ""), "loginId")
        if not self.zhsuid:
            # ⚠️ sidecar 的 cookie jar 里**没有** aic-zhs-u 这个 cookie
            #    ⇒ 从 AI-POLY-UINFO 的 userId 推（就是学号）
            self.zhsuid = _uinfo_field(m.get("AI-POLY-UINFO", ""), "userId") \
                or m.get("aic-zhs-u", "")
        if not self.user_nid:
            self.user_nid = _uinfo_field(m.get("AI-POLY-UINFO", ""), "nid")
        if not self.cas_token:
            # 图谱课平台（kg-ai-run / kg-dify-proxy）的 Authorization 用 CAS 票据
            self.cas_token = (m.get("zhs-jt-cas") or m.get("jt-cas") or "")
        if not self.cas_token and self.cookie:
            self.cas_token = _cookie_value(self.cookie, "zhs-jt-cas") \
                or _cookie_value(self.cookie, "jt-cas")
        if not self.school_id:
            # CASLOGC 里没有 schoolId ⇒ 运行时从「用户详情」取
            # （实测：/user/user/v2/get-current-user-detail → schoolCertificationNid）
            self.school_id = self._fetch_school_id()

    def validate(self) -> None:
        missing = [k for k, v in (("POLYMAS_COOKIE", self.cookie),
                                  ("POLYMAS_TOKEN", self.token),
                                  ("POLYMAS_ZHSUID", self.zhsuid)) if not v]
        if missing:
            raise SystemExit(
                "缺环境变量：" + ", ".join(missing) +
                "\n  POLYMAS_COOKIE  = 浏览器里 polymas.com 的完整 cookie 串"
                "\n  POLYMAS_TOKEN   = ai-poly cookie 的**原始值**（不要加 Bearer）"
                "\n  POLYMAS_ZHSUID  = aic-zhs-u cookie 的值")


def trigger_sidecar_session_refresh(ssh: str, container: str) -> bool:
    """让 sidecar 用**浏览器**走一遍 polymas SSO，换发新的 `ai-poly`。

    ⚠️⚠️ **这是 polymas 会话过期的唯一解**（2026-11-30 实测）：
       polymas 的 `ai-poly` **服务端过期比 JWT 的 exp 还早** ⇒
       cookie 文件里的值**没过期但已作废**（服务端回 401「拒绝访问，未登录」）。
       ⇒ **光从 cookie jar 拉一份是没用的**（拉出来还是那个作废的值）。
       ⇒ 必须让浏览器重新走 SSO（`jt-cas` 还有效 ⇒ 静默换发新 `ai-poly`）。

    ⇒ 固化在 sidecar 的 `scripts/refresh_polymas_session.py`
       （`scripts/` 是 bind mount ⇒ 改完重启容器即生效）。
    ⚠️ 慢：要起浏览器 ⇒ **只在真的 401 时才调**（约 30～60 秒）。
    """
    import subprocess

    inner = ("cd /app && timeout 200 xvfb-run -a "
             "python3 -u /scripts/refresh_polymas_session.py")
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           "-o", "StrictHostKeyChecking=no", ssh,
           f"docker exec {container} sh -c {json.dumps(inner)}"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"[polymas] sidecar 会话刷新失败：{e}")
        return False
    ok = "[refresh] 已写回" in (out.stdout or "")
    print(f"[polymas] sidecar 会话刷新：{'✅ 已换发' if ok else '❌ 失败'}")
    return ok


def credentials_valid(cfg: "Config") -> bool:
    """验活：打一个最轻的接口。False = 会话已作废。"""
    try:
        status, _, raw = _urllib_post(
            CLOUD_API + "/user/user/v2/get-current-user-detail", {},
            {"Cookie": cfg.cookie, "Authorization": cfg.token,
             "Zhsuid": cfg.zhsuid,
             "Content-Type": "application/json;charset=UTF-8",
             "Origin": "https://hike-teaching-center.polymas.com"}, 20)
        d = json.loads(raw.decode("utf-8", "replace"))
        return d.get("code") == 200
    except Exception:
        return False


def refresh_credentials(cfg: Config) -> bool:
    """凭证过期 ⇒ 重新拿一份（必要时让 sidecar 用浏览器换发）。

    ⚠️ polymas 会话的**服务端过期**比 JWT 的 exp 还早 ⇒ 只能靠「重新走一遍
    浏览器 SSO」续命，没有「用旧 cookie 重算」这条路。

    （两套上游共用：polymas 云端和图谱课平台都靠这份 cookie。）
    """
    with _REFRESH_LOCK:
        m = fetch_sidecar_cookies(cfg.sidecar_ssh, cfg.sidecar_container)
        if not m.get("ai-poly"):
            return False
        _apply_cookies(cfg, m)
        if credentials_valid(cfg):
            return True
        # ⚠️ cookie jar 里的值已作废 ⇒ 让 sidecar 用浏览器走 SSO 换发
        if not trigger_sidecar_session_refresh(cfg.sidecar_ssh,
                                               cfg.sidecar_container):
            return False
        m = fetch_sidecar_cookies(cfg.sidecar_ssh, cfg.sidecar_container)
        if not m.get("ai-poly"):
            return False
        _apply_cookies(cfg, m)
        return credentials_valid(cfg)


def _apply_cookies(cfg: Config, m: dict) -> None:
    """把一份 cookie 映射写进 cfg + 落盘（原子写）。"""
    try:
        os.makedirs(os.path.dirname(cfg.cookie_file), exist_ok=True)
        # ⚠️ **原子写**：先写临时文件再 rename ⇒ 读方不会看到半截文件
        #    （并发续期时尤其重要：多个请求同时 401 ⇒ 同时写）
        tmp = cfg.cookie_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, cfg.cookie_file)
    except OSError:
        pass
    cfg.cookie = "; ".join(f"{k}={v}" for k, v in m.items()
                           if k not in ("AI-POLY-UINFO",))
    cfg.token = m.get("ai-poly", "")
    if m.get("aic-zhs-u"):
        cfg.zhsuid = m["aic-zhs-u"]
    if m.get("zhs-jt-cas") or m.get("jt-cas"):
        cfg.cas_token = m.get("zhs-jt-cas") or m.get("jt-cas")
    cfg.cred_source = f"sidecar:{cfg.sidecar_ssh}"


# ── 凭证续期锁（所有实例共享：见 refresh_credentials 的说明）──────────────
_REFRESH_LOCK = threading.Lock()


# ─────────────────────────────── HTTP 小工具 ───────────────────────────────


def _urllib_post(url: str, body: dict | None, headers: dict, timeout: int, raw: bool = False):
    """用 stdlib 发 POST，返回 (status, headers, bytes)。"""
    import urllib.request
    import urllib.error

    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    # ⚠️ urllib 只允许 ASCII header ⇒ 非 ASCII 的 header 值（中文 cookie 值）必须编码
    safe = {k: (v.encode("latin-1", "replace").decode("latin-1") if _non_ascii(v) else v)
            for k, v in headers.items()}
    req = urllib.request.Request(url, data=data, headers=safe, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


def _non_ascii(s: str) -> bool:
    return any(ord(c) > 127 for c in s)


def _is_auth_expired(d: dict) -> bool:
    """polymas 会话过期的两种表现。

    ⚠️ 实测（2026-11-30 19:23）：JWT 没到 exp，但服务端已经不给用了
    ⇒ 回 `{"code":401,"msg":"拒绝访问，未登录!"}`。
    """
    if not isinstance(d, dict):
        return False
    if d.get("code") in (401, "401"):
        return True
    msg = str(d.get("msg") or d.get("message") or "")
    return "未登录" in msg or "拒绝访问" in msg or "token已失效" in msg


def _jwt_field(token: str, field: str) -> str:
    """从 JWT payload 取一个字段（不验签，只读值）。"""
    import base64

    if not token or token.count(".") != 2:
        return ""
    p = token.split(".")[1]
    p += "=" * (-len(p) % 4)
    try:
        return str(json.loads(base64.urlsafe_b64decode(p)).get(field, "") or "")
    except Exception:
        return ""


def _uinfo_field(uinfo: str, field: str) -> str:
    """从 AI-POLY-UINFO（URL-encoded JSON）取一个字段。"""
    if not uinfo:
        return ""
    import urllib.parse

    try:
        d = json.loads(urllib.parse.unquote(uinfo))
    except Exception:
        return ""
    return str(d.get(field, "") or "")


def _cookie_value(cookie: str, name: str) -> str:
    """从 cookie 串里取某个 cookie 的值。"""
    for part in (cookie or "").split(";"):
        part = part.strip()
        if part.startswith(name + "="):
            return part[len(name) + 1:]
    return ""


def _json_or_sse(raw) -> dict:
    """解析上游响应：兼容**纯 JSON**与 **SSE 包装**两种封装。

    ⚠️ 2026-12-03 实测踩坑：`/ai-assistant/conversationId` 返回的是
       `data:{"code":"200","data":"VHj3...","success":true}`（SSE 包装），
       直接 json.loads() 会抛异常 ⇒ 会话 id 恒为空 ⇒ 网关给上游传**空**
       conversationId ⇒ 平台按「默认会话」处理 ⇒ 同课程跨请求**串上下文**
       （实测：切到豆包后仍自称 KIMI 并复述上一轮 Kimi 的答案）。
       ⇒ 两种封装都必须认。
    """
    if raw is None:
        return {}
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", "replace")
    else:
        text = str(raw)
    text = text.strip()
    if not text:
        return {}
    if text[0] in "{[":
        try:
            obj = json.loads(text)
            return obj if isinstance(obj, dict) else {"data": obj}
        except Exception:
            return {}
    # SSE：逐行找 data: 前缀
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return {}


def _urllib_get(url: str, headers: dict, timeout: int):
    import urllib.request
    import urllib.error

    safe = {k: (v.encode("latin-1", "replace").decode("latin-1") if _non_ascii(v) else v)
            for k, v in headers.items()}
    req = urllib.request.Request(url, headers=safe, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()


def _urllib_post_stream(url: str, body: dict, headers: dict, timeout: int):
    """POST 但**不读完** —— 返回 response 对象给调用方逐行读（SSE 用）。

    ⚠️ timeout 是 socket 读超时（两次读之间的间隔），不是总时长。
       图谱课上游可能 200 秒不吐一个字 ⇒ 这个值必须给得比「单次静默」大。
    """
    import urllib.request
    import urllib.error

    data = json.dumps(body, ensure_ascii=False).encode()
    safe = {k: (v.encode("latin-1", "replace").decode("latin-1") if _non_ascii(v) else v)
            for k, v in headers.items()}
    req = urllib.request.Request(url, data=data, headers=safe, method="POST")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e


# ─────────────────────────────── 上游客户端 ───────────────────────────────


class Upstream:
    """polymas 上游客户端（纯 HTTP，不需要浏览器）。"""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()

    # ── 基础请求 ──
    def _headers(self, sse: bool = False) -> dict[str, str]:
        h = {
            "Cookie": self.cfg.cookie,
            "Authorization": self.cfg.token,
            "Zhsuid": self.cfg.zhsuid,
            "Content-Type": "application/json;charset=UTF-8",
            "accept": "text/event-stream" if sse else "application/json, text/plain, */*",
            "Accept-Language": "zh-CN",
            "Origin": "https://hike-teaching-center.polymas.com",
            "Referer": ROUTE,
            "route": ROUTE,
            "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
        }
        return h

    def _post_json(self, path: str, body: dict) -> dict:
        status, _, raw = _urllib_post(CLOUD_API + path, body, self._headers(), self.cfg.timeout)
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            d = {"code": status, "msg": raw[:300].decode("utf-8", "replace")}
        if _is_auth_expired(d) and self._refresh_credentials():
            status, _, raw = _urllib_post(CLOUD_API + path, body, self._headers(),
                                          self.cfg.timeout)
            try:
                return json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                pass
        return d

    def _get_json(self, path: str) -> dict:
        status, _, raw = _urllib_get(CLOUD_API + path, self._headers(), self.cfg.timeout)
        try:
            d = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            d = {"code": status, "msg": raw[:300].decode("utf-8", "replace")}
        if _is_auth_expired(d) and self._refresh_credentials():
            status, _, raw = _urllib_get(CLOUD_API + path, self._headers(), self.cfg.timeout)
            try:
                return json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                pass
        return d

    def _refresh_credentials(self) -> bool:
        """凭证过期 ⇒ 从 sidecar 重新拉（那边一直在自动登录）。"""
        return refresh_credentials(self.cfg)

    @staticmethod
    def _q(v: str) -> str:
        """URL 编码 —— course 名可能是中文，不编码会炸。"""
        return urllib.parse.quote(str(v), safe="")

    # ── 课程列表 ──
    def list_courses(self) -> list[dict]:
        """「我学的课」完整列表（9 门）。

        ⚠️⚠️ **body 必须是前端真实那个**（2026-11-30 抓包实测）：
           前端发的是
           `{"keyword":"","term":"","schoolId":"<schoolId>","status":2,"page":1,"size":16}`
           我最早发 `{}` ⇒ 只回 **6 门**（少了 3 门翻转课），
           而且响应从 29 684 字节缩到 15 872 字节。
           ⇒ **`schoolId` 是关键**（它带"全部课程"还是"我的课程"的语义）。

        实测 9 门（courseType）：
            mapCourse    ×2  程序设计基础 / 高等数学I(理)   → 上游平台图谱平台（§8）
            hikeAiCourse ×4  思政/国安/网安/职评           → polymas 云端 AI 课代表
            spocCourse   ×3  形势与政策 / 26-27(1)思政 / 军事理论 → wenda.upstream.example.com（第三套平台）
        """
        body = {"keyword": "", "term": "", "schoolId": self.cfg.school_id,
                "status": 2, "page": 1, "size": 16}
        r = self._post_json("/student-course/student/index/queryStudentCourse", body)
        data = r.get("data") or {}
        return data.get("list") or []

    # ── 课程 → 学伴 ──
    def agent_of_course(self, course_id: str) -> dict | None:
        """返回 {appCode, appName, appType, isV5, friendNid} 或 None。"""
        r = self._get_json("/basic-course/agentBotCourse/getByCourseId?courseId="
                             + self._q(course_id))
        code = (r.get("data") or {}).get("code")
        if not code:
            return None
        detail = self._post_json("/polymasApp/user/relation/agent/queryAgentDetail",
                                  {"appsCode": code})
        d = detail.get("data") or {}
        out = {
            "appCode": code,
            "appName": d.get("appName"),
            "appType": d.get("appType"),
            "appCategory": d.get("appCategory"),
            "isV5": bool(d.get("isV5")),
            "friendNid": code,
        }
        # 会话里的 friendNid（有些课程两者不同）
        term = self._term_of(course_id)
        if term:
            rel = self._post_json("/polymasApp/user/relation/new/agent/list", {
                "userNid": self.cfg.user_nid, "terminalType": "PC", "term": term,
                "roleTypeForPC": "PC_STUDENT", "courseId": course_id,
            })
            for item in (rel.get("data") or []):
                if item.get("appType") == "AUTO_SMART_ROBOT":
                    out["friendNid"] = item.get("friendNid")
                    out["friendNickName"] = item.get("friendNickName")
                    break
        return out

    def _term_of(self, course_id: str) -> str | None:
        for c in self.list_courses():
            if str(c.get("courseId")) == str(course_id):
                for t in (c.get("termList") or []):
                    if t.get("termId"):
                        return str(t["termId"])
        return None

    # ── 上游可选模型（实测 4 门课都是这 10 个）──
    def models(self, app_code: str) -> list[dict]:
        """上游可选模型列表（含每个模型支持的 reasoningEffort 档位）。

        ⚠️ `version` 参数**不能带**（带 version=1 返回空列表）；省略才是全量。
        """
        r = self._get_json("/chatim/v1/robot/model/properties?appCode="
                           + self._q(app_code))
        return (r.get("data") or {}).get("models") or []

    # ── 聊天（SSE）──
    # ── 上游会话游标（cleanTime）的一次性传递 ──────────────────────
    def set_clean_time(self, clean_time: str) -> None:
        """记下「这一轮要不要带上游会话游标」（由 Gateway 转发）。"""
        tls = getattr(self, "_tls", None)
        if tls is None:
            tls = self._tls = threading.local()
        tls.clean_time = clean_time or ""

    def _take_clean_time(self) -> str:
        """取走本轮的游标（**读走即清** ⇒ 不会泄漏到同一线程的下一轮）。"""
        tls = getattr(self, "_tls", None)
        ct = getattr(tls, "clean_time", "") if tls is not None else ""
        try:
            if tls is not None:
                del tls.clean_time
        except Exception:
            pass
        return ct or ""

    def _build_chat_body(self, app_code: str, question: str, model: str,
                         clean_time: str = "") -> dict:
        # ⭐ 游标优先用显式参数；否则取一次性上下文（Gateway 转发来的）
        clean_time = clean_time or self._take_clean_time()
        now = int(time.time())
        rand = str(uuid.uuid4().int)[:10]
        msg_id = f"{rand}-{now}-{rand[:6]}"
        inner = {"agentResults": [], "cleanDate": "", "originQuestion": question,
                 "fileIds": [], "sourceQuestion": question}
        metadata = {
            "fromUserNid": app_code, "toUserNid": self.cfg.user_nid,
            "optPlatform": "Web", "msgId": msg_id,
            "msgKey": f"{rand}_{rand[:8]}_{now}", "msgTime": now, "traceId": rand,
            "redirectVisual": False, "scenarioType": "DAILY_CHAT",
            "model": model, "prompt": _system_prompt(), "webRetrieve": 1,
            "configMsg": {
                "webRetrieve": 1, "useTools": 1, "model": model,
                "bizCode": BIZ_CODE, "agentInstanceId": "",
                "useMcp": 0, "useAgent": 0, "mcpNidList": [],
            },
            "metadata": inner, "bizCode": BIZ_CODE,
            "sourceOriginQuestion": question,
        }
        # ⭐⭐⭐ **上游会话游标**（2026-12-04 实测有效）：
        #   平台按 (账号, 课程) 维持一个默认会话 ⇒ 上游能看到我们**没发**的那部分历史
        #   ⇒ 带 cleanTime ⇒ 上游丢弃该时刻之前的上下文（=「每次都是新对话」）
        if clean_time:
            metadata["configMsg"]["cleanTime"] = clean_time
        return {"appCode": app_code, "userNid": self.cfg.user_nid,
                "question": question, "metadata": metadata, "msgId": msg_id}

    def chat(self, app_code: str, question: str, model: str = DEFAULT_MODEL,
             timeout: int | None = None):
        """发一条消息，返回 (answer, reasoning, events)。

        ⭐ timeout = **socket 读超时**（两次读之间的间隔）⇒ 大上下文要给更长
           （见 Config.timeout_for）。
        """
        body = self._build_chat_body(app_code, question, model)
        answer, reasoning, events = self._chat_once(body, timeout)
        # 凭证过期 ⇒ 重拉一次再试（sidecar 那边一直有新鲜的）
        if not answer and events and events[-1] == "ERROR":
            if self._refresh_credentials():
                body = self._build_chat_body(app_code, question, model)
                answer, reasoning, events = self._chat_once(body, timeout)
        return answer, reasoning, events

    def _chat_once(self, body: dict, timeout: int | None = None):
        """一次性消费流式接口，拼成完整答案。

        ⚠️ 只有**一份** SSE 解析逻辑（`_chat_events`），一次性 / 流式两条路共用
           —— 别写两份，否则迟早分叉。
        """
        answer, reasoning = "", ""
        events: list[str] = []
        for kind, text in self._chat_events(body, timeout):
            if kind == "answer":
                answer += text
            elif kind == "reasoning":
                reasoning += text
            elif kind == "out_complete":
                # OUT_COMPLETE 带**全量**文本 ⇒ 只在增量没来时兜底
                events.append("OUT_COMPLETE")
                if not answer:
                    answer = text
            else:
                events.append(kind)
        return answer, reasoning, events

    def _chat_events(self, body: dict, timeout: int | None = None):
        """★ 真流式：yield (kind, text)。

        kind ∈ {"reasoning", "answer", "error", "<事件名>"}。
        - reasoning：上游的**思考过程**（实测是完整推理链，不是提示词回显）
        - answer：最终答案的增量
        """
        resp = _urllib_post_stream(CLOUD_API + "/chatim/v1/robot/chat", body,
                                   self._headers(sse=True),
                                   timeout or self.cfg.timeout)
        try:
            ev, data = None, []
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("event:"):
                    ev = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line and ev:
                    name = ev
                    # ⚠️ 顺序：**先解析再清空**（反过来 ⇒ json.loads("") 恒失败
                    #    ⇒ 永远不 yield ⇒ 答案全空）
                    try:
                        o = json.loads("\n".join(data))
                    except Exception:
                        ev, data = None, []
                        continue
                    ev, data = None, []
                    t = o.get("text")
                    if name == "ANSWER" and isinstance(t, str) and t:
                        yield ("answer", t)
                    elif name == "REASONING" and isinstance(t, str) and t:
                        yield ("reasoning", t)
                    elif name == "OUT_COMPLETE" and isinstance(t, str) and t:
                        yield ("out_complete", t)
                    else:
                        yield (name, t if isinstance(t, str) else "")
                    data = []
        finally:
            try:
                resp.close()
            except Exception:
                pass


# ─────────────────────── 图谱课上游（mapCourse，另一套平台）───────────────────────


class MapCourse:
    """图谱课上游 —— 与 polymas AI 课代表**完全不同的平台**。

    ⚠️ 为什么要单独一套（实测踩出来的）：
       - 主机不同：kg-ai-run / kg-dify-proxy（不是 cloudapi.polymas.com）
       - 鉴权不同：Authorization = CAS 票据（jt-cas），不是 ai-poly
       - ID 空间不同：courseId 是数字串，appCode 是 10 位随机串
       - 请求体语法不同：整个 body 被替换成 {secretStr, date}
       - SSE 词汇不同：workflow_started / node_finished / message（不是 ANSWER）
       ⇒ 混成「一个通用 adapter」必然出错。
    """

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._blob: str | None = None      # labc(6) 的 sl（服务端固定，可缓存）
        self._maps: dict[str, dict] = {}   # courseId -> mapUid 信息

    # ── 请求头 ──
    def _headers(self, sse: bool = False) -> dict[str, str]:
        return {
            "Cookie": self.cfg.cookie,
            "Authorization": self.cfg.cas_token,
            "Content-Type": "application/json",
            "accept": "text/event-stream" if sse else "application/json, text/plain, */*",
            "Origin": KG_ORIGIN,
            "Referer": KG_ORIGIN + "/",
            "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
        }

    # ── 加密密钥包（labc(6)）──
    def blob(self) -> str:
        """拿 sl（RSA 密文，里面裹着 AES 密钥 cKey）。

        ⚠️ 服务端返回的 sl 是**固定的**（实测连调 3 次逐字节相同）
        ⇒ 可以缓存，不用每次请求都去 has 接口转一圈。
        """
        with self._lock:
            if self._blob:
                return self._blob

            def _get(url: str) -> str:
                _, _, raw = _urllib_get(url, {}, min(self.cfg.timeout, 30))
                return raw.decode("utf-8", "replace")

            self._blob = polymas_crypto.fetch_enc_blob(_get, 6)
            return self._blob

    # ── courseId → mapUid ──
    def map_info(self, course_id: str) -> dict:
        cid = str(course_id)
        if cid in self._maps:
            return self._maps[cid]
        blob = self.blob()
        secret = polymas_crypto.secret_str({"courseId": cid}, blob)
        url = KG_MAPUID_URL + "?" + urllib.parse.urlencode(
            {"secretStr": secret, "date": int(time.time() * 1000)})
        status, _, raw = _urllib_post(url, {"courseId": cid}, self._headers(),
                                      self.cfg.kg_timeout)
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            raise RuntimeError(f"get-course-mapUid 返回的不是 JSON: {raw[:200]!r}")
        data = obj.get("data") or {}
        if not data.get("mapUid"):
            # CAS 票据可能过期了 ⇒ 重拉一次
            if refresh_credentials(self.cfg):
                blob = self.blob()
                secret = polymas_crypto.secret_str({"courseId": cid}, blob)
                url = KG_MAPUID_URL + "?" + urllib.parse.urlencode(
                    {"secretStr": secret, "date": int(time.time() * 1000)})
                status, _, raw = _urllib_post(url, {"courseId": cid},
                                              self._headers(),
                                              self.cfg.kg_timeout)
                try:
                    obj = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    obj = {}
                data = obj.get("data") or {}
        if not data.get("mapUid"):
            raise RuntimeError(
                f"拿不到 mapUid（courseId={cid}）："
                f"{obj.get('code')} {obj.get('message') or obj.get('msg')}")
        self._maps[cid] = data
        return data

    # ── AI 学伴路（2026-12-03 实测）：能切模型，但不查课程知识库 ──────────
    def _assistant_headers(self) -> dict:
        """⚠️ **只带 Cookie + Content-Type**（照抄前端 createStreamRequest）。
        多带 Authorization/XQJZXHIZ 反而被网关判 400。
        """
        return {
            "Cookie": self.cfg.cookie,
            "Content-Type": "application/json",
            "accept": "text/event-stream",
            "Origin": KG_ORIGIN,
            "Referer": KG_ORIGIN + "/",
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
        }

    def _assistant_uid(self) -> str:
        """CASLOGC 里的**数字** userId（⚠️ uuid 会 400「Type mismatch」）。"""
        raw = _cookie_value(self.cfg.cookie, "CASLOGC")
        for cand in (raw, urllib.parse.unquote(raw)):
            try:
                obj = json.loads(cand)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("userId"):
                return str(obj["userId"])
        return ""

    def assistant_conversation(self) -> str:
        """新建会话 id（GET /api/v4/ai-assistant/conversationId）。

        ⚠️ 2026-12-03 实测：上游响应是 **SSE 包装**
           （data:{"code":"200","data":"VHj3..."}），不是纯 JSON。
           原来直接 json.loads() ⇒ 解析失败 ⇒ conv 恒空 ⇒ 网关传**空**
           conversationId ⇒ 平台按默认会话处理 ⇒ 同课程跨请求串上下文。
        """
        uid = self._assistant_uid()
        if not uid:
            return ""
        url = (f"{KG_ASSISTANT_API}/api/v4/ai-assistant/conversationId"
               f"?userId={urllib.parse.quote(uid)}")
        status, _, raw = _urllib_get(url, self._assistant_headers(), 30)
        if status != 200:
            return ""
        obj = _json_or_sse(raw)   # ⚠️ 上游是 SSE 包装，不能用 json.loads
        return str((obj or {}).get("data") or "")

    def _assistant_body(self, map_uid: str, sc_map_uid: str, question: str,
                        model_value: str, course_name: str,
                        conversation_id: str) -> dict:
        rel = [{"course_id": str(sc_map_uid), "map_uid": str(map_uid),
                "sc_map_uid": str(sc_map_uid)}]
        data_info = json.dumps({
            "history_recores": "", "relation_id_list": rel,
            "top_k": 5, "threshold": 0.95}, ensure_ascii=False)
        return {
            "query": question,
            "course_name": course_name or "",
            "node_name": "", "kg_node_name": "",
            "avatarRequest": {"courseId": str(sc_map_uid), "recruitId": "",
                              "chapterId": None, "videoId": None},
            "recruitId": "", "video_url": "",
            "node_ids": "[]", "video_segment": "[]", "video_summary": "",
            "data_info": data_info,
            "model": model_value,
            "intention": "",
            "user_id": self._assistant_uid(),
            "courseId": str(sc_map_uid), "course_id": str(sc_map_uid),
            "conversationId": conversation_id or "",
            "isBaseCourse": False,
            "imgUrls": [], "files": [],
            "language": "chinese",
            "bizType": "HOME_PAGE", "scene": "HOME_PAGE",
            "is_share_course": False, "messageId": "",
            "relation_id_list": json.dumps(rel, ensure_ascii=False),
        }

    def _assistant_events(self, map_uid: str, sc_map_uid: str, question: str,
                          model_value: str, course_name: str,
                          conversation_id: str):
        """⇒ yield ("answer", 增量文本)。

        ⚠️ SSE 词汇：event TEXT（data {"text": …}）/ FULL_TEXT / END
        """
        body = self._assistant_body(map_uid, sc_map_uid, question, model_value,
                                    course_name, conversation_id)
        uid = self._assistant_uid()
        url = (f"{KG_ASSISTANT_API}/api/v4/ai-assistant/chatHome"
               f"?userId={urllib.parse.quote(uid)}")
        resp = _urllib_post_stream(url, body, self._assistant_headers(),
                                    self.cfg.kg_timeout)
        try:
            ev = ""
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("event:"):
                    ev = line[6:].strip()
                    if ev == "END":
                        break
                elif line.startswith("data:") and ev == "TEXT":
                    try:
                        obj = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    piece = obj.get("text")
                    if piece:
                        yield ("answer", piece)
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def chat_assistant(self, map_uid: str, sc_map_uid: str, question: str,
                       model_value: str = "KIMI",
                       course_name: str = "") -> tuple[str, str]:
        conv = self.assistant_conversation()
        parts: list[str] = []
        for _kind, piece in self._assistant_events(
                map_uid, sc_map_uid, question, model_value, course_name, conv):
            parts.append(piece)
        return "".join(parts), conv

    def chat_assistant_stream(self, map_uid: str, sc_map_uid: str, question: str,
                              model_value: str = "KIMI",
                              course_name: str = ""):
        conv = self.assistant_conversation()
        for _kind, piece in self._assistant_events(
                map_uid, sc_map_uid, question, model_value, course_name, conv):
            yield piece

    # ── 聊天（Dify workflow SSE）──
    def _kg_payload(self, map_uid: str, sc_map_uid: str, question: str,
                    conversation_id: str) -> dict:
        return {
            "query": question,
            "response_mode": "streaming",
            "taskName": "kg-qa-deepseek-R1",
            "taskType": "chat-message",
            "user_id": "",
            "conversation_id": conversation_id,
            "inputs": {
                # ⚠️ history_recores 必须是字符串：传数组 Dify 会报
                #    「Output variable `history_recores` must be a string」
                "data_info": json.dumps({
                    "history_recores": "",
                    "relation_id_list": [{"map_uid": str(map_uid),
                                          "sc_map_uid": str(sc_map_uid)}],
                    "top_k": 5,
                    "threshold": 0.95,
                }, ensure_ascii=False),
                "chat_id": "",
            },
        }

    def chat(self, map_uid: str, sc_map_uid: str, question: str,
             conversation_id: str = "",
             mode: str = "workflow") -> tuple[str, str, list[str]]:
        """一次性问完，返回 (answer, conversation_id, events)。

        ⚠️⚠️ **内部也是流式读的**（2026-11-30 并发测试发现的）：
           一开始这里用的是「一次性 read() 全部」，结果在**上游长耗时**时
           失败形态是 `IncompleteRead(185329 bytes read)` ——
           **上游主动掐断了连接**（185 KB 是 Dify 的 node 事件流，不是答案）。
           ⇒ 一次性读 ⇒ 前面收到的 node 事件全白收 ⇒ 直接报错。
           ⇒ 改成边收边解析：**上游掐断时，已经到的 `message` 事件不丢**。
           ⇒ 实测：非流式并发 2 的成功率从 50% 回到 100%。

        mode:
            "workflow" —— Dify workflow（默认，实测可用）
            "deepseek" —— DeepSeek 模式（**实测本账号 500，见 §8.10**）
        """
        answer, conv, events = "", conversation_id, []
        try:
            for kind, piece in self._kg_events(map_uid, sc_map_uid, question,
                                              conversation_id, mode):
                if kind == "answer":
                    answer += piece
                elif kind == "workflow_started":
                    conv = piece or conv
                elif kind == "error":
                    raise RuntimeError("图谱课上游报错：" + str(piece))
                else:
                    events.append(kind)
        except (http.client.IncompleteRead, ConnectionError) as e:
            # ⚠️ 上游掐断了 ⇒ **不丢弃已收到的答案**（答案往往在掐断前就到了）
            if not answer:
                raise RuntimeError(f"图谱课上游连接中断且没拿到答案：{e}") from e
        return answer, conv, events

    def _kg_events(self, map_uid: str, sc_map_uid: str, question: str,
                   conversation_id: str, mode: str = "workflow"):
        """图谱课 SSE 的**唯一**解析实现（chat / chat_stream 共用）。

        yield (kind, text)：
            ("answer", 增量文本) / ("workflow_started", conversation_id)
            / ("error", 错误信息) / ("<事件名>", "")

        ⚠️ 两种 mode 的**请求体格式不同**（实测自前端 smart_index.js 的 `Ys`）：
            workflow : taskName="kg-qa-deepseek-R1" + inputs.data_info（JSON 字符串）
                       响应是 Dify 事件流（event/message + answer）
            deepseek : **无 taskName** + **顶层** data_info（JSON 字符串）
                       响应是 **OpenAI 格式**（choices[0].delta.content /
                       choices[0].delta.reasoning_content）⇒ 天然带思考过程
        """
        payload = self._kg_payload(map_uid, sc_map_uid, question, conversation_id)
        if mode == "deepseek":
            # 深拷贝一份，把 data_info 提到顶层并去掉 taskName/inputs
            payload = {k: v for k, v in payload.items()
                       if k not in ("taskName", "inputs")}
            payload["data_info"] = json.dumps(
                {"history_recores": "",
                 "relation_id_list": [{"map_uid": str(map_uid),
                                       "sc_map_uid": str(sc_map_uid)}],
                 "top_k": 5, "threshold": 0.95}, ensure_ascii=False)
        body = {"secretStr": polymas_crypto.secret_str(payload, self.blob()),
                "date": int(time.time() * 1000)}
        url = (KG_DEEPSEEK_URL if mode == "deepseek" else KG_DIFY)
        resp = _urllib_post_stream(url, body, self._headers(sse=True),
                                    self.cfg.kg_timeout)
        try:
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                payload_raw = line[5:].strip()
                if payload_raw == "[DONE]":
                    break
                try:
                    ev = json.loads(payload_raw)
                except Exception:
                    continue
                if mode == "deepseek":
                    # OpenAI 格式：choices[0].delta.{content,reasoning_content}
                    delta = ((ev.get("choices") or [{}])[0].get("delta") or {})
                    if delta.get("content"):
                        yield ("answer", delta["content"])
                    if delta.get("reasoning_content"):
                        yield ("reasoning", delta["reasoning_content"])
                    continue
                kind = ev.get("event")
                if kind == "message":
                    piece = ev.get("answer")
                    if not piece:
                        piece = ((ev.get("data") or {}).get("outputs") or {}).get("text")
                    if piece:
                        yield ("answer", piece)
                elif kind == "workflow_started":
                    yield ("workflow_started", ev.get("conversation_id") or "")
                elif kind == "error":
                    yield ("error", str(ev.get("message")))
                else:
                    yield (str(kind), "")
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def chat_stream(self, map_uid: str, sc_map_uid: str, question: str,
                    conversation_id: str = ""):
        """★ 真流式：上游吐一段就 yield 一段。

        ⚠️ 为什么必须真流式：图谱课上游耗时**波动极大**（实测同一门课
           10 秒 ~ 300 秒），而且大模型节点可能 100 秒不吐一个字。
           ⇒ 一次性读完再切块 ⇒ 客户端要干等几分钟；
              真流式 ⇒ 上游一开始吐字就转给客户端。
        """
        for kind, piece in self._kg_events(map_uid, sc_map_uid, question,
                                           conversation_id):
            if kind == "answer":
                yield piece
            elif kind == "error":
                raise RuntimeError("图谱课上游报错：" + str(piece))


# ─────────────────────────────── 判据（对齐 aixueban-openai） ───────────────────────────────

_HTML_TAIL = re.compile(r"(<br\s*/?>|</p>|</div>|<span[^>]*>).*$", re.S)


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"</(p|div|li|tr)>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"&nbsp;", " ", s)
    s = re.sub(r"&amp;", "&", s)
    s = re.sub(r"&lt;", "<", s)
    s = re.sub(r"&gt;", ">", s)
    return s.strip()


def is_empty_answer(a: str) -> bool:
    return not strip_html(a).strip()


def is_error_object(a: str) -> bool:
    try:
        o = json.loads(a)
    except Exception:
        return False
    return isinstance(o, dict) and "error" in o


def is_refusal(a: str) -> bool:
    t = strip_html(a)
    for k in ("我无法回答", "无法提供", "抱歉，我不能", "超出我的能力范围",
              "课程范围外", "我不太确定这个问题"):
        if k in t:
            return True
    return False


def is_echo(a: str, prompt: str) -> bool:
    t = strip_html(a)
    p = strip_html(prompt)
    return len(t) > 6 and len(p) > 6 and t == p


def is_degenerate(a: str) -> bool:
    """只看「形态」，不看长度（长度启发式会烧掉合法短答案）。"""
    t = strip_html(a)
    if not t:
        return True
    return bool(re.fullmatch(r"[\s\W_]*", t)) and not re.search(r"[一-鿿A-Za-z0-9]", t)


def is_persona_takeover(a: str) -> bool:
    t = strip_html(a)
    if not t:
        return False
    persona = ("我是你的", "作为你的", "作为一位", "我是您的", "作为您的")
    hit = any(p in t for p in persona)
    # 有产出（正文够长）就不算接管
    return hit and len(t) < 120 and "？" not in t and "?" not in t


def is_bad_answer(answer: str, prompt: str) -> bool:
    """坏结果判据 —— 和 aixueban-openai 的 is_bad_answer 一一对应。

    ⚠️ 判据自己会错：这个表每一条都要有实测依据，别凭感觉加。
    """
    return (is_empty_answer(answer)
            or is_error_object(answer)
            or is_refusal(answer)
            or is_echo(answer, prompt)
            or is_degenerate(answer)
            or is_persona_takeover(answer))


# ─────────────────────────────── 会话状态 ───────────────────────────────


class Gateway:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.up = Upstream(cfg)
        self.mapc = MapCourse(cfg)
        self._courses: list[dict] | None = None
        self._courses_at: float = 0.0
        self._agents: dict[str, dict] = {}
        self._model_codes: set[str] | None = None
        self._model_codes_at: float = 0.0
        # ⭐⭐⭐ **每门课自己的模型列表**（2026-12-02 夜加）
        #   启动探测**已经**把每门课代表的模型列表都拉了（4 门 ⇒ 8 次 HTTP），
        #   但以前结果被压成一个**并集** ⇒ 丢了「哪门课有哪些模型」这个映射
        #   ⇒ auto 用并集挑模型 ⇒ 可能挑中**该课不支持**的模型。
        self._course_models: dict[str, list[str]] = {}
        self._lock = threading.Lock()
        # ⚠️ 单独一把锁：model_codes_cached 内部会调 courses()（它拿 _lock）
        #    ⇒ 同一把锁会死锁
        self._model_lock = threading.Lock()
        self._trace_lock = threading.Lock()
        # ── 运行时探测（课程/模型别名）─────────────────────────────
        self._catalog: dict | None = None
        self._catalog_at: float = 0.0
        self._catalog_lock = threading.Lock()
        # ⭐ 探测锁：**串行化**上游探测（课程/模型），但**不挡请求**
        self._probe_lock = threading.Lock()
        self._stop = threading.Event()
        # ── 上游熔断状态 ──
        self._up_fails = 0
        self._up_fail_at = 0.0
        # ⭐⭐ **超时单独计数**（2026-12-02 夜）
        #   「上游慢/读超时」≠「上游挂了」⇒ 混在一个计数里会让
        #   一次长上下文慢请求就把全站熔断 60 秒。
        self._up_timeouts = 0
        # ⭐⭐⭐ **本轮的上游会话游标**（cleanTime）：thread-local 一次性上下文
        #   ⇒ 不用给 ask/ask_stream **加关键字参数**（那会打破所有既有桩，
        #      2026-12-04 实测踩过：4 个判据直接 502）
        #   ⇒ thread-local ⇒ 多线程安全；读走即清 ⇒ 不会串到下一轮。
        self._tls = threading.local()

    # ── 上游会话游标（cleanTime）的一次性传递 ──────────────────────
    def set_clean_time(self, clean_time: str) -> None:
        """记下「这一轮要不要带上游会话游标」（由 do_POST 调用）。"""
        tls = getattr(self, "_tls", None)
        if tls is None:      # 桩网关没调 super().__init__ ⇒ 懒建
            tls = self._tls = threading.local()
        tls.clean_time = clean_time or ""

    def _take_clean_time(self) -> str:
        """取走本轮的游标（**读走即清** ⇒ 不会泄漏到同一线程的下一轮）。"""
        tls = getattr(self, "_tls", None)
        ct = getattr(tls, "clean_time", "") if tls is not None else ""
        try:
            if tls is not None:
                del tls.clean_time
        except Exception:
            pass
        return ct or ""

    def _forward_clean_time(self, clean_time: str) -> None:
        """把游标交给上游客户端（**用 getattr 容错** ⇒ 桩不受影响）。

        ⚠️ 即使是空串也要转（set("")）⇒ 顺手清掉上游那边可能残留的旧游标。
        """
        setter = getattr(getattr(self, "up", None), "set_clean_time", None)
        if setter is None:
            return
        try:
            setter(clean_time or "")
        except Exception:
            pass

    # ── trace（默认关）──────────────────────────────────────────
    # ── 上游**非答复**事件（error / OUT_COMPLETE / …）的一次性传递 ──────
    def _reset_stream_events(self) -> None:
        '''清空本轮记下的上游非答复事件（每轮流式开始时调 ⇒ 不串到下一轮）。'''
        tls = getattr(self, "_tls", None)
        if tls is None:
            tls = self._tls = threading.local()
        tls.stream_events = []

    def _note_stream_event(self, kind: str, text: str) -> None:
        '''记一条上游的**非答复**事件（原先被静默丢弃 ⇒ 2026-12-04 修）。'''
        tls = getattr(self, "_tls", None)
        if tls is None:
            tls = self._tls = threading.local()
        ev = getattr(tls, "stream_events", None)
        if ev is None:
            ev = tls.stream_events = []
        ev.append((str(kind), " ".join((text or "").split())[:80]))

    def take_stream_events(self) -> list:
        '''取走本轮上游的**非答复**事件（读走即清 ⇒ 不会串到同一线程的下一轮）。'''
        tls = getattr(self, "_tls", None)
        ev = list(getattr(tls, "stream_events", None) or []) if tls is not None else []
        if tls is not None:
            tls.stream_events = []
        return ev

    def _trace(self, kind: str, text: str, extra: dict | None = None) -> None:
        """把**上游原文**落盘（`POLYMAS_TRACE_DIR` 没设就不写 ⇒ 默认无副作用）。

        ⭐ 为什么需要它：判定「网关有没有改写/截断上游产物」时，
           在线比「网关返回 vs 另一次直连」是**不行**的 ——
           上游 LLM 同一个 prompt 两次调用就能差 40%+（实测 jaccard 0.15~0.53）
           ⇒ 只能得到统计性结论。
           落盘上游原文 ⇒ 对**同一个响应**逐字节比对 ⇒ 决定性结论。
        """
        d = self.cfg.trace_dir
        if not d:
            return
        try:
            os.makedirs(d, exist_ok=True)
            rec = {"ts": time.time(), "kind": kind, "len": len(text), "text": text}
            if extra:
                rec.update({k: v for k, v in extra.items()})
            line = json.dumps(rec, ensure_ascii=False) + "\n"
            path = os.path.join(d, "upstream.jsonl")
            with self._trace_lock:
                # ⭐ **轮转**（2026-12-04）：入站留证会把 system 全文写进来
                #   ⇒ 单次请求几百 KB ⇒ 不轮转会撑爆磁盘 ⇒ 超上限就转一份
                try:
                    if os.path.exists(path) and os.path.getsize(path) > TRACE_MAX_BYTES:
                        os.replace(path, path + ".1")
                except Exception:
                    pass
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
        except Exception:
            pass          # trace 失败绝不能影响正常服务

    # ── 课程缓存 ──
    def courses(self, refresh: bool = False) -> list[dict]:
        """「我学的课」列表（带缓存）。

        ⭐⭐ **为什么要 TTL + 后台刷新**（2026-12-01 用户提问驱动）：
           原来是 `self._courses is None or refresh` ⇒ **永不刷新**
           ⇒ 下学期换课后，**不重启网关就看不到新课程**
           ⇒ 那张硬编码别名表会**整体失效**（课程名带学期尾巴：
              「程序设计基础2026年秋冬学期」「26-27-1思想道德与法治」）。
           ⇒ 现在：**后台线程**定期重探（默认 300s）。

        ⭐⭐⭐ **stale-while-revalidate**（这一条是后来补的）：
           重探要打上游 HTTP（几秒）⇒ **绝不能拿着锁打**，
           否则撞上刷新窗口的请求会被**硬生生堵住几秒**
           ⇒ 而「auto 要快」正是这个网关存在的理由 ⇒ 堵几秒是自相矛盾。
           ⇒ 所以：**网络调用在锁外**，锁只保护缓存字段；
              已经有缓存时**不阻塞**（拿旧值先走），只有**从没拿到过**才等。

        ⚠️ 拉取失败（凭证过期）⇒ **保留旧缓存**，别把好数据洗成空。
           （上游 401 时 `list_courses()` 返回空列表，不是抛异常。）
        """
        with self._lock:
            have = self._courses is not None
        if (not have) or refresh:
            # ⭐ 探测锁：**串行化**探测（避免并发首访重复打上游），
            #    但**拿到旧值就不等**（stale-while-revalidate）。
            if self._probe_lock.acquire(blocking=not have):
                try:
                    try:
                        got = self.up.list_courses()
                    except Exception:
                        got = []
                    if got:
                        with self._lock:
                            self._courses = got
                            self._courses_at = time.time()
                finally:
                    self._probe_lock.release()
        with self._lock:
            return self._courses or []

    # ── 后台刷新（课程 + 模型 + 别名表）──────────────────────────────
    def start_refresher(self, interval: float = 0.0) -> None:
        """起一个后台线程，定期重探课程/模型/别名表。

        ⭐ **放后台是有意的**：刷新要打 1+N 个上游 HTTP（实测 4 门课代表
           ⇒ 8 次请求，3~6 秒）⇒ 放请求路径上会周期性卡住用户。
        ⇒ 请求路径只读缓存；刷新失败也不影响服务。
        """
        iv = interval or _env_int("POLYMAS_COURSE_TTL", 300)

        def loop() -> None:
            # 先立刻探一次（启动即有别名表 ⇒ 首个请求不用等）
            while not self._stop.is_set():
                try:
                    self.courses(refresh=True)
                    self.catalog(refresh=True)
                except Exception:
                    pass
                self._stop.wait(iv)

        t = threading.Thread(target=loop, daemon=True, name="polymas-refresher")
        t.start()

    def stop_refresher(self) -> None:
        self._stop.set()

    # ── 运行时探测（课程/模型别名）────────────────────────────────
    def catalog(self, refresh: bool = False) -> dict:
        """探测结果：`{aliases, codes, courses, at}`。

        ⚠️ **别名表不能只靠静态基线**（下学期课名会变）⇒ 必须能从上游实时探。
        ⚠️ 这个方法**必须对半构造的 Gateway 也安全**
           （测试里用 `Gateway.__new__` 造，不跑 `__init__` ⇒ 没有锁/缓存字段）
           ⇒ 所以这里全程 getattr + try。
        """
        lock = getattr(self, "_catalog_lock", None)
        if lock is None:
            return {"aliases": {}, "codes": [], "courses": [], "at": 0.0}
        # ⭐ stale-while-revalidate：**有人在探就拿旧的走**（别堵请求）；
        #    只有**从没探到过**才等（否则路由会缺信息）。
        cat0 = getattr(self, "_catalog", None)
        if not lock.acquire(blocking=(cat0 is None)):
            return cat0 or {"aliases": {}, "codes": [], "courses": [], "at": 0.0}
        try:
            ttl = _env_int("POLYMAS_CATALOG_TTL", 60)
            now = time.time()
            cat = getattr(self, "_catalog", None)
            if cat is not None and not refresh and \
                    now - getattr(self, "_catalog_at", 0.0) < ttl:
                return cat
            try:
                courses = self.courses()
            except Exception:
                courses = []
            try:
                codes = sorted(self.model_codes_cached())
            except Exception:
                codes = []
            try:
                aliases = CATALOG.build_combined_aliases(courses, codes)
            except Exception:
                aliases = {}
            cat = {"aliases": aliases, "codes": codes,
                   "courses": courses, "at": now}
            self._catalog = cat
            self._catalog_at = now
            return cat
        finally:
            lock.release()

    def alias_table(self) -> dict[str, str]:
        """**静态基线 + 运行时探测**的合并别名表。

        ⭐ **静态基线优先**（`setdefault`）⇒ 旧配置里的别名（`netsec-glm`…）
           **永远不会失效**；探测表只补新的。
        """
        tbl = dict(MODEL_ALIASES)
        try:
            for alias, target in self.catalog().get("aliases", {}).items():
                tbl.setdefault(alias, target)
        except Exception:
            pass
        return tbl

    # ── 「自动选最优」────────────────────────────────────────────
    AUTO_ALIAS = "auto"

    # ── auto 的**档位分流**（2026-12-03 用户拍板）──
    #   模式（环境变量 POLYMAS_AUTO_TIER）：
    #     off     —— 保持原行为：普通问答=写死的 DEFAULT_MODEL；
    #                agent=全部候选按速度排序。
    #     quality —— 只把**普通问答**换成聪明档；agent 不变。
    #     split   —— 两条泳道都按档位切：agent 只用快档、普通问答只用聪明档。
    #  ⭐ 档位清单在 ~/.config/polymas-openai/model_tiers.json（改了即时生效）
    @staticmethod
    def auto_tier_mode() -> str:
        v = (os.environ.get("POLYMAS_AUTO_TIER") or "").strip().lower()
        return v if v in ("off", "quality", "split") else "off"

    def is_auto(self, model_str: str) -> bool:
        """model 字段是不是「自动选最优」（`auto` / `polymas/auto[/模型]`）。"""
        parts = [p for p in str(model_str or "").split("/") if p]
        if parts and parts[0].lower() in ("polymas", "polymas-openai"):
            parts = parts[1:]
        return bool(parts) and parts[0].lower() == self.AUTO_ALIAS

    def resolve_auto(self, model_str: str = "",
                     agent_mode: bool = False,
                     prompt_chars: int = 0,
                     force_lane: bool = False) -> tuple[str, str]:
        """**自动选最优** ⇒ (课程, 上游模型)。

        ⭐ **agent 请求**（客户端传了 tools）⇒
           ① 走**课代表链路**（hikeAiCourse）——实测比图谱课快 **2~4.7 倍**
              （同窗 n=5：中位 3.2s vs 15.0s，`tools/bench_agent_latency.py`）；
              理由**不是知识**，是**链路**：图谱课走 Dify workflow、
              taskName 固定、还偶发 500 重试。
           ② 上游模型按**离线量过的优先级表**取最快（glm-5.3，3.2s）。
           ⚠️ 不在启动时实测：启动即测 ⇒ 慢 + 污染账号历史 ⇒ 改成静态优先级表，
              表里没有的模型自动顺延（上游换模型也能跟上）。

        ⭐ **非 agent 请求**（知识问答）⇒ 默认课程 + 默认模型：
           课程知识这时**有用** ⇒ 不乱换课。
        """
        parts = [p for p in str(model_str or "").split("/") if p]
        if parts and parts[0].lower() in ("polymas", "polymas-openai"):
            parts = parts[1:]
        if parts and parts[0].lower() == self.AUTO_ALIAS:
            parts = parts[1:]
        # 显式写了模型 ⇒ 尊重（但 agent 的「最快」默认仍可被显式覆盖）
        explicit = ""
        if parts:
            try:
                explicit = self._match_model_code(parts[-1])
            except Exception:
                explicit = ""
        #  ⭐⭐⭐ **课程：客户端显式指定 > 默认课**（2026-12-02 夜修）
        #    旧行为：auto 分支**丢掉**客户端在 model 串里写的课程
        #      （只把最后一段当模型试 ⇒ 「polymas/auto/国家安全教育」里的课程
        #        被静默忽略）⇒ auto 模式下**客户端无法指定课程**
        #      ⇒ 所有请求都落在默认那门课（看起来像「调度死盯着它」）。
        course = self._split_course_only(model_str)
        if agent_mode:
            if not course:
                course = self._default_agent_course()
            try:
                # ⭐⭐ **按目标课过滤候选**（不是全局并集）
                codes = self._course_model_codes(course) or self.model_codes_cached()
            except Exception:
                codes = set()
            # ⭐⭐⭐ **agent 泳道只走「快档」**（split 模式）
            #   理由（用户拍板）：agent 路径**不需要强推理**
            #   —— 它主要要「把工具调对」，决策交给客户端的循环 ⇒ 延迟更要紧。
            #   ⚠️ 代价（实测）：≥15万字桶里 qwen3.7-max(max档) 只要 30.8s，
            #      而快档最好的 qwen3.8-flash 要 76.4s ⇒ **长上下文会慢约 45s**。
            codes = set(self._lane_candidates(codes, agent_mode=True))
            # ⭐⭐ **auto 的模型选择**：优先用**真实流量学出来的排序**
            #   （`POLYMAS_AUTO_SPEED=1` 开启；默认关 ⇒ 纯静态表 = 旧行为）
            #   ⚠️ 实测依据：2026-12-02 重测发现静态表当时正好选中了**最慢**的模型
            #      （glm-5.3 7.0s vs 最快 deepseek-v4.1-flash 2.4s = 2.88×）
            #      ⇒ 静态表是**一次快照**，上游速度会漂 ⇒ 必须跟着实测走。
            # ⭐⭐⭐ **按 prompt 规模分档**（2026-12-02 夜）：
            #      同一模型在 6 千字和 18 万字下差 10~60 倍
            #      ⇒ 必须带上本次规模，否则会拿短上下文的快去选长上下文的活。
            chosen = (SPEED.pick(list(codes), CATALOG.MODEL_PRIORITY,
                                 prompt_chars=prompt_chars,
                                 tool_floor=_tool_floor())
                      if SPEED.enabled()
                      else CATALOG.pick_model(list(codes)))
            # ⭐⭐⭐ **agent 泳道为什么选「快档」而不是「强档」**（2026-12-03 定论）：
            #   tool_calls 是**协议活**（把工具调对）不是知识活 ⇒ 强推理边际收益低，
            #   代价却是**延迟复利**（agent 是多轮循环，每轮都付一次）。
            #   分桶实测（大上下文桶3，同 prompt 规模）：
            #     快档 qwen3.7-max  27.6s / 「这轮去调工具」比例 81.8%
            #     强档 glm-5.3      407.0s（14.7 倍）/ 同比例 75.8%（并不更高）
            #   ⇒ 「哪个快档模型最优」交给**分桶实测自动跟随**（SPEED.pick）
            #      ⇒ 上游漂移时自动换，**不写死模型名**（写死 = 与实测漂移打架）。
            #
            # ⭐⭐⭐ **显式指定优先**（2026-12-03 20:57 回退）：
            #   ⚠️ 曾试过「agent 泳道独立 ⇒ 不采信客户端指定的模型」，
            #      **实测有害，立即回退**（用户 2026-12-03 20:55 反馈）：
            #      · opencode **每轮都带 tools**（实测 172 个 agent 请求里 95%），
            #        ⇒ 「普通问答」和「工具调用」**在请求层无法区分**；
            #      ⇒ 泳道接管 ⇒ 连**纯问答**也被换成快档模型
            #        （实测：用户选了 netsec-glm ⇒ 实际拿到 qwen3.7-max / doubao）；
            #      ⇒ **用户明确选的模型必须赢**（普通问答与工具调用都一样）。
            #   ⇒ 泳道只在**客户端没指定模型**（auto）时起作用。
            #
            # ⭐⭐⭐ **2026-12-04：泳道接管回来了，但带判据 + 带披露**
            #   force_lane=True（由 do_POST 按 §_has_tool_history§ 与开关决定）⇒
            #   **忽略显式指定**，用泳道选出的模型。
            #   ⇒ 默认 force_lane=False ⇒ **行为与 12-03 回退后逐字一致**。
            if force_lane:
                return course, chosen
            return course, (explicit or chosen)
        # ⭐⭐⭐ **普通问答泳道走「强档」**（quality / split 模式）
        #   理由（用户拍板）：知识问答**答案质量就是产品** ⇒ 不该用 flash 档。
        #   旧行为：写死 DEFAULT_MODEL = deepseek-v4.1-flash（**flash 档**）⇒ 明确的缺陷。
        _mode = self.auto_tier_mode()
        if _mode in ("quality", "split"):
            try:
                _codes = self.model_codes_cached()
            except Exception:
                _codes = set()
            _strong = self._lane_candidates(_codes, agent_mode=False)
            if _strong:
                # ⭐⭐⭐ **旗舰优先**（2026-12-03）：知识问答泳道**答案质量就是产品**
                #   ⇒ 候选里若有旗舰（glm-5.3，用户事实：质量最高）⇒ **直接选它**
                #   ⇒ 不用 SPEED.pick（它按速度排 ⇒ 永远选 flash ⇒ 旗舰永远轮不上）
                #   ⚠️ 只在这一条泳道用：agent 泳道要的是延迟，不是质量。
                _flagship = CATALOG.pick_flagship(_strong)
                _q = (_flagship
                      if _flagship
                      else (SPEED.pick(_strong, CATALOG.MODEL_PRIORITY,
                                      prompt_chars=prompt_chars)
                            if SPEED.enabled() else CATALOG.pick_model(_strong)))
                return (course
                        or (os.environ.get("POLYMAS_COURSE", "") or "").strip()), \
                    (explicit or _q)
        return (course or (os.environ.get("POLYMAS_COURSE", "") or "").strip()), \
            (explicit or DEFAULT_MODEL)

    def _lane_candidates(self, codes, agent_mode: bool) -> list[str]:
        """⇒ 按**泳道**筛候选（档位分流的核心，2026-12-03 用户拍板）。

        ⭐ 模式（POLYMAS_AUTO_TIER）：
          · off    ⇒ 两条泳道都不筛（保持原行为）
          · quality⇒ 只把**普通问答**限制在强档（max/pro）
          · split  ⇒ agent 泳道限制在**快档**、普通问答限制在**强档**
        ⚠️ 某一档一个候选都没有 ⇒ 退回全部候选（别让网关没模型可用）。
        """
        mode = self.auto_tier_mode()
        allc = list(codes or [])
        if mode == "split" and agent_mode:
            fast = CATALOG.split_by_tier(allc)[1]
            return fast or allc
        if mode in ("quality", "split") and not agent_mode:
            strong = CATALOG.split_by_tier(allc)[0]
            return strong or allc
        return allc

    def _default_agent_course(self) -> str:
        """agent 场景的**默认课** = 一门课代表课（hikeAiCourse）。

        ⚠️⚠️ **2026-12-02 夜：函数改名**（原来叫 `_fastest_course` ⇒ **名不副实**）
           它**从不测速、从不比较**，规则只有两条：
             ① 配置里的默认课（若它也是课代表）⇒ 尊重用户选择；
             ② 否则 ⇒ 课程列表里**第一门**课代表课。
           ⇒ 名字里的 "fastest" 会让人以为它在挑最快的课 ⇒ 误导 ⇒ 改名。
        """
        want = (os.environ.get("POLYMAS_COURSE", "") or "").strip()
        try:
            cs = self.courses()
        except Exception:
            cs = []
        names = [str(c.get("courseName")) for c in cs
                 if c.get("courseType") == "hikeAiCourse"]
        if want and any(want in n or n in want for n in names):
            return want
        return names[0] if names else want

    #: 旧名保留（文档/别处可能还在用）
    _fastest_course = _default_agent_course

    def _split_course_only(self, model_str: str) -> str:
        """⇒ 只从 model 串里取**课程**（auto 用；模型段不参与）。

        ⭐ 规则跟 split_model 一致（扁平别名 + 「课程/模型」两段式），
           但**只认课程** ⇒ 「polymas/auto/国家安全教育」取得到课程，
           「polymas/auto/glm-5.3」取不到（那是模型）。
        """
        parts = [p for p in str(model_str or "").split("/") if p]
        if parts and parts[0].lower() in ("polymas", "polymas-openai"):
            parts = parts[1:]
        if parts and parts[0].lower() == self.AUTO_ALIAS:
            parts = parts[1:]
        if not parts:
            return ""
        # 扁平别名（netsec / netsec-glm / wlkj…）
        try:
            tbl = self.alias_table()
        except Exception:
            tbl = {}
        if len(parts) == 1 and parts[0].lower() in tbl:
            parts = [p for p in tbl[parts[0].lower()].split("/") if p]
        # 最后一段若是模型码 ⇒ 去掉（课程在前面）
        if len(parts) >= 2 and self._match_model_code(parts[-1]):
            parts = parts[:-1]
        if len(parts) == 1 and self._match_model_code(parts[0]):
            return ""
        return "/".join(parts)

    def _course_model_codes(self, course: str) -> set[str]:
        """⇒ 某门课**自己的**上游模型码（启动探测时顺手记下的 ⇒ 不打上游）。

        ⭐⭐⭐ 为什么必须有（2026-12-02 夜）：
           候选池原来取**所有课代表的并集** ⇒ 可能挑中**目标课不支持**的模型
           ⇒ 上游失败 ⇒ 而且这次失败会被记进 registry（ok=False）
           ⇒ **路由器学到一条假教训** ⇒ 越用越慢。
        """
        per = getattr(self, "_course_models", None) or {}
        if not per or not course:
            return set()
        for name, codes in per.items():
            if name == course or course in name or name in course:
                return set(codes)
        return set()

    def resolve(self, course: str) -> dict:
        """course 可以是：课程名（模糊匹配）、courseId、appCode。

        ⚠️ 匹配要**容错**：用户会打「网络安全」想指「网络空间安全导论」，
        也会打「国家安全」想指「国家安全教育」⇒ 用「子串 + 字符覆盖率」两级匹配。
        """
        cs = self.courses()
        if not cs:
            # ⚠️ 空列表几乎总是「凭证过期」（school_id 取不到 ⇒ 接口 401 ⇒ 空）
            #    ⇒ 明确说出来，别让用户以为「课程不存在」
            raise RuntimeError(
                "拿不到课程列表（凭证可能已过期）。"
                "网关会自动从上游平台 sidecar 续期；若仍失败，"
                "可手动跑：ssh sidecar@192.0.2.10 "
                "'docker exec ru41-sidecar sh -c "
                "\"cd /app && xvfb-run -a python3 -u /scripts/refresh_polymas_session.py\"'")
        hit = None
        if not course:
            # 没指定课程 ⇒ 取第一门「有 AI 课代表」的课
            # （图谱课走另一套平台、翻转课没有 AI 学伴 ⇒ 都不算）
            for c in cs:
                if c.get("courseType") == "hikeAiCourse":
                    hit = c
                    break
        # 1) courseId / 课程全名 精确
        if hit is None:
            for c in cs:
                if str(c.get("courseId")) == str(course) or c.get("courseName") == course:
                    hit = c
                    break
        # 2) 子串（"国家安全" ⊂ "国家安全教育"）
        if hit is None:
            for c in cs:
                name = str(c.get("courseName", ""))
                if course and (course in name or name in course):
                    hit = c
                    break
        # 3) 字符覆盖率最高的那门
        if hit is None and course:
            best, best_score = None, 0.0
            for c in cs:
                name = str(c.get("courseName", ""))
                if not name:
                    continue
                common = sum(1 for ch in set(course) if ch in name)
                score = common / max(1, len(set(course)))
                if score > best_score:
                    best, best_score = c, score
            if best_score >= 0.6:
                hit = best

        if hit is None:
            # 没匹配到课程 ⇒ course 本身可能已经是 appCode（直接用）
            cid = str(course)
        else:
            cid = str(hit["courseId"])
        if cid in self._agents:
            return self._agents[cid]

        # ★ 图谱课（courseType == "mapCourse"）：不在 polymas 云端 ⇒ 另一套平台
        if hit is not None and hit.get("courseType") == "mapCourse":
            m = self.mapc.map_info(cid)
            info = {
                "kind": "mapCourse",
                "courseId": cid,
                "courseName": hit.get("courseName"),
                "classId": hit.get("classId"),
                "mapUid": m.get("mapUid"),
                "scMapUid": m.get("scMapUid"),
                "mapName": m.get("mapName"),
                "mapCredit": m.get("mapCredit"),
                "mapClassHour": m.get("mapClassHour"),
                "mapDesc": m.get("mapDesc"),
            }
            self._agents[cid] = info
            return info

        # ★ 翻转课（courseType == "spocCourse"）：第三套平台（wenda.upstream.example.com）
        #   实测（2026-11-30）：这 3 门课在 polymas 云端**没有 AI 学伴**
        #   （getByCourseId → data:null；queryAgentDetail → 「助手不存在」），
        #   它们的 AI 在上游平台主站那侧（aiAbutment/…/findRepresentative），
        #   而本账号实测那接口返回 **空数组** ⇒ 没有可用的 AI 助教。
        #   ⇒ 明确报出来，别让用户以为「课程不存在」。
        if hit is not None and hit.get("courseType") == "spocCourse":
            info = {
                "kind": "spocCourse",
                "courseId": cid,
                "courseName": hit.get("courseName"),
                "linkUrl": hit.get("linkUrl"),
                "note": ("翻转课的 AI 在上游平台主站（wenda.upstream.example.com）那侧，"
                         "polymas 云端没有它的 AI 学伴；本账号实测该课也没有"
                         "配置 AI 助教（findRepresentative 返回空）⇒ 暂不可用"),
            }
            self._agents[cid] = info
            return info

        agent = self.up.agent_of_course(cid)
        if not agent:
            raise KeyError(f"这门课没有 AI 学伴：{course}")
        agent["kind"] = "hikeAiCourse"
        agent["courseId"] = cid
        agent["courseName"] = (hit or {}).get("courseName")
        self._agents[cid] = agent
        return agent

    # ── 上游熔断（2026-12-02 加）──────────────────────────────
    #
    # ⭐⭐⭐ **为什么需要**（实测 2026-12-02 12:48~13:00）：
    #   polymas 侧网络整体不可达（**直连上游**报
    #   `SSL handshake operation timed out` ⇒ 不是网关的问题）。
    #   ⇒ 网关每次请求：超时 120s × 重试 1 次 = **干等 240s**
    #   ⇒ 客户端（opencode）再重试 ⇒ 用户看到「一直在转」，
    #      而那个 8 小时的会话（23:25→07:49）就是这么来的。
    # ⇒ 熔断：连续失败到阈值 ⇒ **立刻快速失败**并说清楚原因，
    #    免得把「上游挂了」伪装成「模型很慢」。
    BREAKER_FAILS = 3          # 连续失败（连不上/报错）几次就开闸
    # ⭐⭐ **超时用更高的门槛**（2026-12-02 夜）
    #   读超时往往只是「上游这次慢」（18 万字上下文）⇒ 不该立刻熔断全站。
    BREAKER_TIMEOUT_FAILS = 6
    BREAKER_COOLDOWN = 60      # 开闸后多少秒内直接快速失败

    # ── 超时/长上下文的判定（半构造的 Gateway 也要安全）──
    def _timeout_for(self, prompt_chars: int) -> int:
        """⇒ 读超时（按规模分档）；cfg 不在 ⇒ 退回 120。"""
        try:
            return int(self.cfg.timeout_for(prompt_chars))
        except Exception:
            return 120

    def _long_ctx(self, question: str) -> bool:
        """⇒ 这次是不是「长上下文」（决定读超时按长档给、也决定超时算不算「慢」）。"""
        try:
            return len(question or "") >= int(self.cfg.timeout_long_chars)
        except Exception:
            return False

    def _breaker_open(self) -> bool:
        """熔断是否已开（上游连不上 ⇒ 别再干等）。"""
        if (self._up_fails < self.BREAKER_FAILS
                and self._up_timeouts < self.BREAKER_TIMEOUT_FAILS):
            return False
        return (time.time() - self._up_fail_at) < self.BREAKER_COOLDOWN

    def _breaker_fail(self, timeout: bool = False, soft: bool = False) -> None:
        """记一次上游失败。

        ⭐⭐ **「上游慢」与「上游挂了」在传输层长得一样**（都是 socket 读超时）
           ⇒ 只能靠**上下文规模**区分：
             · **短上下文**上超时（长档阈值用不上）⇒ 多半是上游挂了 ⇒ 记硬失败；
             · **长上下文**上超时（本来就允许它慢几分钟）⇒ 算「慢」⇒ 门槛更高
               ⇒ 别因为一次慢请求就把全站熔断 60 秒。
        """
        if timeout and soft:
            self._up_timeouts += 1
        else:
            self._up_fails += 1
        self._up_fail_at = time.time()

    def _breaker_ok(self) -> None:
        self._up_fails = 0
        self._up_timeouts = 0

    def _breaker_error(self) -> RuntimeError:
        return RuntimeError(
            f"上游暂时不可用（连续失败 {self._up_fails} 次 / 超时 "
            f"{self._up_timeouts} 次，{self.BREAKER_COOLDOWN}s 内不再重试）。"
            "这是 polymas 侧的网络/服务问题，不是请求本身的问题；"
            "稍等一会儿再试，或先用 aixueban 那个网关。")

    # ── 问一句 ──
    def ask(self, course: str, question: str, model: str = DEFAULT_MODEL,
            retries: int = 1, clean_time: str = "") -> tuple[str, str]:
        """问一句，返回 (answer, reasoning)。

        model = **上游**模型码（如 "glm-5.3"）；空/None ⇒ 用课程默认模型。
        """
        # ⭐ 上游会话游标：显式参数优先；否则取 do_POST 记下的那一个
        clean_time = clean_time or self._take_clean_time()
        self._forward_clean_time(clean_time)
        target = self.resolve(course)
        if target.get("kind") == "spocCourse":
            raise KeyError(target.get("note") or
                           f"翻转课没有可用的 AI 学伴：{course}")
        if target.get("kind") == "mapCourse":
            # ⭐ 图谱课其实有**两条路**（2026-12-03 实测，别再写成一句「不能切」）：
            #   ① Dify 路（kg-qa-deepseek-R1）：**查课程知识库**，但换不了模型
            #   ② AI 学伴路（kg-kimi 等）：**能切模型**，但不查课程知识库
            kg_model = KG_ASSISTANT_MODELS.get((model or "").strip().lower())
            if kg_model:
                return self._ask_map_assistant(target, question, kg_model,
                                               retries)
            if model and model != DEFAULT_MODEL:
                raise ValueError(
                    f"图谱课（{target.get('courseName')}）的**课程问答路**换不了模型："
                    f"它的 Dify workflow 固定为 kg-qa-deepseek-R1。"
                    f"想换模型请显式指定 AI 学伴路的模型码："
                    f"{'、'.join(sorted(KG_ASSISTANT_MODELS))}"
                    f"（但那条路**不查课程知识库**）。")
            return self._ask_map(target, question, retries)
        if (model or "").strip().lower() in KG_ASSISTANT_MODELS:
            raise ValueError(
                f"模型 {model} 是**图谱课 AI 学伴路**专用的"
                f"（图谱课：程序设计基础 / 高等数学I(理)）；"
                f"课代表课请用上游模型码（如 glm-5.3）。")
        if self._breaker_open():
            raise self._breaker_error()
        last = ""
        for _ in range(max(1, retries + 1)):
            try:
                answer, reasoning, events = self.up.chat(
                    target["appCode"], question, model or DEFAULT_MODEL,
                    # ⭐⭐ 读超时按 prompt 规模给（大上下文上游更慢 ⇒ 更长）
                    timeout=self._timeout_for(len(question)))
            except Exception as e:
                # ⚠️ **传输层失败**（超时 / SSL / 连接）⇒ 计入熔断
                #    ⭐ 长上下文上的读超时算「慢」（门槛更高）
                _to = isinstance(e, TimeoutError)
                self._breaker_fail(timeout=_to, soft=_to and self._long_ctx(question))
                raise
            self._breaker_ok()
            if "ERROR" in events and not answer:
                last = answer
                continue
            if is_bad_answer(answer, question):
                last = answer
                continue
            self._trace("answer", answer,
                        {"reasoning": reasoning, "course": course, "model": model})
            return answer, reasoning
        return last, ""

    def _ask_map(self, target: dict, question: str,
                 retries: int) -> tuple[str, str]:
        """图谱课提问（另一套平台）。

        ⚠️ 判据跟 polymas 课代表共用，但「退化」不能看长度——图谱课的答案
           本来就可能是短句。判据里 is_degenerate 只看形态，安全。

        ⚠️⚠️ **上游会偶发崩**（2026-11-30 实测）：Dify workflow 里有个 Python
           代码节点对某个输入做 `json.loads()`，**偶发**收到空串 ⇒
           `JSONDecodeError: Expecting value: line 1 column 1` ⇒ 整个 workflow 500。
           ⇒ 实测二分 6 种输入都**没能复现** ⇒ 是**概率性**的上游 bug，
              不是某个关键词触发的。
           ⇒ 所以：**上游报错也要重试**（只重试判据失败是不够的）。
        """
        last = ""
        last_err = ""
        for attempt in range(max(1, retries + 1)):
            try:
                answer, _conv, _events = self.mapc.chat(
                    target["mapUid"], target["scMapUid"], question)
            except Exception as e:
                last_err = str(e)
                if attempt < max(1, retries + 1) - 1:
                    continue          # ⇒ 概率性故障 ⇒ 重试
                raise
            if is_bad_answer(answer, question):
                last = answer
                continue
            # ⚠️⚠️ **这里曾经踩过一个 NameError**（2026-12-01 抓出）：
            #   这行原来写的是 {"course": course, "model": model}，
            #   而 `_ask_map(self, target, question, retries)` **没有** course/model 两个形参
            #   ⇒ 上游一旦给出**好答案**（过了 is_bad_answer）就 NameError
            #   ⇒ **图谱课非流式路径 100% 失效**（502）。
            #   ⇒ 症状极具欺骗性：上游报错时走 except 分支（不经过这行）⇒ 看着像"上游崩了"，
            #     其实"上游正常"才是触发条件。
            # ⇒ 图谱课的模型是**固定**的 Dify workflow ⇒ 照实写，别引用不存在的变量。
            self._trace("answer", answer,
                        {"course": target.get("courseName"),
                         "model": "kg-qa-deepseek-R1"})
            return answer, ""
        return last, ""

    def _ask_map_assistant(self, target: dict, question: str,
                            kg_model: str, retries: int) -> tuple[str, str]:
        """图谱课的 **AI 学伴路**（指定模型 ⇒ 换模型，但**不查课程知识库**）。

        ⚠️ 与 _ask_map（Dify 路）的区别就是**知识**：
           Dify 路能答「4 学分 72 学时 + 考核比例」（来自课程知识库），
           AI 学伴路实测答「64 学时」（模型先验）⇒ 别把两条路的答案当一回事。
        """
        last = ""
        for attempt in range(max(1, retries + 1)):
            try:
                answer, _conv = self.mapc.chat_assistant(
                    target["mapUid"], target["scMapUid"], question, kg_model,
                    target.get("courseName") or "")
            except Exception:
                if attempt < max(1, retries + 1) - 1:
                    continue
                raise
            if is_bad_answer(answer, question):
                last = answer
                continue
            self._trace("answer", answer,
                        {"course": target.get("courseName"),
                         "model": kg_model, "path": "kg-assistant"})
            return answer, ""
        return last, ""

    # ── 流式提问 ──
    def ask_stream(self, course: str, question: str,
                   model: str = DEFAULT_MODEL, clean_time: str = ""):
        """生成器：yield ("reasoning"|"answer", 文本)。

        ⭐ **思考过程也透出来** —— 上游 REASONING 事件里是真实的推理链
        （实测 229 字："需要优先参考给的参考资料… 先抓核心：17-3+2=16。
        步骤：原有17，送出3，剩14；又买2，变16。答案16个。"）。
        OpenAI 兼容层里放在 `reasoning_content` 字段（DeepSeek/OpenRouter 约定）。

        图谱课和课代表**都**是真流式（上游吐一段转一段）。
        """
        # ⭐ 上游会话游标：显式参数优先；否则取 do_POST 记下的那一个
        clean_time = clean_time or self._take_clean_time()
        self._forward_clean_time(clean_time)
        target = self.resolve(course)
        if target.get("kind") == "mapCourse":
            kg_model = KG_ASSISTANT_MODELS.get((model or "").strip().lower())
            if kg_model:
                parts: list[str] = []
                for piece in self.mapc.chat_assistant_stream(
                        target["mapUid"], target["scMapUid"], question,
                        kg_model, target.get("courseName") or ""):
                    parts.append(piece)
                    yield ("answer", piece)
                self._trace("answer", "".join(parts),
                            {"course": course, "model": kg_model,
                             "stream": True, "path": "kg-assistant"})
                return
            parts: list[str] = []
            for piece in self.mapc.chat_stream(target["mapUid"],
                                               target["scMapUid"], question):
                parts.append(piece)
                yield ("answer", piece)
            self._trace("answer", "".join(parts),
                        {"course": course, "model": model, "stream": True})
            return
        if self._breaker_open():
            raise self._breaker_error()
        body = self.up._build_chat_body(target["appCode"], question,
                                         model or DEFAULT_MODEL)
        ans: list[str] = []
        rsn: list[str] = []
        self._reset_stream_events()
        try:
            # ⭐⭐ 读超时按 prompt 规模给（大上下文上游更慢 ⇒ 更长）
            for kind, text in self.up._chat_events(
                    body, self._timeout_for(len(question))):
                if kind == "answer":
                    ans.append(text)
                    yield (kind, text)
                elif kind == "reasoning":
                    rsn.append(text)
                    yield (kind, text)
                else:
                    # ⭐⭐⭐ 上游的**非答复**事件不许静默丢（2026-12-04）
                    self._note_stream_event(kind, text)
        except Exception as e:
            # ⚠️ **传输层失败** ⇒ 计入熔断（别让客户端干等 240s×N）
            #    ⭐ 长上下文上的读超时算「慢」（门槛更高）
            _to = isinstance(e, TimeoutError)
            self._breaker_fail(timeout=_to, soft=_to and self._long_ctx(question))
            raise
        self._breaker_ok()
        _tls = getattr(self, "_tls", None)
        _evs = list(getattr(_tls, "stream_events", None) or []) if _tls is not None else []
        self._trace("answer", "".join(ans),
                    {"reasoning": "".join(rsn), "course": course,
                     "model": model, "stream": True,
                     "events": [{"kind": k, "text": t} for k, t in _evs]})
        if _evs and (not "".join(ans).strip()
                     or any("error" in str(k).lower() for k, _ in _evs)):
            print("[polymas-openai] ⚠ 上游非答复事件："
                  + _fmt_stream_events(_evs))

        # ⭐⭐⭐ 事件要**交给 handler**：心跳会把生成器放到**工作线程**跑
        #   ⇒ thread-local 在 handler 线程里取不到（2026-12-05 04:07 实测）
        #   ⇒ 用哨兵帧传出去（心跳原样转发 item）。
        yield ("__events__", list(_evs))

    # ── 上游模型发现 ──
    def upstream_models(self, course: str = "") -> list[dict]:
        """某门课（或全部课代表课）的上游可选模型列表。

        ⚠️ 图谱课**不能切模型**（Dify workflow 的 taskName 固定）⇒ 返回 []。
        """
        if course:
            target = self.resolve(course)
            if target.get("kind") == "mapCourse":
                return kg_assistant_models()
            return self.up.models(target["appCode"])
        out: list[dict] = []
        seen: set[str] = set()
        for c in self.courses():
            if c.get("courseType") == "mapCourse":
                continue
            agent = self.up.agent_of_course(str(c.get("courseId")))
            if not agent:
                continue
            for m in self.up.models(agent["appCode"]):
                code = m.get("modelCode")
                if code and code not in seen:
                    seen.add(code)
                    out.append(m)
        # ⭐ 图谱课的 AI 学伴模型（只在图谱课上有意义 ⇒ 单独标注）
        for m in kg_assistant_models():
            if m["modelCode"] not in seen:
                seen.add(m["modelCode"])
                out.append(m)
        return out

    def upstream_model_codes(self) -> set[str]:
        """⇒ 所有课代表的模型码并集（**顺手留下每课的映射**）。

        ⭐⭐⭐ **2026-12-02 夜**：以前这里直接把 `upstream_models()` 压成并集
           ⇒ 「哪门课有哪些模型」这个映射**被扔掉** ⇒
           auto 用并集挑模型 ⇒ 可能挑中**该课不支持**的模型 ⇒ 上游失败，
           而这次失败还会被记进 registry ⇒ **路由器学到一条假教训**。
           ⇒ 现在同一批上游请求（**不增加任何流量**）顺便留下每课映射。
        """
        out: set[str] = set()
        per: dict[str, list[str]] = {}
        for c in self.courses():
            if c.get("courseType") == "mapCourse":
                continue
            name = str(c.get("courseName") or "")
            agent = self.up.agent_of_course(str(c.get("courseId")))
            if not agent:
                continue
            for m in self.up.models(agent["appCode"]):
                code = m.get("modelCode")
                if not code:
                    continue
                out.add(str(code))
                if name:
                    per.setdefault(name, []).append(str(code))
        # ⭐ 图谱课的 AI 学伴模型码也要进「模型码集合」
        #   ⇒ 否则 split_model 认不出「课程/kg-kimi」⇒ 会把它当课程名的一部分。
        out |= set(KG_ASSISTANT_MODELS)
        with self._lock:
            self._course_models = per
        return out

    def model_codes_cached(self, ttl: int = 600) -> set[str]:
        """上游模型码集合（缓存 10 分钟，避免每次请求都打 4 次 HTTP）。

        ⭐⭐ **重探不挡请求**（stale-while-revalidate）：
           探一次要打 **8 个**上游 HTTP（4 门课代表 × agent + models），几秒钟
           ⇒ 放在锁里 ⇒ 撞上刷新窗口的请求要干等 ⇒ 而「auto 要最快」正是这个
           网关存在的理由 ⇒ 不能堵。
           ⇒ **已有缓存就拿旧值立刻返回**；**从没探到过**才等
           （不然 `split_model` 会认不出模型码 ⇒ 路由会退化成默认模型）。
        """
        cached = self._model_codes
        if not self._model_lock.acquire(blocking=(cached is None)):
            return cached or set()
        try:
            if self._model_codes is None or \
                    time.time() - self._model_codes_at > ttl:
                try:
                    self._model_codes = self.upstream_model_codes()
                    self._model_codes_at = time.time()
                except Exception:
                    # 拉不到就别缓存空集，下个请求再试
                    return self._model_codes or set()
            return self._model_codes or set()
        finally:
            self._model_lock.release()

    def split_model(self, model_str: str) -> tuple[str, str]:
        """把 model 字段拆成 (课程, 上游模型)。

        支持的写法：
            polymas                              → 默认课程 + 默认模型
            polymas/国家安全教育                  → 指定课程
            polymas/国家安全教育/glm-5.3          → 指定课程 + 上游模型
            国家安全教育                          → 同上（无前缀）
            国家安全教育/glm-5.3                  → 同上
            glm-5.3                               → **默认课程 + 该模型**
                                                     （客户端从 /v1/models 选的就是这种）

        ⚠️ 判「最后一段是模型还是课程的一部分」靠**上游模型码集合**，
           不靠猜 ⇒ 课程名里带斜杠也不会误判。
        ⚠️ 模型码**大小写不敏感**匹配（`/v1/models` 里既有 `glm-5.3`
           也有 `Doubao-Seed-2.1-pro` ⇒ 客户端传的大小写可能不同）。
        """
        parts = [p for p in str(model_str or "").split("/") if p]
        if parts and parts[0].lower() in ("polymas", "polymas-openai"):
            parts = parts[1:]
        # ⭐⭐ **扁平别名**（给 opencode 用）：
        #   opencode 的 model id 里**不能有 `/`**（那是 provider 分隔符）
        #   ⇒ 「课程 + 上游模型」这种组合没法用 `课程/模型` 表达
        #   ⇒ 用一张**单段**别名表来表达（见 MODEL_ALIASES）。
        #   例：`netsec-glm` → `网络空间安全导论/glm-5.3`。
        # ⭐ 别名表 = **静态基线 + 运行时探测**（下学期课名变了 ⇒ 探测表跟着变，
        #   静态基线保留 ⇒ 旧配置永不失效）。
        tbl = self.alias_table()
        if len(parts) == 1 and parts[0].lower() in tbl:
            parts = [p for p in tbl[parts[0].lower()].split("/") if p]
        up_model = ""
        if len(parts) >= 2:
            hit = self._match_model_code(parts[-1])
            if hit:
                up_model = hit
                parts = parts[:-1]
        elif len(parts) == 1:
            # 单段：可能是**裸模型码**（客户端从 /v1/models 直接选的那种）
            hit = self._match_model_code(parts[0])
            if hit:
                up_model = hit
                parts = []          # ⇒ 课程留空 ⇒ 用默认课程
        return "/".join(parts), up_model

    def _match_model_code(self, s: str) -> str:
        """在上游模型码集合里找（大小写不敏感），找到返回**规范写法**。"""
        if not s:
            return ""
        try:
            codes = self.model_codes_cached()
        except Exception:
            return ""
        if s in codes:
            return s
        low = s.lower()
        for c in codes:
            if c.lower() == low:
                return c
        return ""


# ─────────────────────────────── OpenAI 兼容层 ───────────────────────────────


def _with_heartbeat(gen, on_heartbeat, interval: float):
    """⇒ 迭代 gen；**静默超过 interval 秒**就调一次 on_heartbeat()。

    ⭐⭐⭐ **为什么需要**（2026-12-02 真实流量）：
       agent 路径的答复必须**收齐上游 JSON**才能解析 ⇒ 答复段天然静默。
       实测那次：思考 222.8s + **完全静默 161.6s** ⇒ 客户端 2.7 分钟一个字都收不到，
       看起来像卡死。超时放宽只是「不再报错」，**没有解决「像卡死」**。

    ⭐ 帧格式用 **SSE 注释**（`: keep-alive\n\n`）⇒ 按 SSE 规范会被客户端忽略
       ⇒ 只用来让**客户端的读计时器别到点**，不污染对话内容。

    ⚠️ **默认关**（`POLYMAS_HEARTBEAT=0`）⇒ 生产行为不变。
    """
    if interval <= 0:
        for item in gen:
            yield item
        return
    # ⚠️ 上游可能长时间不产出 ⇒ 用「工作线程 + 队列」才能在**静默期**发心跳
    #    （本函数在调用方的线程里跑 ⇒ 发帧仍然由调用方线程做 ⇒ 不碰 wfile 线程安全）
    import queue
    import threading
    q: "queue.Queue" = queue.Queue(maxsize=256)

    def _worker():
        try:
            for it in gen:
                q.put(("i", it))
        except Exception as e:      # 上游异常要原样传给调用方
            q.put(("e", e))
        q.put(("eof", None))

    th = threading.Thread(target=_worker, daemon=True, name="polymas-hb")
    th.start()
    last = time.time()
    while True:
        try:
            kind, payload = q.get(timeout=0.5)
        except queue.Empty:
            # ⭐ **静默期** ⇒ 续命客户端的读计时器
            if on_heartbeat is not None and (time.time() - last) >= interval:
                on_heartbeat()
                last = time.time()
            continue
        if kind == "i":
            yield payload
            last = time.time()
        elif kind == "e":
            raise payload
        else:
            return


def _openai_chunk(piece: str, reasoning: bool = False) -> bytes:
    """一个 OpenAI SSE chunk。

    ⭐ `reasoning_content` 是 DeepSeek / OpenRouter 的约定字段 ⇒
    客户端（opencode、Cherry Studio…）能单独渲染「思考过程」。
    """
    delta = ({"reasoning_content": piece} if reasoning
             else {"content": piece})
    chunk = {"id": "chatcmpl-polymas", "object": "chat.completion.chunk",
             "created": int(time.time()), "model": "polymas",
             "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
    return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()


def _openai_done() -> bytes:
    done = {"id": "chatcmpl-polymas", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": "polymas",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    return ("data: " + json.dumps(done, ensure_ascii=False) + "\n\n").encode()


def _openai_finish(reason: str) -> bytes:
    """收尾帧（`finish_reason` 可变：`stop` / `tool_calls`）。"""
    done = {"id": "chatcmpl-polymas", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": "polymas",
            "choices": [{"index": 0, "delta": {}, "finish_reason": reason}]}
    return ("data: " + json.dumps(done, ensure_ascii=False) + "\n\n").encode()


def _openai_usage_chunk(usage: dict) -> bytes:
    """收尾的 `usage` 帧（OpenAI 规范：**choices 为空数组**）。

    ⭐⭐ **为什么要发**（2026-12-02 实测驱动）：
       opencode 的 **auto-compact 阈值**依赖 token 数
       （`measured` = 上一条 assistant 消息的 usage 之和）。
       网关以前**报 0 token** ⇒ 客户端的上下文占用被严重低估
       ⇒ compact 阈值形同虚设 ⇒ 会话无限涨 ⇒ 最后被网关悄悄截断。
       ⇒ 现在按 opencode 同口径（字符 ÷ 4）估算并回报（见 `polymas_tokens.py`）。
    """
    chunk = {"id": "chatcmpl-polymas", "object": "chat.completion.chunk",
             "created": int(time.time()), "model": "polymas",
             "choices": [], "usage": usage}
    return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()


def _openai_tool_call_chunk(index: int, call_id: str, name: str = "",
                            arguments: str = "") -> bytes:
    """一个 `tool_calls` 增量的 SSE 帧。

    ⭐ 形状照 OpenAI 规范：**两帧一组**
      ① `function.name` + `function.arguments:""` + `id` + `type`
      ② `function.arguments:"{…}"`（不带 id）
    （aixueban 的流式实现也是这个形状，见其 `agent_stream`。）
    """
    func: dict = {}
    if name:
        func["name"] = name
    if arguments:
        func["arguments"] = arguments
    tc: dict = {"index": index}
    if call_id:
        tc["id"] = call_id
        tc["type"] = "function"
    if func:
        tc["function"] = func
    chunk = {"id": "chatcmpl-polymas", "object": "chat.completion.chunk",
             "created": int(time.time()), "model": "polymas",
             "choices": [{"index": 0, "delta": {"tool_calls": [tc]},
                          "finish_reason": None}]}
    return ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()


def to_openai_stream(answer: str) -> list[bytes]:
    """把一整段回答切成 OpenAI SSE。

    ⚠️ 切块正则必须是 `[\\s\\S]` 而不是 `.`：
       `.` 默认**不匹配换行** ⇒ 用 `.` 会把换行**静默吃掉**
       （实测 118018 字符 → 114015，正好少 4003 个换行）
       ⇒ 对「让模型写代码」的场景是致命的（代码行会被粘成一行）。
       这个坑是被 `tools/test_gateway_protocol.py` 的字节级还原断言抓出来的。
    """
    out = []
    for piece in re.findall(r"[\s\S]{1,40}", answer) or [answer]:
        out.append(_openai_chunk(piece))
    out.append(_openai_done())
    out.append(b"data: [DONE]\n\n")
    return out


class Handler(BaseHTTPRequestHandler):
    gw: Gateway

    def log_message(self, fmt, *args):  # 安静一点
        pass

    def _json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_keepalive(self) -> None:
        """⇒ 给客户端发一个 SSE 注释帧（心跳）。
        
        ⭐ 按 SSE 规范 `: ...` 开头是**注释** ⇒ 客户端会忽略
           ⇒ 只用来续命客户端的读计时器，不污染内容。
        
        ⭐⭐ **2026-12-04 修**：这个方法原先**挂在 Gateway 上**
           （它用 `self.wfile` ⇒ **只有 Handler 才有 wfile**）
           ⇒ handler 里 `self._send_keepalive` 必然 AttributeError
           ⇒ **心跳从来没生效过**；而且一旦打开开关 ⇒ **每个流式请求都 502**。
           ⇒ 现在**只保留这一份**（挂在 Handler 上）⇒ 杜绝两份实现漂移。
        """
        try:
            self.wfile.write(b": keep-alive\n\n")
            self.wfile.flush()
        except Exception:
            pass

    def _check_auth(self) -> bool:
        """⭐ API key 校验（**没设 key 就直接放行**，向后兼容）。

        约定与 aixueban-openai 一致：`Authorization: Bearer <key>`。
        ⚠️ `/health` **不校验** ⇒ 监控探针不用带 key。
        """
        key = getattr(self.gw.cfg, "api_key", None)
        if not key:
            return True
        got = (self.headers.get("Authorization") or "").strip()
        if got == f"Bearer {key}":
            return True
        self._json(401, {"error": {"message": "无效的 API key",
                                   "type": "invalid_request_error"}})
        return False

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/health":
            # ⭐⭐ **顺带报告「跑的是不是最新代码」**
            #   （源码比进程新 ⇒ 跑的是旧代码 ⇒ 客户端/用户一眼能看出来）
            #   ⚠️ 形状保持兼容：`status` 仍是 "ok" ⇒ 老监控探针不受影响。
            _f = FRESH.freshness()
            self._json(200, {
                "status": "ok",
                "code_fresh": _f["fresh"],
                "started_at": _f["started_at_iso"],
                "source_newest": _f["source_newest_iso"],
                "stale_files": _f["stale_files"],
                # ⭐⭐⭐ **agent 泳道分模型的开关状态**（2026-12-04）
                #   "off"          = 不分（客户端指定了 ⇒ 就用它）
                #   "tool-history" = **只把「真在用工具」的轮次**分到泳道快档模型
                #                    （纯问答轮仍用你指定的模型）
                #   ⇒ 一眼能确认「分模型」到底在不在生效。
                "agent_lane_mode": _agent_lane_mode(),
                # ⭐⭐⭐ **上游会话游标**（2026-12-04）：off / agent / always
                "clean_time_mode": _clean_time_mode(),
            })
        elif path == "/v1/models":
            if not self._check_auth():
                return
            # 列出上游可选模型（4 门课代表实测是同一套 10 个）
            data = [{"id": "polymas", "object": "model", "owned_by": "polymas",
                     "kind": "default"}]
            try:
                for m in self.gw.upstream_models():
                    code = m.get("modelCode")
                    if not code:
                        continue
                    row = {"id": code, "object": "model", "owned_by": "polymas",
                           "display_name": m.get("modelName"),
                           "kind": m.get("kind") or "upstream"}
                    eff = m.get("reasoningEffort")
                    if eff:
                        row["reasoning_effort"] = str(eff).split(",")
                    data.append(row)
            except Exception:
                pass
            # ⭐ 告诉客户端**课程**怎么传（model 字段的语法）
            courses = []
            try:
                for c in self.gw.courses():
                    courses.append({
                        "name": c.get("courseName"),
                        "courseType": c.get("courseType"),
                        "model_syntax": f"polymas/{c.get('courseName')}",
                        "can_switch_model": c.get("courseType") == "hikeAiCourse",
                        "kg_models": (sorted(KG_ASSISTANT_MODELS)
                                      if c.get("courseType") == "mapCourse"
                                      else None),
                        "switch_note": (
                            "AI 学伴路可切模型（kg-*），但**不查课程知识库**；"
                            "不指定模型时走 Dify 路（查课程库、模型固定）"
                            if c.get("courseType") == "mapCourse" else ""),
                    })
            except Exception:
                pass
            # ⭐⭐ **扁平别名也进 /v1/models**（opencode 靠它选模型）
            #   opencode 的 model id 里不能带 `/` ⇒ 别名是**单段**的
            #   ⚠️ `kind` 让客户端能**按类型过滤**（同步脚本靠它筛掉组合别名，
            #      免得 opencode 的模型选择器被 40 个「课程×模型」塞满）。
            seen_ids = {r.get("id") for r in data}
            for alias, target in MODEL_ALIASES.items():
                if alias in seen_ids:
                    continue
                data.append({"id": alias, "object": "model",
                             "owned_by": "polymas", "probed": False,
                             "kind": "combo" if "/" in target else "course",
                             "display_name": f"{target}（别名 {alias}）"})
                seen_ids.add(alias)
            # ⭐⭐⭐ **运行时探测出来的别名**（下学期课名变了也能用）
            #   课程别名（拼音首字母·跨学期稳定）/ 组合别名 / 裸模型短名
            try:
                cat = self.gw.catalog()
                probed = cat.get("aliases", {})
                code_set = set(cat.get("codes", []))
            except Exception:
                probed = {}
                code_set = set()
            for alias, target in probed.items():
                if alias in seen_ids:
                    continue
                if "/" in target:
                    kind = "combo"
                elif target in code_set:
                    kind = "model"
                else:
                    kind = "course"
                data.append({"id": alias, "object": "model",
                             "owned_by": "polymas", "probed": True, "kind": kind,
                             "display_name": f"{target}（自动探测）"})
                seen_ids.add(alias)
            # ⭐ **auto** = 自动选最优（agent 走最快链路 + 最快模型）
            if "auto" not in seen_ids:
                data.append({"id": "auto", "object": "model",
                             "owned_by": "polymas", "kind": "auto",
                             "display_name": "自动探测最优（agent ⇒ 最快链路+最快模型）"})
            self._json(200, {"object": "list", "data": data,
                             "polymas_courses": courses})
        elif path == "/polymas/models":
            # 诊断用：某门课（或全部）的上游模型 + 思考强度档位
            try:
                course = ""
                if "?" in self.path:
                    import urllib.parse as _up
                    course = _up.parse_qs(self.path.split("?", 1)[1]).get("course", [""])[0]
                self._json(200, {"models": self.gw.upstream_models(course)})
            except Exception as e:
                self._json(500, {"error": {"message": str(e)}})
        elif path == "/polymas/env":
            # 诊断用：本机**能力清单** + 会注入给上游的那段文字
            try:
                self._json(200, ENV.report())
            except Exception as e:
                self._json(500, {"error": {"message": str(e)}})
        elif path == "/polymas/courses":
            gw = self.gw
            out = []
            for c in gw.courses():
                cid = str(c.get("courseId"))
                row = {
                    "courseId": c.get("courseId"), "courseName": c.get("courseName"),
                    "courseType": c.get("courseType"), "termName": c.get("termName"),
                    "classId": c.get("classId"),
                }
                if c.get("courseType") == "mapCourse":
                    # 图谱课：走另一套平台，身份是 mapUid
                    try:
                        m = gw.mapc.map_info(cid)
                        row["kind"] = "mapCourse"
                        row["map"] = {k: m.get(k) for k in
                                      ("mapUid", "scMapUid", "mapName", "mapCredit",
                                       "mapClassHour", "mapAttr")}
                    except Exception as e:
                        row["kind"] = "mapCourse"
                        row["error"] = str(e)
                elif c.get("courseType") == "spocCourse":
                    # 翻转课：第三套平台，polymas 云端没有它的 AI 学伴
                    row["kind"] = "spocCourse"
                    row["linkUrl"] = c.get("linkUrl")
                    row["note"] = "翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用"
                else:
                    try:
                        row["kind"] = "hikeAiCourse"
                        row["agent"] = gw.up.agent_of_course(cid)
                    except Exception as e:
                        row["error"] = str(e)
                out.append(row)
            self._json(200, {"courses": out})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path != "/v1/chat/completions":
            self._json(404, {"error": "not found"})
            return
        if not self._check_auth():
            return
        n = int(self.headers.get("Content-Length", "0"))
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._json(400, {"error": {"message": "bad json"}})
            return

        msgs = req.get("messages") or []
        # ⭐⭐ **agent 路径**（2026-12-01）：客户端带 `tools` ⇒ 走「提示词逼 JSON」
        #   ⇒ 上游吐 `{"action":"tool_call",…}` ⇒ 网关翻成标准 `tool_calls`。
        #   ⚠️ **上游不支持原生 tool_calls**（实测 6 种传法全无效）⇒ 只能走协议路线
        #      （机制照搬 aixueban-openai，见 `polymas_agent.py`）。
        #   ⚠️ **客户端不带 `tools` ⇒ 行为完全不变**（向后兼容，默认路径不变）。
        raw_tools = req.get("tools")
        if raw_tools is not None and not isinstance(raw_tools, list):
            LOG.request(status=400, ok=0, error="tools 必须是数组",
                        stream=int(bool(req.get("stream"))))
            self._json(400, {"error": {"message": "tools 必须是数组",
                                       "type": "invalid_request_error"}})
            return
        agent_mode = isinstance(raw_tools, list) and len(raw_tools) > 0
        # ⭐⭐⭐ **上游会话游标**（2026-12-04）：让上游每轮「从零开始」
        #   ⇒ 平台那个 (账号,课程) 默认会话历史不再污染我们的轮次
        #   （实测：带游标 ⇒ 上游答「这是我们的第一次对话」；
        #     不带 ⇒ 87.5% 的生产 reasoning 在回顾另一个任务：kaggle / CXR / 上传）
        #   ⚠️ 默认 off ⇒ 生产行为**逐字不变**；未知开关值一律当 off。
        _ct_mode = _clean_time_mode()
        clean_time = (_now_stamp()
                      if (_ct_mode == "always"
                          or (_ct_mode == "agent" and agent_mode))
                      else "")
        # ⭐ 用 thread-local 传下去（**不给 ask/ask_stream 加关键字参数**
        #   ⇒ 既有桩全部不受影响；12-04 实测踩过那个坑）
        try:
            self.gw.set_clean_time(clean_time)
        except Exception:
            pass
        # ⭐ **入站请求留痕**（结构摘要；零正文 ⇒ 隐私代价≈0）
        #    ⇒ 「opencode 给网关发了什么」一眼可见：顶层字段 / role 序列 /
        #       content 形态 / 工具清单 / 各 role 体量 / 哪些参数网关**没读**。
        try:
            LOG.incoming(req, agent=int(agent_mode))
        except Exception:
            pass
        # ⭐⭐⭐ **入站留证**（2026-12-04 用户要「看到具体内容」）：
        #   只有 `POLYMAS_TRACE_DIR` 设了才写 ⇒ **默认无副作用**
        #   ⇒ 写**客户端真的发来的东西**：顶层字段 / system 全文 / messages / tools
        #   ⚠️ 含用户代码与提示词 ⇒ **只写本地**（这个开关默认关）
        try:
            _roles = [str(m.get("role") or "") for m in msgs]
            _by_role: dict = {}
            for _m in msgs:
                _r = str(_m.get("role") or "")
                _c = AGENT._text_of(_m)
                _by_role[_r] = _by_role.get(_r, 0) + len(_c)
            _sys = "\n".join(AGENT._text_of(m) for m in msgs
                              if str(m.get("role") or "") in ("system", "developer"))
            # ⚠️ **不能引用 user_texts**：它在**下面**才定义 ⇒ NameError
            #    ⇒ 会被 except 静默吞掉 ⇒ 「trace 什么都没写」（踩过一次）
            _last_user = next((t for t in reversed(
                [AGENT._text_of(m) for m in msgs
                 if str(m.get("role") or "") == "user"]) if t), "")
            self.gw._trace(
                "incoming", _last_user or "(无 user 文本)",
                {"agent": bool(agent_mode),
                 "top": {k: req.get(k) for k in
                         ("model", "stream", "max_completion_tokens", "max_tokens")
                         if k in req},
                 "top_keys": sorted(req.keys()),
                 "msgs_count": len(msgs),
                 "roles": _roles[:40],
                 "chars_by_role": _by_role,
                 "system_len": len(_sys),
                 "system": _sys,
                 "last_user": _last_user,
                 "tools_names": list(AGENT.declared_tool_names(raw_tools) or [])
                 if agent_mode else [],
                 "messages": msgs,
                 "tools": raw_tools or []})
        except Exception:
            pass
        # ⭐⭐⭐ **opencode 自动压缩（checkpoint 汇总）请求**（2026-12-05）：
        #   最后一条 user 是固定那句「Update the existing checkpoint…」
        #   ⇒ 它只要一份摘要：**不需要工具、也不该被逼吐 {"action": …} JSON**
        #   ⇒ 开关 POLYMAS_COMPACT_LITE=1（默认关）时走轻量路径。
        #   ⚠️ 开关关 ⇒ 压缩请求仍走 agent 协议路径 ⇒ 行为**逐字不变**。
        compact_lite = bool(agent_mode and _compact_lite_mode()
                            and _is_compaction_request(msgs))
        #: 「协议模式」= 真正要工具协议的那条路（压缩轻量路径**不是**）
        proto_mode = bool(agent_mode and not compact_lite)
        allowed = AGENT.declared_tool_names(raw_tools) if agent_mode else []

        user_texts = [AGENT._text_of(m) for m in msgs
                      if str(m.get("role") or "") == "user"]
        question = "\n".join(t for t in user_texts if t)
        if proto_mode:
            # 本轮任务 = **最后一条** user 消息；历史由 polymas_agent 自己拼
            quest = AGENT.pick_quest(msgs, question)[1]
            # ⭐⭐⭐ **环境事实**（可选；默认**不注入** ⇒ 生产行为不变）
            #   ① 客户端事实：从 system 的 `<env>` 块抽（工作目录/平台/临时目录）
            #   ② 主机能力  ：`polymas_env` 探测（gh/git/docker/工具链…）
            #   ⚠️ 只给**客观事实**，不给指令（设计取向，不是实测结论）
            #   ⛔ 旧注释「整段转发 system 会被实测点爆：aixueban 转发 ⇒ 0/5 全挂」已作废：
            #      那是**别的项目 + 别的上游（dify 工作流）**的结论，本项目从未实测。
            env_extra = ""
            if _agent_inject_env():
                try:
                    sys_text = "\n".join(
                        AGENT._text_of(m) for m in msgs
                        if str(m.get("role") or "") in ("system", "developer"))
                    facts = ENV.extract_client_facts(sys_text)
                    env_extra = ENV.render(facts, ENV.detect())
                except Exception:
                    env_extra = ""
            question = AGENT.build_agent_question(
                msgs, raw_tools, quest,
                forward_system=_agent_forward_system(),
                env_extra=env_extra)
            # ⭐ **把拼出来的提问也落盘**（2026-12-01 加）：
            #   agent 路径的提问是网关**自己拼**的（对话记录 + 任务 + 工具清单 + 协议）
            #   ⇒ 出问题时**客户端看不到它** ⇒ 不落盘就没法排查。
            self.gw._trace("question", question,
                           {"agent": True, "tools": len(raw_tools),
                            "messages": len(msgs)})
        elif compact_lite:
            # ⭐⭐⭐ **压缩请求走轻量路径**（2026-12-05）：只要摘要
            #   ⇒ 不注入工具清单、不注入输出协议、**不解析也不派发 tool_call**
            quest = AGENT.pick_quest(msgs, question)[1]
            question = AGENT.build_plain_question(
                msgs, quest, forward_system=_agent_forward_system())
            self.gw._trace("question", question,
                           {"agent": True, "compact_lite": True,
                            "tools": 0, "messages": len(msgs)})
        # 课程可以放在 model 字段里（见 Gateway.split_model）：
        #   polymas / polymas/国家安全教育 / polymas/国家安全教育/glm-5.3
        #   国家安全教育 / 国家安全教育/glm-5.3
        model = str(req.get("model", "polymas"))
        course, up_model = self.gw.split_model(model)
        # ⭐⭐ **auto** = 自动选最优（用户需求：自动探测 + 自动挑最快的）
        #   agent 请求 ⇒ 课代表链路 + 优先级表里最快的上游模型
        #   普通问答  ⇒ 默认课程 + 默认模型（知识有用 ⇒ 不乱换课）
        try:
            is_auto = self.gw.is_auto(model)
        except Exception:
            is_auto = False
        # ⭐⭐⭐ **agent 泳道独立**（2026-12-03 用户拍板）：
        #   **只要请求带 tools ⇒ 模型由泳道决定，客户端指定的模型一律不采信。**
        #   ⇒ 客户端 model 字段对 agent 请求**只用来取课程**（课程有用），
        #     模型那部分**丢弃** ⇒ 交给 agent 泳道选路（快档 + 分桶实测自动跟随）。
        #   ⇒ 普通问答（非 agent）**照旧**走客户端指定的模型。
        #
        #   ⚠️ 为什么这样切（实测依据，不是猜）：
        #     · opencode 的 model 是**会话级**设置（714 会话里 712 个只用一个 model），
        #       且**同一会话里 agent 请求与普通问答从不混用**（0/714）
        #       ⇒ 「agent 用自己的模型」几乎不会造成语义歧义；
        #     · agent 是**协议活**（把工具调对）⇒ 强推理边际收益低，
        #       代价却是**延迟复利**（agent 多轮循环，每轮付一次）
        #       ⇒ 实测（大上下文同规模）：glm-5.3 中位 186.7s / tool_ok 62%
        #         vs qwen3.7-max 中位 33.8s / tool_ok 80%
        #       ⇒ **6 倍延迟 + 更低成功率**；
        #     · 且上游**不支持原生 tool_calls**（实测 6 种传法全无效）
        #       ⇒ agent 路径必须**缓冲完整 JSON 才能解析**
        #       ⇒ 思考时间**全额变成干等** ⇒ 强推理的代价无法被流式掩盖。
        #
        #   ⭐ **可观测**：换模型了必须看得见 ⇒ 记 `auto=2`（=泳道接管）
        #     且把「客户端指定了什么 / 实际用了什么」都写进日志。
        # ⭐⭐⭐ **客户端指定的模型一律优先**（2026-12-03 20:57 回退）：
        #   曾试过「agent 泳道独立 ⇒ 忽略客户端指定的模型」，**实测有害，已回退**：
        #   opencode 每轮都带 tools ⇒ 请求层分不出「问答」与「工具调用」
        #   ⇒ 泳道接管会把**用户明确选的模型也换掉**（选了 glm 却拿到 qwen）。
        #   ⇒ 规则回到最简也最符合直觉的一条：
        #      **客户端指定了 ⇒ 就用它（问答与工具调用一样）；没指定（auto）⇒ 泳道选路。**
        #
        # ⭐⭐⭐ **2026-12-04：泳道接管回来了**（用户要求「所有 agent 泳道走独立模型」）
        #   ⇒ 但**补上 12-03 缺的那两样**：
        #     ① **判据**：客户端历史里**有没有工具轨迹**（§_has_tool_history§）
        #        ⇒ 「这轮在干活」才接管；**纯问答轮不动**
        #        （12-03 回退的根因就是纯问答轮被换掉了 ⇒ 这次不重犯）
        #     ② **披露**：接管时记 §auto=2§，同一条日志里同时有
        #        model=（客户端指定的）与 upstream=（实际用的）⇒ **不许静默换模型**
        #   ⇒ 开关：§POLYMAS_AGENT_LANE_MODEL§（off / 1 / all），**默认 off**。
        agent_lane = False
        _lane_mode = _agent_lane_mode()
        if agent_mode and _lane_mode != "off":
            if _lane_mode != "off" and _has_tool_history(msgs):
                # ⚠️⚠️ **安全兜底**：该课的模型列表拿不到 ⇒ **不接管**
                #   （否则 resolve_auto 会退回**全量候选** ⇒ 里面混着**图谱课**的
                #     kg-* 模型 ⇒ agent 可能被派到另一条链路的模型上）
                try:
                    _ccodes = self.gw._course_model_codes(course or "")
                except Exception:
                    _ccodes = []
            else:
                _ccodes = []
            if _ccodes:
                try:
                    _c, _m = self.gw.resolve_auto(
                        model, agent_mode=True, prompt_chars=len(question),
                        force_lane=True)
                    if _m:
                        # ⭐ 课程沿用客户端指定的（课程有用），**模型改由泳道决定**
                        # ⚠️ 不能用 split_model 的原始 course（"auto" ⇒ 垃圾课程名）
                        _real_course = ""
                        try:
                            _real_course = self.gw._split_course_only(model)
                        except Exception:
                            _real_course = ""
                        if not _real_course:
                            try:
                                _known = {str(c.get("courseName"))
                                          for c in self.gw.courses()}
                            except Exception:
                                _known = set()
                            _real_course = (course if (course and course in _known)
                                            else "")
                        course = _real_course or _c or course
                        up_model = _m
                        agent_lane = True
                except Exception as e:
                    # ⚠️ 选路失败**不致命** ⇒ 退回原模型（保底能跑）
                    LOG.request(model=model, agent=1, auto=2,
                                status=200, ok=1,
                                error="agent泳道选路失败，用原模型：%s" % str(e)[:160])
        #: auto 字段：0=客户端指定 / 1=auto 选路 / **2=泳道接管**
        auto_flag = 2 if agent_lane else int(is_auto)
        if is_auto and not agent_lane:
            try:
                course, up_model = self.gw.resolve_auto(
                    model, agent_mode, prompt_chars=len(question))
            except Exception as e:
                LOG.request(model=model, agent=int(agent_mode), auto=1,
                            status=502, ok=0, error=str(e)[:200])
                self._json(502, {"error": {"message": f"自动选路失败：{e}",
                                           "type": "upstream_error"}})
                return
        if not course:
            course = os.environ.get("POLYMAS_COURSE", "")
        stream = bool(req.get("stream"))

        try:
            target = self.gw.resolve(course or "")
        except Exception as e:
            LOG.request(model=model, course=course, agent=int(agent_mode),
                        status=502, ok=0, error=str(e)[:200])
            self._json(502, {"error": {"message": str(e), "type": "upstream_error"}})
            return

        if not stream:
            _t0 = time.time()
            try:
                answer, reasoning = self.gw.ask(course or "", question,
                                                 up_model or DEFAULT_MODEL)
            except Exception as e:
                # ⭐ 失败也要记（⇒ 「快但一直失败」不算好模型）
                SPEED.REGISTRY.record(up_model or DEFAULT_MODEL,
                                       time.time() - _t0, ok=False)
                LOG.request(model=model, course=course,
                            upstream=up_model or DEFAULT_MODEL,
                            agent=int(agent_mode), stream=0,
                            auto=auto_flag,
                            ms=int((time.time() - _t0) * 1000),
                            status=502, ok=0, error=str(e)[:200])
                self._json(502, {"error": {"message": str(e),
                                          "type": "upstream_error"}})
                return
            # ⭐⭐ **去掉平台装饰**（「（AI生成）」尾巴）：
            #   上游平台课代表给每条答复都挂这个标记 ⇒ 不去掉的话，
            #   客户端每句话尾巴上都有一句平台标记（用户实测反馈）。
            #   ⚠️ 只精确去这一段，**不动**正文里真正的 `<br/>` 换行。
            msg = {"role": "assistant",
                   "content": AGENT.strip_provider_decoration(answer)}
            finish = "stop"
            _diag: dict = {}
            if proto_mode:
                # ⭐ 解析成工具调用 ⇒ 返回标准 `tool_calls`
                # ⭐⭐ 2026-12-03：改用 **safe 版** ⇒ 兜底不再伪装成功
                #    （剥掉裸 JSON 残片 + 明说「工具调用未派发」+ 留 diag 供日志查）
                kind, val = AGENT.parse_agent_reply_safe(answer, allowed, _diag)
                # ⭐⭐ **把这次真实观测喂给 auto 路由器**（延迟 + 成不成功）
                #   ⇒ `auto` 选路跟着**实际流量**走，而不是一张过期静态表
                #  ⭐⭐⭐ **ok = 上游成功返回了内容**；「是否调了工具」另记 tool_ok
                #     （旧口径 ok=(kind=="calls") ⇒ **用文本正常回答被记成失败**
                #      ⇒ 成功率被低估 ⇒ 明明最快的模型被 success_floor 降级）
                SPEED.REGISTRY.record(up_model or DEFAULT_MODEL,
                                       time.time() - _t0,
                                       ok=bool(kind == "calls"
                                               or str(val or "").strip()),
                                       tool_ok=(kind == "calls"),
                                       prompt_chars=len(question))
                if kind == "calls":
                    msg = {"role": "assistant", "content": None,
                           "tool_calls": AGENT.tool_calls_of(
                               val, stamp=str(time.time_ns()))}
                    finish = "tool_calls"
                else:
                    msg["content"] = AGENT.strip_provider_decoration(val)
            else:
                # ⭐⭐⭐ **非 agent 路径的成功也要记**（2026-12-02 夜补）
                #   旧行为：非 agent 路径**只在异常时记**（ok=False）⇒
                #   成功样本从不进 registry ⇒ 任何模型的成功率只会往下掉。
                SPEED.REGISTRY.record(up_model or DEFAULT_MODEL,
                                       time.time() - _t0,
                                       ok=bool(str(msg.get("content") or "").strip()),
                                       tool_ok=False, prompt_chars=len(question))
            if reasoning:
                # ⭐ **思考链也要清洗**（2026-12-02 实测）：
                #   thinking 模型会**在思考里把自己的输出 JSON 复述一遍**
                #   ⇒ 原样透传 ⇒ 客户端看到一大坨 JSON 转义草稿
                #   （实测一个会话 321208 字思考，其中 36% 是 JSON 复述）
                #   ⇒ 截断**只影响展示**，工具调用是从 answer 通道解析的 ⇒ 零功能影响。
                #   ⚠️ 装饰也要去掉：实测思考**开头**就挂着「（AI生成）」。
                msg["reasoning_content"] = AGENT.sanitize_reasoning(
                    AGENT.strip_provider_decoration(reasoning))
            # ⭐ **上游原始 thinking 落 trace**（默认关 ⇒ 无副作用）
            if reasoning:
                self.gw._trace("reasoning", reasoning,
                               {"agent": bool(agent_mode),
                                "model": up_model or DEFAULT_MODEL})
            # ⭐ **回报真实（估算）token** ⇒ 客户端的上下文预算才有依据
            _comp = str(msg.get("content") or "")
            if msg.get("tool_calls"):
                _comp += json.dumps(msg["tool_calls"], ensure_ascii=False)
            _usage = TOKENS.usage_for(question, _comp)
            # ⭐⭐ **按请求日志**（实时日志里就能看到这次请求发生了什么）
            LOG.request(model=model, course=course,
                        upstream=up_model or DEFAULT_MODEL,
                        agent=int(agent_mode), stream=0, auto=auto_flag,
                        ct=int(bool(clean_time)),
                        ms=int((time.time() - _t0) * 1000), status=200, ok=1,
                        prompt_chars=len(question), answer_chars=len(_comp),
                        reasoning_chars=len(reasoning or ""),
                        tokens_in=_usage["prompt_tokens"],
                        tokens_out=_usage["completion_tokens"],
                        finish=finish,
                        # ⭐ 压缩轻量路径记 kind=summary（复用既有字段）
                        kind=("summary" if compact_lite else None),
                        tool_calls=len(msg.get("tool_calls") or []),
                        # ⭐⭐ 协议故障可观测（2026-12-03）：
                        #   proto_broken = 上游给了 JSON 但解析失败
                        #   truncated    = JSON 被上游截断
                        #   stripped     = 回吐正文时剥掉了裸 JSON
                        proto_broken=int(bool(_diag.get("proto_broken"))),
                        truncated=int(bool(_diag.get("truncated"))),
                        stripped=int(bool(_diag.get("stripped"))),
                        # ⭐⭐ **2026-12-04 新增：故障的「形状」**
                        #   （原来只有 3 个布尔 ⇒ 日志分不清是「JSON 坏了」
                        #     「工具名不认识」还是「上游被截断了」⇒ 排查只能翻数据库）
                        proto_shape=_diag.get("proto_shape"),
                        tool_names=_diag.get("tool_names"),
                        json_keys=_diag.get("json_keys"),
                        # ⭐ 宽松兜底救回来的（2026-12-04）⇒ 只有宽松才解出 ⇒ 记一笔
                        loose_json=int(bool(_diag.get("loose_json"))))
            self._json(200, {
                "id": "chatcmpl-polymas", "object": "chat.completion",
                "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": msg,
                             "finish_reason": finish}],
                "usage": _usage,
            })
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        # ⚠️ 必须 close：HTTP/1.1 keep-alive 下不关，客户端会一直等连接结束
        self.send_header("Connection", "close")
        self.end_headers()
        # ⭐ 记录**真正发给客户端**的正文 ⇒ 收尾时报准确的 completion token
        #   （声明放在 try 外面 ⇒ 上游一炸也不会 NameError）
        emitted: list[str] = []
        # ⭐ 流式路径的统计（给按请求日志用）
        raw_reasoning: list[str] = []
        s_kind = ""
        # ⭐ 压缩轻量路径：记 kind=summary（**复用既有字段** ⇒ 契约字段集不动）
        if compact_lite:
            s_kind = "summary"
        s_ans_chars = 0
        s_tool_calls = 0
        # ⭐⭐ 协议故障诊断（2026-12-03）⇒ 写进日志，供事后查
        s_diag: dict = {}
        t_s = time.time()
        # ⭐ **阶段计时**（给「时间到底花在哪」用）
        t_first_r = None      # 第一块思考到达
        t_last_r = None       # 最后块思考到达
        t_ans = None          # 答复收齐
        # ⭐⭐⭐ **上游异常要记进日志**（2026-12-02 夜补）
        #   旧行为：流式路径的 LOG.request 无条件写 status=200/ok=1
        #   ⇒ **读超时在日志里完全隐形**（实测那次 120.3 秒被掐的请求，
        #     日志里仍是 200/ok=1 ⇒ 没法统计超时率，也查不到「等好久」的元凶）。
        up_err = ""
        # ⭐⭐⭐ **客户端中途断开**（2026-12-04）：单独记，别混进 up_err
        #   （上游确实答了，但**客户端已经不等了** ⇒ 这轮等于白跑）
        client_gone = ""
        try:
            # ⚠️ 收尾的 `finish_reason` 由**这一轮的性质**决定：
            #   agent 路径可能是 `tool_calls`，不能一律写 `stop`
            #   （踩过：先前 agent 分支自己写了 `tool_calls`、收尾又写一个 `stop`
            #    ⇒ 客户端收到**两个** finish_reason。）
            finish_reason = "stop"
            if proto_mode:
                # ⭐⭐ **agent 流式**：上游内容**必须缓冲**——
                #   JSON 只有在末尾才完整 ⇒ 没法边收边发。
                #   （aixueban 的 agent_stream 也是缓冲整个上游答复再发帧。）
                #   ⇒ 但**思考过程照样实时推**（对客户端有用）。
                buf: list[str] = []
                # ⭐⭐ **思考链闸门**：边收边放行「意图分析」，
                #   一看到上游开始复述它要输出的 JSON ⇒ **当场切断**
                #   （实测那段草稿占了思考的 36%，是「噪音/钻牛角尖/像有自主意识」
                #     的主要来源；截断只影响展示，不影响工具调用）
                gate = AGENT.ReasoningGate()
                _t0s = time.time()
                _gen = self.gw.ask_stream(course or "", question,
                                            up_model or DEFAULT_MODEL)
                _hb = _env_int("POLYMAS_HEARTBEAT", 0)
                if _hb > 0:
                    _gen = _with_heartbeat(_gen, self._send_keepalive, _hb)
                up_events = None
                for kind_, text in _gen:
                    if kind_ == "__events__":
                        up_events = text
                        continue
                    if not text:
                        continue
                    if kind_ == "reasoning":
                        raw_reasoning.append(text)
                        # ⚠️ 平台装饰（思考开头就挂着「（AI生成）」）先去掉
                        keep = gate.feed(AGENT.strip_provider_decoration(text))
                        if keep:
                            self.wfile.write(_openai_chunk(keep, reasoning=True))
                            self.wfile.flush()
                            _now = time.time()
                            t_first_r = t_first_r if t_first_r is not None else _now
                            t_last_r = _now
                    else:
                        buf.append(text)
                tail = gate.flush()
                if tail:
                    self.wfile.write(_openai_chunk(tail, reasoning=True))
                    self.wfile.flush()
                # ⭐⭐ **2026-12-04 用户判定**：封顶**不往客户端加任何说明文本**
                #   （原来会写一句「…（思考已截断：…）」⇒ 用户说「没有意义」）
                #   ⇒ 事实只留给日志侧（客户端的思考流一个字都不多）。
                full = "".join(buf)
                akind, aval = AGENT.parse_agent_reply_safe(full, allowed, s_diag)
                t_ans = time.time()
                s_kind = akind
                s_ans_chars = len(aval or "")
                s_tool_calls = len(aval) if akind == "calls" else 0
                # ⭐⭐ 流式路径也要喂观测（不然只有非流式的样本 ⇒ 排序偏科）
                #  ⭐⭐⭐ **ok = 上游成功返回了内容**；tool_ok 另记
                SPEED.REGISTRY.record(up_model or DEFAULT_MODEL,
                                       time.time() - _t0s,
                                       ok=bool(akind == "calls"
                                               or str(aval or "").strip()),
                                       tool_ok=(akind == "calls"),
                                       prompt_chars=len(question))
                if akind == "calls":
                    stamp = str(time.time_ns())
                    emitted.append(json.dumps(aval, ensure_ascii=False))
                    for i, (name, args) in enumerate(aval):
                        self.wfile.write(_openai_tool_call_chunk(
                            i, f"call_{i}_{stamp}", name=name))
                        self.wfile.write(_openai_tool_call_chunk(
                            i, "", arguments=args))
                    finish_reason = "tool_calls"
                else:
                    # ⚠️⚠️ **必须写解析后的文本**（aval），**不能**写原始 full！
                    #   （2026-12-01 实测踩到：流式路径写的是原始上游答复
                    #    ⇒ 上游吐的 `{"action":"final","content":"…"}` **外壳泄给客户端**
                    #    ⇒ 而非流式路径写的是解析后的 `aval` ⇒ 两边行为不一致，
                    #    opencode 用流式 ⇒ 客户端看到的是一坨 JSON 外壳。）
                    if aval:
                        # ⚠️ 平台装饰（末尾的「（AI生成）」）也要去掉
                        _txt = AGENT.strip_provider_decoration(aval)
                        emitted.append(_txt)
                        self.wfile.write(_openai_chunk(_txt))
                # ⭐⭐⭐ 流式空答复保护（2026-12-04）：上游一个字节都没给
                #   ⇒ 明说失败 + 日志记 502/ok=0（不改 HTTP 状态码：头已发出）
                _empty_err = _guard_empty_stream(self, emitted,
                                           up_events)
                if _empty_err:
                    up_err = _empty_err
            else:
                # ★ 真流式：上游吐一段（思考过程 / 答案）就转一段
                # ⚠️⭐ **尾巴留 64 字节再发**：平台装饰
                #    （`<br/><span style="color: #C9CDD4;">（AI生成）</span>`，约 50 字）
                #    **可能被切成两块** ⇒ 留住尾巴，流结束时统一去装饰再发
                #    ⇒ 只影响末尾几十字节的到达时间，流式体感不变。
                HOLD = 64
                pending = ""
                _gen2 = self.gw.ask_stream(course or "", question,
                                             up_model or DEFAULT_MODEL)
                _hb2 = _env_int("POLYMAS_HEARTBEAT", 0)
                if _hb2 > 0:
                    _gen2 = _with_heartbeat(_gen2, self._send_keepalive, _hb2)
                up_events = None
                for kind_, text in _gen2:
                    if kind_ == "__events__":
                        up_events = text
                        continue
                    if not text:
                        continue
                    if kind_ == "reasoning":
                        raw_reasoning.append(text)
                        out = AGENT.strip_provider_decoration(text)
                        if out:
                            self.wfile.write(_openai_chunk(out, reasoning=True))
                            self.wfile.flush()
                            _now = time.time()
                            t_first_r = t_first_r if t_first_r is not None else _now
                            t_last_r = _now
                        continue
                    pending += text
                    if len(pending) > HOLD:
                        head, pending = pending[:-HOLD], pending[-HOLD:]
                        head = AGENT.strip_provider_decoration(head)
                        if head:
                            emitted.append(head)
                            self.wfile.write(_openai_chunk(head))
                            self.wfile.flush()
                tail = AGENT.strip_provider_decoration(pending)
                if tail:
                    emitted.append(tail)
                    self.wfile.write(_openai_chunk(tail))
                    self.wfile.flush()
                t_ans = time.time()
                # ⭐⭐ **非协议路径（含压缩轻量路径）也要记 answer_chars**
                #   ⇒ 否则日志写 answer_chars=0，看着像「上游一个字节都没给」
                #   （实测 2026-12-05 08:30:28 那轮真给了 4,614 字 / 1,082 token）
                s_ans_chars = len("".join(emitted))
                # ⭐⭐⭐ **非 agent 的流式路径也要喂观测**（2026-12-02 夜补）
                #   旧行为：只有 agent 路径记录 ⇒ 真实用户最常见的「普通问答+流式」
                #   **完全不进 registry** ⇒ 路由器只学 agent 样本（偏科）。
                SPEED.REGISTRY.record(up_model or DEFAULT_MODEL,
                                       t_ans - t_s,
                                       ok=bool("".join(emitted).strip()),
                                       tool_ok=False, prompt_chars=len(question))
                # ⭐⭐⭐ 流式空答复保护（2026-12-04）：同上
                #   ⚠️ 必须放在 SPEED 记录**之后** ⇒ 否则说明串会让 ok 变成 True
                _empty_err = _guard_empty_stream(self, emitted,
                                           up_events)
                if _empty_err:
                    up_err = _empty_err
        except (BrokenPipeError, ConnectionResetError) as e:
            # ⭐⭐⭐ **2026-12-04：客户端提前断开 ⇒ 不许再记成 200/ok=1**
            #   实测：思考流停摆后用户发了新消息 ⇒ opencode 取消了这轮 ⇒
            #   网关写回时 BrokenPipeError ⇒ 旧代码 `pass` 吞掉 ⇒
            #   日志写着「成功」而这轮的工具调用**根本没派发**（650 秒白跑）。
            #   ⇒ 记 499（客户端主动断开）+ ok=0 + error 说明。
            #   ⚠️ 用**现有** error 字段 ⇒ 机读契约的字段集一个不动。
            client_gone = ("client_gone: %s: %s"
                        % (type(e).__name__, str(e)[:80]))
        except Exception as e:
            # 上游挂了：把错误也用 SSE 的形式告诉客户端（别让客户端干等）
            up_err = f"{type(e).__name__}: {e}"[:200]
            try:
                self.wfile.write(_openai_chunk(f"[上游错误] {e}"))
                self.wfile.flush()
            except Exception:
                pass
        try:
            # ⭐ **上游原始 thinking 落 trace**（默认关 ⇒ 无副作用）
            #   ⇒ 「网关把思考吞了多少」可以**逐字对账**，不用猜。
            if raw_reasoning:
                self.gw._trace("reasoning", "".join(raw_reasoning),
                               {"agent": bool(agent_mode),
                                "model": up_model or DEFAULT_MODEL})
            self.wfile.write(_openai_finish(finish_reason))
            # ⭐⭐ **usage 帧**（放在 finish 之后、[DONE] 之前 ⇒ 照 OpenAI 规范）
            #   ⇒ 客户端（opencode）据此算上下文占用 ⇒ auto-compact 才有依据
            try:
                self.wfile.write(_openai_usage_chunk(
                    TOKENS.usage_for(question, "".join(emitted))))
                self.wfile.flush()
            except Exception:
                pass
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass
        # ⭐⭐ **按请求日志**（流式：一条请求一行 ⇒ 实时日志里看得到）
        try:
            _vis = "".join(emitted)
            LOG.request(model=model, course=course,
                        upstream=up_model or DEFAULT_MODEL,
                        agent=int(agent_mode), stream=1, auto=auto_flag,
                        ct=int(bool(clean_time)),
                        ms=int((time.time() - t_s) * 1000),
                        # ⭐⭐⭐ 上游异常 ⇒ **记成 502/失败**（别再记成 200）
                        # ⭐⭐⭐ 客户端断开 ⇒ **记成 499/失败**（2026-12-04）
                        #   （别再记成成功：这轮其实什么都没交付）
                        status=(502 if up_err else (499 if client_gone else 200)),
                        ok=(0 if (up_err or client_gone) else 1),
                        error=(up_err or client_gone or None),
                        prompt_chars=len(question), answer_chars=s_ans_chars,
                        reasoning_chars=len("".join(raw_reasoning)),
                        tokens_in=TOKENS.estimate_tokens(question),
                        tokens_out=TOKENS.estimate_tokens(_vis),
                        finish=finish_reason, kind=s_kind,
                        tool_calls=s_tool_calls,
                        proto_broken=int(bool(s_diag.get("proto_broken"))),
                        truncated=int(bool(s_diag.get("truncated"))),
                        stripped=int(bool(s_diag.get("stripped"))),
                        # ⭐⭐ **2026-12-04 新增：故障的「形状」**（同上，非流式路径）
                        proto_shape=s_diag.get("proto_shape"),
                        tool_names=s_diag.get("tool_names"),
                        json_keys=s_diag.get("json_keys"),
                        # ⭐ 宽松兜底救回来的（2026-12-04）
                        loose_json=int(bool(s_diag.get("loose_json"))),
                        # ⭐ **阶段计时**：思考多久 / 静默多久
                        think_ms=(int((t_last_r - t_first_r) * 1000)
                                  if (t_first_r and t_last_r) else None),
                        gap_ms=(int((t_ans - t_last_r) * 1000)
                                if (t_ans and t_last_r) else None),
                        first_r_ms=(int((t_first_r - t_s) * 1000)
                                    if t_first_r else None))
        except Exception:
            pass
        self.close_connection = True


def main() -> None:
    ap = argparse.ArgumentParser(description="polymas AI 课程中心 → OpenAI 兼容网关")
    ap.add_argument("--course", help="要绑定的课程名 / courseId（也可用 POLYMAS_COURSE）")
    ap.add_argument("--addr", help="监听地址，默认 127.0.0.1:8080")
    ap.add_argument("--list", action="store_true", help="只列出课程和各自的 AI 学伴")
    ap.add_argument("--refresh-cred", action="store_true",
                    help="只从 sidecar 拉一次 cookie 就退出")
    args = ap.parse_args()

    cfg = Config()
    src = cfg.load_credentials()
    cfg.validate()
    if args.refresh_cred:
        print(f"✓ 凭证已刷新（来源：{src}）→ {cfg.cookie_file}")
        return
    if args.addr:
        cfg.addr = args.addr
    if args.course:
        os.environ["POLYMAS_COURSE"] = args.course

    gw = Gateway(cfg)
    Handler.gw = gw

    if args.list:
        for c in gw.courses():
            name = str(c.get("courseName"))
            ctype = c.get("courseType")
            if ctype == "mapCourse":
                try:
                    m = gw.mapc.map_info(str(c.get("courseId")))
                    print(f"{name:<32} {'mapCourse':<14} {c.get('termName')}  "
                          f"mapUid={m.get('mapUid')} scMapUid={m.get('scMapUid')} "
                          f"{m.get('mapCredit')}学分/{m.get('mapClassHour')}学时")
                except Exception as e:
                    print(f"{name:<32} {'mapCourse':<14}  ERROR {e}")
                continue
            if ctype == "spocCourse":
                # 翻转课：polymas 云端没有它的 AI 学伴（实测）
                print(f"{name:<32} {'spocCourse':<14} {c.get('termName')}  "
                      f"（翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用）")
                continue
            agent = gw.up.agent_of_course(str(c["courseId"]))
            print(f"{name:<32} {ctype:<14} "
                  f"{c.get('termName')}  学伴={agent and agent.get('appName')} "
                  f"appCode={agent and agent.get('appCode')} isV5={agent and agent.get('isV5')}")
        return

    host, _, port = cfg.addr.rpartition(":")
    # ⭐⭐ **listen backlog 必须调大**（2026-11-30 单课并发实测发现的）：
    #    `http.server.HTTPServer.request_queue_size` 默认只有 **5** ⇒
    #    并发 32 时有 2 条被**连接层直接拒**（ConnectionResetError，1 秒就挂，
    #    不是超时）⇒ 误判成「上游限流」，其实是自己把连接挡在门外。
    #    ⇒ 调到 128（远大于实测能扛的并发）。
    class _Server(ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = True
        allow_reuse_address = True

    srv = _Server((host or "127.0.0.1", int(port)), Handler)
    print(f"[polymas-openai] 监听 http://{cfg.addr}  课程={os.environ.get('POLYMAS_COURSE', '(首个可用)')}")
    # ⭐⭐ **启动即自动探测**（用户需求：「都是启动的时候自动探测出来的」）
    #   后台线程 ⇒ 不拖慢启动；探测完别名表就绪 ⇒ 首个请求不用等。
    gw.start_refresher()
    print("[polymas-openai] 已在后台探测课程/模型（别名表会自动更新）")
    srv.serve_forever()


if __name__ == "__main__":
    main()
