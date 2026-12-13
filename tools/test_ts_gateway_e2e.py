#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/test_ts_gateway_e2e.py —— **TS 最小可起网关**的端到端判据。

⭐ 验的是完整链路：真 HTTP 入口 + 路由 + 鉴权 + handler + Gateway 装配 + SSE 写出。
   上游传输层用**注入的内存桩**（不打真上游、不碰 8402、不读凭证），
   端口用 0（OS 分配）⇒ 不可能撞上生产 8402。

⭐ 判据纪律①：期望值**全部硬编码在本文件**，不引用被测模块的任何常量。
⭐ 判据打在**用户可见结果**上：HTTP 状态码 / 答复正文 / 工具调用 / 熔断文案。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
E2E = os.path.join(REPO, "tools", "ts_gateway_e2e.mjs")

# ── ⭐ 硬编码期望（纪律①）──
WANT_HEALTH_STATUS = 200
WANT_HEALTH_FIELD = "ok"
WANT_ENV_STATUS = 200
WANT_ENV_RUNTIME = "node-ts"
WANT_MODELS_STATUS = 200
WANT_MODELS_CODES = ["glm-5.3"]
# 模型能力（网关侧补的，上游 /polymas/models 一个上下文字段都没有）
# ⚠️ 期望值**硬编码**在此，不从 src/gateway/presets.ts 的 STD 取（纪律①：判据不与被测对象共表）
WANT_LIMIT_CONTEXT = 64000
WANT_LIMIT_INPUT = 56000
WANT_LIMIT_OUTPUT = 8192
WANT_CAP_TOOLS = True
WANT_CAP_MULTIMODAL = False
# 桩上游 glm-5.3 上报的 reasoningEffort（网关须原样拆开，不自己编档位）
WANT_REASONING_EFFORT = ["low", "medium", "high"]
WANT_NOTFOUND = 404
WANT_NOAUTH = 401
# /v1/models（opencode 选模型靠它）
WANT_V1MODELS_STATUS = 200
WANT_V1MODELS_OBJECT = "list"
WANT_V1_FIRST_ID = "polymas"
WANT_V1_FIRST_KIND = "default"
WANT_V1_MODEL_ID = "glm-5.3"
WANT_V1_SYNTAX = "polymas/测试课"
WANT_V1_CAN_SWITCH = True
# 凭证续期链路（401 → refresh → 重试）
WANT_REFRESH_CALLS = 1
WANT_REFRESH_PATH = "/student-course/student/index/queryStudentCourse"
WANT_REFRESH_RETRY_SAME = True
WANT_REFRESH_WARM_ERR = ""
WANT_NO_REFRESH_CALLS = 0
WANT_NO_REFRESH_POSTS = 1
WANT_NO_REFRESH_ERR_MARK = "拒绝访问"
# 请求摘要行（journal 可见性；切流后曾因没接 log 层而完全看不到请求）
WANT_REQ_MARK = "[polymas-req]"
WANT_REQ_OK = "OK "
WANT_REQ_MODEL = "glm-5.3"
WANT_NONSTREAM_STATUS = 200
WANT_CONTENT = "测试答复"
WANT_REASONING = "想一想"
WANT_FINISH = "stop"
WANT_STREAM_STATUS = 200
# ⭐⭐ 流式请求**必须留痕**（2026-12-07 真事故：stream.ts 里 tailErr 从没声明
#    ⇒ 记日志那行抛 ReferenceError ⇒ 被 `catch { /* pass */ }` 吞掉
#    ⇒ 流式请求「答复照给、日志全丢」；当时的 e2e 只验帧内容 ⇒ 全绿，判据是假绿）
WANT_STREAM_LOG_RECORDS = 1
WANT_STREAM_LOG_STATUS = 200
WANT_STREAM_LOG_OK = 1
# ⚠️ 整个进程里 stream=1 的摘要行 = 6 条流式请求各一行（加场景必须同步改这里）：
#    基础流式 [4] / 流式重试 [11] / 空流流式 [11e] / 坏消息不下发 [11f] / 长思考 [12] / 正文保留 [13]
# 7 → 11：2026-12-13 新增「思考退化」「思考超阈值熔断」「标签汤」「合法三层嵌套」四条流式请求
WANT_STREAM_HUMAN_LINES = 12
# ⭐⭐ 上游退化输出：成片的无名闭合标签 `</｜DSML｜>`（2026-12-13 生产事故）
#   修前实测（2000 个连写）：解析层判 text 且**整坨当正文**下发（18000 字）⇒ 客户端存历史
#   ⇒ 下一轮再喂回上游 ⇒ 自我强化。修后：塌陷成 0 字 + 熔断 + 日志留痕。
WANT_LOOP_CONTENT = "结论：文件读完了。"
WANT_LOOP_N = 2000
WANT_LOOP_CLOSER = "</" + chr(0xFF5C) + "DSML" + chr(0xFF5C) + ">"
WANT_LOOP_STATUS = 200
# 非流式/流式/思考流式/思考非流式/思考超阈值/标签汤/合法三层嵌套 = 7 条
WANT_LOOP_LOGS = 8
# 思考通道：100 个（< 熔断阈值 512 ⇒ 只塌陷不熔断）；600 个（≥512 ⇒ 必须熔断）
WANT_LOOP_REASON_TEXT = "思考开头。"
WANT_LOOP_REASON_N = 100
WANT_LOOP_REASON_BIG = 600
# 标签汤：50 组 × 4 个退化记号（2 闭合 + 1 空开标签 + 1 残片）= 200
WANT_SOUP_TOKENS = 200
# 空开标签汤：50 组 × 3 个开标签 = 150
WANT_OPEN_SOUP_TOKENS = 150
WANT_AGENT_STATUS = 200
WANT_AGENT_FINISH = "tool_calls"
WANT_AGENT_TOOL = "read"
WANT_AGENT_ARGS = '{"filePath": "a.txt"}'
WANT_BADTOOLS = 400
WANT_BADJSON = 400
WANT_WRONGPATH = 404
WANT_BREAKER_CODES = [502, 502, 502, 502]
WANT_BREAKER_MARK = "上游暂时不可用"
# 日志隔离（纪律②：离线自检不许写设备会写的文件，也不许往仓库里写）
WANT_LOG_IN_TMP = True
WANT_LOG_REQ_WRITTEN = True
WANT_LOG_IN_WRITTEN = True
WANT_LITERAL_TILDE_DIR = False
# /health 新鲜度（2026-12-06 补：之前 code_fresh 恒 null = 「看起来有、实际没有」）
WANT_CODE_FRESH = True
WANT_STALE_FILES = []
# /polymas/courses（2026-12-06 补的端点；之前 TS 侧 404）
WANT_COURSES_STATUS = 200
WANT_COURSES_LEN = 1
WANT_COURSE_ID = "C1"
WANT_COURSE_NAME = "测试课"
WANT_COURSE_KIND = "hikeAiCourse"
WANT_COURSE_AGENT_APP = "APP1"
WANT_COURSE_TERM = None
# speed.json（2026-12-06 接上真 SpeedRegistry；之前 speedRecord 是 no-op）
WANT_SPEED_IN_TMP = True
WANT_SPEED_WRITTEN = True
WANT_SPEED_MODEL = "glm-5.3"
WANT_SPEED_MIN_N = 1
# ⭐ Kimi 原生历史开关（纪律⑤：端到端验一次，不只测函数）
WANT_KIMI_HEALTH_MODE = "on"
WANT_KIMI_DEFAULT_MODE = "off"
WANT_KIMI_STATUS = 200
WANT_KIMI_ARM = "on"
WANT_KIMI_Q_BLOCKS = (
    '<|open|>message role="user"<|sep|>第一句<|close|>message<|sep|><|end_of_msg|>'
    '<|open|>message role="assistant"<|sep|>'
    '<|open|>think<|sep|><|close|>think<|sep|>'
    '<|open|>response<|sep|><|close|>response<|sep|>'
    '<|open|>tools<|sep|>'
    '<|open|>call tool="read" index="1"<|sep|>'
    '<|open|>argument key="filePath" type="string"<|sep|>a.txt<|close|>argument<|sep|>'
    '<|close|>call<|sep|><|close|>tools<|sep|>'
    '<|close|>message<|sep|><|end_of_msg|>'
    '<|open|>message role="tool" tool="read" index="1"<|sep|>文件内容'
    '<|close|>message<|sep|><|end_of_msg|>'
)

# ⭐ 重试（2026-12-07 用户拍板；纪律⑤：设备级开关必须端到端验一次）
WANT_RETRY_HEALTH = "on"
WANT_RETRY_OFF_HEALTH = "off"
WANT_RETRY_STATUS = 200
WANT_RETRY_STREAMS = 2
WANT_RETRY_FINISH = "tool_calls"
WANT_RETRY_TOOL = "read"
WANT_RETRY_ARGS = '{"filePath": "a.txt"}'
WANT_RETRY_LOG_RETRY = 1
WANT_RETRY_ARM = "on"
WANT_RETRY_REASON = "refused:truncated_tag"
WANT_RETRY_OK = 1
WANT_RETRY_TRACE_N = 3
WANT_RETRY_QUESTIONS = 6
WANT_RETRY_MARK = "[上一次答复不能执行]"
#: 原样重发 ⇒ 三次请求各打上游 2 次，6 条 question 应两两逐字相同
WANT_RETRY_PAIRS = [True, True, True]
WANT_RETRY_MISS_REASON = "missing_required:write"
WANT_RETRY_MISS_TOOL = "write"
WANT_RETRY_MISS_ARGS = '{"path": "a.txt", "content": "hi"}'

# ⭐ 2026-12-07 生产实证：上游偶发「静默关流」——零事件、零首字节、proto_broken=0，
#    网关当正常 EOF 记成 empty_answer 且不重发（那 14 条精确 180.1~180.5s）。
#    ⇒ 这类必须进重发；期望值在此独立硬编码，不取自被测代码。
WANT_EMPTY_STREAMS = 2  # 流式（askStream 无内部重打）：空一轮 + 重发一轮
WANT_EMPTY_STREAMS_NS = 3  # 非流式：ask 内部两轮空 + broken_retry 一轮
WANT_EMPTY_LOGS = 2
WANT_EMPTY_RETRY = 1
WANT_EMPTY_ARM = "on"
WANT_EMPTY_REASON = "upstream_empty"
WANT_EMPTY_OK = 1
WANT_EMPTY_FINISH = "tool_calls"
WANT_EMPTY_TOOL = "read"
WANT_EMPTY_ARGS = '{"filePath": "a.txt"}'
WANT_EMPTY_QUESTIONS = 5
# ⭐⭐ 2026-12-07 用户要求：解析失败 + 重发也没救回 ⇒ 这条消息**不许往下游发**（先修 → 修不好才重发）
WANT_REFUSE_STATUS = 502
WANT_REFUSE_STREAMS = 2
WANT_REFUSE_LOGS = 2
WANT_REFUSE_RETRY = 1
WANT_REFUSE_RETRY_OK = 0
WANT_REFUSE_REASON_PREFIX = "refused:"
WANT_REFUSE_ERR_MARK = "truncated_tool_call"
WANT_REFUSE_TEXT_MARK = "我先看看文件"  # 残片正文**不许**出现在客户端拿到的内容里
WANT_REFUSE_QUESTIONS = 4
WANT_OFF_STATUS = 502
WANT_OFF_STREAMS = 1
WANT_OFF_LOG_RETRY = 0
WANT_OFF_MARK = "上游工具调用不完整，已拒绝执行"
# ⭐ 上游思考缺省不截断（2026-12-07 用户要求；纪律⑤：行为变更端到端验一次）
WANT_REASONING_LONG = 50000
WANT_REASONING_LONG_STATUS = 200
# ⭐ 有工具调用时块外正文不许丢（2026-12-07「出了结论却还在跑」的根因）
#    期望值 = 桩上游**注入的那句正文**与**注入的那个调用**（硬编码，不引用被测模块）
WANT_KEEP_STATUS = 200
WANT_KEEP_TEXT = "结论：已经搞定了。"
WANT_KEEP_FINISH = "tool_calls"
WANT_KEEP_TOOL = "read"
WANT_KEEP_ARGS = '{"filePath": "a.txt"}'
WANT_KEEP_NCALLS = 1

fails: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print("  %s %s%s" % ("✅" if ok else "❌", label,
                         ("  —— " + detail) if detail else ""), flush=True)
    if not ok:
        fails.append(label)


def main() -> int:
    proc = subprocess.run(["node", E2E], capture_output=True, cwd=REPO, timeout=180)
    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    if proc.returncode != 0:
        print("💥 e2e 没跑完（退出码 %s）：\n%s" % (proc.returncode, err[-1500:]))
        return 3
    try:
        r = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        print("💥 e2e 输出不是 JSON：\n%s" % out[-1500:])
        return 3

    print("[0] 端口安全", flush=True)
    check(r.get("port_is_not_prod") is True, "端口不是生产 8402",
          "实际 %r" % (r.get("port_is_not_prod"),))

    print("[1] GET 路由", flush=True)
    h = r.get("health") or {}
    check(h.get("status") == WANT_HEALTH_STATUS, "/health → %d" % WANT_HEALTH_STATUS,
          "实际 %r" % (h.get("status"),))
    check((h.get("json") or {}).get("status") == WANT_HEALTH_FIELD,
          "/health 的 status 字段 == %r" % WANT_HEALTH_FIELD,
          "实际 %r" % ((h.get("json") or {}).get("status"),))
    hj = h.get("json") or {}
    check(hj.get("code_fresh") is WANT_CODE_FRESH,
          "/health 的 code_fresh == %r（不许是 null）" % WANT_CODE_FRESH,
          "实际 %r" % (hj.get("code_fresh"),))
    check(hj.get("stale_files") == WANT_STALE_FILES,
          "/health 的 stale_files == %r" % (WANT_STALE_FILES,),
          "实际 %r" % (hj.get("stale_files"),))
    check(bool(hj.get("source_newest")),
          "/health 的 source_newest 非空（真比过源码 mtime）",
          "实际 %r" % (hj.get("source_newest"),))
    check(bool(hj.get("started_at")),
          "/health 的 started_at 非空",
          "实际 %r" % (hj.get("started_at"),))
    check(hj.get("kimi_native_history") == WANT_KIMI_DEFAULT_MODE,
          "/health 的 kimi_native_history 缺省 == %r（生产行为不变）" % WANT_KIMI_DEFAULT_MODE,
          "实际 %r" % (hj.get("kimi_native_history"),))
    e = r.get("env") or {}
    check(e.get("status") == WANT_ENV_STATUS, "/polymas/env → %d" % WANT_ENV_STATUS,
          "实际 %r" % (e.get("status"),))
    check((e.get("json") or {}).get("runtime") == WANT_ENV_RUNTIME,
          "/polymas/env 的 runtime == %r" % WANT_ENV_RUNTIME,
          "实际 %r" % ((e.get("json") or {}).get("runtime"),))
    m = r.get("models") or {}
    check(m.get("status") == WANT_MODELS_STATUS, "/polymas/models → %d" % WANT_MODELS_STATUS,
          "实际 %r" % (m.get("status"),))
    codes = [(x or {}).get("modelCode") for x in ((m.get("json") or {}).get("models") or [])]
    check(codes == WANT_MODELS_CODES, "模型清单 == %r" % (WANT_MODELS_CODES,),
          "实际 %r" % (codes,))
    # ⭐ 窗口/能力：上游不给 ⇒ 网关必须补上（否则客户端只能套兜底值，实测配 80000 实发 129363）
    mrows = (m.get("json") or {}).get("models") or []
    m0 = mrows[0] if isinstance(mrows, list) and mrows else {}
    lim0 = (m0 or {}).get("limit") or {}
    check(lim0.get("context") == WANT_LIMIT_CONTEXT,
          "/polymas/models 的 limit.context == %r" % WANT_LIMIT_CONTEXT,
          "实际 %r（整条 limit=%r）" % (lim0.get("context"), lim0))
    check(lim0.get("input") == WANT_LIMIT_INPUT,
          "/polymas/models 的 limit.input == %r" % WANT_LIMIT_INPUT,
          "实际 %r" % (lim0.get("input"),))
    check(lim0.get("output") == WANT_LIMIT_OUTPUT,
          "/polymas/models 的 limit.output == %r" % WANT_LIMIT_OUTPUT,
          "实际 %r" % (lim0.get("output"),))
    cap0 = (m0 or {}).get("capabilities") or {}
    check(cap0.get("tools") is WANT_CAP_TOOLS,
          "/polymas/models 的 capabilities.tools == %r" % WANT_CAP_TOOLS,
          "实际 %r（整条 capabilities=%r）" % (cap0.get("tools"), cap0))
    check(cap0.get("multimodal") is WANT_CAP_MULTIMODAL,
          "/polymas/models 的 capabilities.multimodal == %r" % WANT_CAP_MULTIMODAL,
          "实际 %r" % (cap0.get("multimodal"),))
    rs0 = cap0.get("reasoning") or {}
    check(rs0.get("supported") is True,
          "/polymas/models 的 capabilities.reasoning.supported 为真（上游给了 reasoningEffort）",
          "实际 %r" % (rs0,))
    check(rs0.get("effort") == WANT_REASONING_EFFORT,
          "/polymas/models 的 reasoning.effort == %r（原样取该模型自己的档位）" % (WANT_REASONING_EFFORT,),
          "实际 %r" % (rs0.get("effort"),))
    check((r.get("notfound") or {}).get("status") == WANT_NOTFOUND,
          "未知路径 → %d" % WANT_NOTFOUND,
          "实际 %r" % ((r.get("notfound") or {}).get("status"),))

    print("[1b] /v1/models（opencode 靠它选模型）", flush=True)
    vm = r.get("v1models") or {}
    check(vm.get("status") == WANT_V1MODELS_STATUS,
          "/v1/models → %d" % WANT_V1MODELS_STATUS,
          "实际 %r" % (vm.get("status"),))
    vj = vm.get("json") or {}
    check(vj.get("object") == WANT_V1MODELS_OBJECT,
          "object == %r" % WANT_V1MODELS_OBJECT,
          "实际 %r" % (vj.get("object"),))
    vdata = vj.get("data") or []
    check(isinstance(vdata, list) and len(vdata) >= 2,
          "data 至少 2 条（默认 + 上游模型）",
          "实际 %r 条" % (len(vdata) if isinstance(vdata, list) else vdata,))
    first = vdata[0] if isinstance(vdata, list) and vdata else {}
    check((first or {}).get("id") == WANT_V1_FIRST_ID
          and (first or {}).get("kind") == WANT_V1_FIRST_KIND,
          "data[0] == {id:%r, kind:%r}" % (WANT_V1_FIRST_ID, WANT_V1_FIRST_KIND),
          "实际 %r" % (first,))
    vids = [(x or {}).get("id") for x in vdata if isinstance(x, dict)]
    check(WANT_V1_MODEL_ID in vids,
          "data 含上游模型 %r" % WANT_V1_MODEL_ID,
          "实际 %r" % (vids[:12],))
    # ⭐ 同一条能力记录也必须出现在 /v1/models（opencode 自动发现靠它；默认项 polymas 不补窗口）
    vrow = next((x for x in vdata if isinstance(x, dict)
                 and x.get("id") == WANT_V1_MODEL_ID), {})
    vlim = (vrow or {}).get("limit") or {}
    check(vlim.get("context") == WANT_LIMIT_CONTEXT,
          "/v1/models 的 %r 带 limit.context == %r" % (WANT_V1_MODEL_ID, WANT_LIMIT_CONTEXT),
          "实际 %r（整条 limit=%r）" % (vlim.get("context"), vlim))
    check(vlim.get("input") == WANT_LIMIT_INPUT and vlim.get("output") == WANT_LIMIT_OUTPUT,
          "/v1/models 的 limit.input/output == %r/%r" % (WANT_LIMIT_INPUT, WANT_LIMIT_OUTPUT),
          "实际 %r" % (vlim,))
    vcap = (vrow or {}).get("capabilities") or {}
    check(vcap.get("tools") is WANT_CAP_TOOLS,
          "/v1/models 的 %r 带 capabilities.tools == %r" % (WANT_V1_MODEL_ID, WANT_CAP_TOOLS),
          "实际 %r（整条 capabilities=%r）" % (vcap.get("tools"), vcap))
    dfirst = vdata[0] if isinstance(vdata, list) and vdata else {}
    check("limit" not in (dfirst or {}),
          "data[0]（默认项 polymas）不带 limit（它不是真模型，不许编窗口）",
          "实际 %r" % (dfirst,))
    vcs = vj.get("polymas_courses") or []
    check(isinstance(vcs, list) and len(vcs) >= 1,
          "polymas_courses 至少 1 门课",
          "实际 %r" % (vcs,))
    vc0 = vcs[0] if isinstance(vcs, list) and vcs else {}
    check((vc0 or {}).get("model_syntax") == WANT_V1_SYNTAX,
          "课程 model_syntax == %r" % WANT_V1_SYNTAX,
          "实际 %r" % ((vc0 or {}).get("model_syntax"),))
    check((vc0 or {}).get("can_switch_model") is WANT_V1_CAN_SWITCH,
          "can_switch_model == %r" % WANT_V1_CAN_SWITCH,
          "实际 %r" % ((vc0 or {}).get("can_switch_model"),))
    check((r.get("v1models_noauth") or {}).get("status") == WANT_NOAUTH,
          "/v1/models 没带 key → %d" % WANT_NOAUTH,
          "实际 %r" % ((r.get("v1models_noauth") or {}).get("status"),))

    print("[1b2] /polymas/courses（诊断端点，不校验 auth）", flush=True)
    cs = r.get("courses") or {}
    check(cs.get("status") == WANT_COURSES_STATUS,
          "/polymas/courses → %d" % WANT_COURSES_STATUS,
          "实际 %r" % (cs.get("status"),))
    crows = (cs.get("json") or {}).get("courses")
    check(isinstance(crows, list) and len(crows) == WANT_COURSES_LEN,
          "courses 恰好 %d 门" % WANT_COURSES_LEN,
          "实际 %r" % (crows,))
    c0 = crows[0] if isinstance(crows, list) and crows else {}
    check(c0.get("courseId") == WANT_COURSE_ID and c0.get("courseName") == WANT_COURSE_NAME,
          "第 1 门课 == {id:%r, name:%r}" % (WANT_COURSE_ID, WANT_COURSE_NAME),
          "实际 %r" % (c0,))
    check(c0.get("kind") == WANT_COURSE_KIND,
          "kind == %r" % WANT_COURSE_KIND,
          "实际 %r" % (c0.get("kind"),))
    check(((c0.get("agent") or {}).get("appCode")) == WANT_COURSE_AGENT_APP,
          "agent.appCode == %r（真走 TsGateway 的预热缓存）" % WANT_COURSE_AGENT_APP,
          "实际 %r" % (c0.get("agent"),))
    check(c0.get("termName") == WANT_COURSE_TERM,
          "termName == %r（上游没给 ⇒ null，不许编）" % WANT_COURSE_TERM,
          "实际 %r" % (c0.get("termName"),))

    print("[1c] 凭证续期链路（401 → refresh → 重试）", flush=True)
    rf = r.get("refresh") or {}
    check(rf.get("calls") == WANT_REFRESH_CALLS,
          "refresh 被调用恰好 %d 次" % WANT_REFRESH_CALLS,
          "实际 %r" % (rf.get("calls"),))
    rposts = rf.get("posts") or []
    check(len(rposts) >= 2 and rposts[0] == WANT_REFRESH_PATH
          and rposts[1] == WANT_REFRESH_PATH,
          "前两次 post 都打 %r（401 一次 + 续期后重试一次）" % WANT_REFRESH_PATH,
          "实际 %r" % (rposts[:4],))
    check(rf.get("warm_err") == WANT_REFRESH_WARM_ERR,
          "续期后 warmup 成功（无报错）",
          "实际 %r" % (rf.get("warm_err"),))

    print("[1d] 不开续期 ⇒ 过期必须明确失败（不许静默）", flush=True)
    nr = r.get("no_refresh") or {}
    check(nr.get("calls") == WANT_NO_REFRESH_CALLS,
          "refresh 被调用 %d 次" % WANT_NO_REFRESH_CALLS,
          "实际 %r" % (nr.get("calls"),))
    check(nr.get("posts") == WANT_NO_REFRESH_POSTS,
          "只打 %d 次上游（不重试）" % WANT_NO_REFRESH_POSTS,
          "实际 %r" % (nr.get("posts"),))
    check(WANT_NO_REFRESH_ERR_MARK in str(nr.get("warm_err") or ""),
          "warmup 报错含 %r" % WANT_NO_REFRESH_ERR_MARK,
          "实际 %r" % (nr.get("warm_err"),))

    print("[1e] 请求摘要行（journal 可见）", flush=True)
    check(WANT_REQ_MARK in err,
          "stderr 有 %r 摘要行" % WANT_REQ_MARK,
          "实际 %r" % (err[-300:],))
    check(WANT_REQ_OK in err,
          "摘要含成功标记 %r" % WANT_REQ_OK,
          "实际 %r" % (err[-300:],))
    check(WANT_REQ_MODEL in err,
          "摘要含上游模型 %r" % WANT_REQ_MODEL,
          "实际 %r" % (err[-300:],))

    print("[2] 鉴权", flush=True)
    check((r.get("noauth") or {}).get("status") == WANT_NOAUTH,
          "没带 key → %d" % WANT_NOAUTH,
          "实际 %r" % ((r.get("noauth") or {}).get("status"),))

    print("[3] 非流式", flush=True)
    ns = r.get("nonstream") or {}
    check(ns.get("status") == WANT_NONSTREAM_STATUS, "POST → %d" % WANT_NONSTREAM_STATUS,
          "实际 %r" % (ns.get("status"),))
    ch = ((ns.get("json") or {}).get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    check(msg.get("content") == WANT_CONTENT, "正文 == %r" % WANT_CONTENT,
          "实际 %r" % (msg.get("content"),))
    check(msg.get("reasoning_content") == WANT_REASONING,
          "reasoning_content == %r" % WANT_REASONING,
          "实际 %r" % (msg.get("reasoning_content"),))
    check(ch.get("finish_reason") == WANT_FINISH, "finish_reason == %r" % WANT_FINISH,
          "实际 %r" % (ch.get("finish_reason"),))

    print("[4] 流式", flush=True)
    st = r.get("stream") or {}
    check(st.get("status") == WANT_STREAM_STATUS, "stream → %d" % WANT_STREAM_STATUS,
          "实际 %r" % (st.get("status"),))
    check(st.get("hasDone") is True, "收到 data: [DONE]")
    check(st.get("hasAnswer") is True, "SSE 里有正文 %r" % WANT_CONTENT)
    check(st.get("hasReasoning") is True, "SSE 里有思考 %r" % WANT_REASONING)

    print("[4b] 流式请求留痕（答复给了，日志也必须在 —— 纪律③/⑧）", flush=True)
    logp = r.get("log_req_path") or ""
    srecs: list[dict] = []
    try:
        with open(logp, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if d.get("event") == "request" and d.get("stream") == 1:
                    srecs.append(d)
    except OSError as exc:
        check(False, "读得到机读日志 %r" % logp, "实际报错 %r" % (exc,))
    check(len(srecs) == WANT_STREAM_LOG_RECORDS,
          "requests.jsonl 里 stream=1 的记录 == %d 条" % WANT_STREAM_LOG_RECORDS,
          "实际 %d 条" % len(srecs))
    if srecs:
        check(srecs[0].get("status") == WANT_STREAM_LOG_STATUS,
              "该记录 status == %d" % WANT_STREAM_LOG_STATUS,
              "实际 %r" % (srecs[0].get("status"),))
        check(srecs[0].get("ok") == WANT_STREAM_LOG_OK,
              "该记录 ok == %d" % WANT_STREAM_LOG_OK,
              "实际 %r" % (srecs[0].get("ok"),))
    check(err.count("stream=1") == WANT_STREAM_HUMAN_LINES,
          "stderr 里 stream=1 的摘要行 == %d 行" % WANT_STREAM_HUMAN_LINES,
          "实际 %d 行" % err.count("stream=1"))

    print("[5] agent 模式（工具调用）", flush=True)
    ag = r.get("agent") or {}
    check(ag.get("status") == WANT_AGENT_STATUS, "带 tools → %d" % WANT_AGENT_STATUS,
          "实际 %r" % (ag.get("status"),))
    ach = ((ag.get("json") or {}).get("choices") or [{}])[0]
    check(ach.get("finish_reason") == WANT_AGENT_FINISH,
          "finish_reason == %r" % WANT_AGENT_FINISH,
          "实际 %r" % (ach.get("finish_reason"),))
    tcs = (ach.get("message") or {}).get("tool_calls") or []
    check(len(tcs) == 1, "恰好 1 个 tool_call", "实际 %d 个" % len(tcs))
    if tcs:
        fn = tcs[0].get("function") or {}
        check(fn.get("name") == WANT_AGENT_TOOL, "工具名 == %r" % WANT_AGENT_TOOL,
              "实际 %r" % (fn.get("name"),))
        check(fn.get("arguments") == WANT_AGENT_ARGS,
              "工具参数 == %r" % WANT_AGENT_ARGS, "实际 %r" % (fn.get("arguments"),))

    print("[6] 坏输入", flush=True)
    check((r.get("badtools") or {}).get("status") == WANT_BADTOOLS,
          "tools 非数组 → %d" % WANT_BADTOOLS,
          "实际 %r" % ((r.get("badtools") or {}).get("status"),))
    check((r.get("badjson") or {}).get("status") == WANT_BADJSON,
          "坏 JSON → %d" % WANT_BADJSON,
          "实际 %r" % ((r.get("badjson") or {}).get("status"),))
    check((r.get("wrongpath") or {}).get("status") == WANT_WRONGPATH,
          "POST 未知路径 → %d" % WANT_WRONGPATH,
          "实际 %r" % ((r.get("wrongpath") or {}).get("status"),))

    print("[7] 熔断", flush=True)
    bk = r.get("breaker") or {}
    check(bk.get("codes") == WANT_BREAKER_CODES,
          "连续失败的状态码序列 == %r" % (WANT_BREAKER_CODES,),
          "实际 %r" % (bk.get("codes"),))
    check(WANT_BREAKER_MARK in (bk.get("lastText") or ""),
          "第 4 次的报错含 %r" % WANT_BREAKER_MARK,
          "实际 %r" % ((bk.get("lastText") or "")[:120],))

    print("[8] 日志隔离（纪律②）", flush=True)
    li = r.get("log_isolation") or {}
    check(li.get("in_tmp") is WANT_LOG_IN_TMP, "日志目录在临时目录里",
          "实际 %r" % (li.get("in_tmp"),))
    check(li.get("req_written") is WANT_LOG_REQ_WRITTEN,
          "requests.jsonl 写在隔离目录", "实际 %r" % (li.get("req_written"),))
    check(li.get("in_written") is WANT_LOG_IN_WRITTEN,
          "requests_in.jsonl 写在隔离目录", "实际 %r" % (li.get("in_written"),))
    check(li.get("literal_tilde_dir") is WANT_LITERAL_TILDE_DIR,
          "仓库里没有字面 `~` 目录", "实际 %r" % (li.get("literal_tilde_dir"),))

    print("[9] speed.json（纪律②：隔离 + 真写）", flush=True)
    sp = r.get("speed") or {}
    check(sp.get("in_tmp") is WANT_SPEED_IN_TMP,
          "speed.json 路径在临时目录里（不许碰生产统计）",
          "实际 %r" % (sp.get("in_tmp"),))
    check(sp.get("written") is WANT_SPEED_WRITTEN,
          "speed.json 真被写出来了（speedRecord 不再是 no-op）",
          "实际 %r" % (sp.get("written"),))
    stats = sp.get("stats") or {}
    row = stats.get(WANT_SPEED_MODEL) or {}
    check(isinstance(row, dict) and int(row.get("n") or 0) >= WANT_SPEED_MIN_N,
          "stats[%r].n >= %d" % (WANT_SPEED_MODEL, WANT_SPEED_MIN_N),
          "实际 stats 键=%r 该行=%r" % (sorted(stats)[:6], row))

    print("[10] Kimi 原生历史开关（纪律⑤：端到端）", flush=True)
    km = r.get("kimi") or {}
    check((km.get("health") or {}).get("kimi_native_history") == WANT_KIMI_HEALTH_MODE,
          "/health 的 kimi_native_history == %r" % WANT_KIMI_HEALTH_MODE,
          "实际 %r" % ((km.get("health") or {}).get("kimi_native_history"),))
    check(km.get("status") == WANT_KIMI_STATUS,
          "带历史的 kimi agent 请求 → %d" % WANT_KIMI_STATUS,
          "实际 %r" % (km.get("status"),))
    kq = km.get("question") or ""
    check(WANT_KIMI_Q_BLOCKS in kq,
          "上游真正收到的 question 含逐字正确的原生 XTML 历史块",
          "实际 %r" % (kq[:260],))
    check("<对话记录>" not in kq,
          "上游收到的 question 里不再有 legacy <对话记录> 外壳",
          "实际 %r" % (kq[:160],))
    klog = km.get("log") or {}
    check(klog.get("kimi_hist") == WANT_KIMI_ARM and klog.get("kimi_hist_fallback") is None,
          "请求日志 kimi_hist == %r 且没有退回 legacy" % WANT_KIMI_ARM,
          "实际 kimi_hist=%r fallback=%r" % (klog.get("kimi_hist"), klog.get("kimi_hist_fallback")))

    print("[11] 答复不可用 ⇒ 上游重发一次（纪律⑤：端到端）", flush=True)
    rt = r.get("retry") or {}
    check((rt.get("health") or {}).get("broken_retry") == WANT_RETRY_HEALTH,
          "/health 的 broken_retry == %r" % WANT_RETRY_HEALTH,
          "实际 %r" % ((rt.get("health") or {}).get("broken_retry"),))

    ns = rt.get("nonstream") or {}
    check(ns.get("status") == WANT_RETRY_STATUS, "非流式：第一轮坏块 ⇒ 重发后 → %d" % WANT_RETRY_STATUS,
          "实际 %r" % (ns.get("status"),))
    check(ns.get("streams") == WANT_RETRY_STREAMS,
          "上游恰好被打 %d 次（第一轮 + 重发一轮）" % WANT_RETRY_STREAMS,
          "实际 %r" % (ns.get("streams"),))
    nch = ((ns.get("json") or {}).get("choices") or [{}])[0]
    check(nch.get("finish_reason") == WANT_RETRY_FINISH,
          "finish_reason == %r" % WANT_RETRY_FINISH, "实际 %r" % (nch.get("finish_reason"),))
    ntcs = (nch.get("message") or {}).get("tool_calls") or []
    check(len(ntcs) == 1 and (ntcs[0].get("function") or {}).get("name") == WANT_RETRY_TOOL
          and (ntcs[0].get("function") or {}).get("arguments") == WANT_RETRY_ARGS,
          "客户端拿到 %r(%r)" % (WANT_RETRY_TOOL, WANT_RETRY_ARGS),
          "实际 %r" % (ntcs,))

    sm = rt.get("stream") or {}
    stext = sm.get("text") or ""
    check(sm.get("status") == WANT_RETRY_STATUS and sm.get("streams") == WANT_RETRY_STREAMS,
          "流式：同样重发（上游 %d 次）" % WANT_RETRY_STREAMS,
          "实际 status=%r streams=%r" % (sm.get("status"), sm.get("streams")))
    check("data: [DONE]" in stext and "tool_calls" in stext,
          "流式客户端拿到 tool_call 帧 + [DONE]")
    check(WANT_RETRY_MARK not in stext,
          "⭐ 纠正提示**没有**进客户端流（纪律⑦）",
          "实际流里出现了 %r" % WANT_RETRY_MARK)

    mi = rt.get("missing") or {}
    mch = ((mi.get("json") or {}).get("choices") or [{}])[0]
    mtcs = (mch.get("message") or {}).get("tool_calls") or []
    check(mi.get("status") == WANT_RETRY_STATUS and mi.get("streams") == WANT_RETRY_STREAMS,
          "缺必填参数 ⇒ 也重发（上游 %d 次）" % WANT_RETRY_STREAMS,
          "实际 status=%r streams=%r" % (mi.get("status"), mi.get("streams")))
    check(len(mtcs) == 1 and (mtcs[0].get("function") or {}).get("name") == WANT_RETRY_MISS_TOOL
          and (mtcs[0].get("function") or {}).get("arguments") == WANT_RETRY_MISS_ARGS,
          "重发后参数完整 == %r" % WANT_RETRY_MISS_ARGS, "实际 %r" % (mtcs,))

    logs = rt.get("log") or []
    check(len(logs) == 3, "三条请求都留了日志", "实际 %d 条" % len(logs))
    if len(logs) == 3:
        check(all(l.get("retry") == WANT_RETRY_LOG_RETRY for l in logs),
              "日志 retry == %d（三条都重试了）" % WANT_RETRY_LOG_RETRY,
              "实际 %r" % ([l.get("retry") for l in logs],))
        check(all(l.get("retry_arm") == WANT_RETRY_ARM for l in logs),
              "日志 retry_arm == %r" % WANT_RETRY_ARM,
              "实际 %r" % ([l.get("retry_arm") for l in logs],))
        check(all(l.get("retry_ok") == WANT_RETRY_OK for l in logs),
              "日志 retry_ok == %d（重发后可用）" % WANT_RETRY_OK,
              "实际 %r" % ([l.get("retry_ok") for l in logs],))
        check(logs[0].get("retry_reason") == WANT_RETRY_REASON
              and logs[1].get("retry_reason") == WANT_RETRY_REASON,
              "前两条 retry_reason == %r" % WANT_RETRY_REASON,
              "实际 %r" % ([logs[0].get("retry_reason"), logs[1].get("retry_reason")],))
        check(logs[2].get("retry_reason") == WANT_RETRY_MISS_REASON,
              "第三条 retry_reason == %r" % WANT_RETRY_MISS_REASON,
              "实际 %r" % (logs[2].get("retry_reason"),))

    tr = rt.get("trace_retry") or []
    tq = rt.get("trace_question") or []
    check(len(tr) == WANT_RETRY_TRACE_N, "trace 里有 %d 条重发记录" % WANT_RETRY_TRACE_N,
          "实际 %d 条" % len(tr))
    check(all(WANT_RETRY_MARK not in t for t in tr),
          "⭐ 重发的 question 里**没有任何纠正文字**（不干扰上游上下文）",
          "实际 %r" % ([t[-80:] for t in tr[:1]],))
    # ⭐⭐ 纪律⑥：判据打在**真正发给上游的请求**上（不是网关自己记的变量）
    qs = rt.get("questions") or []
    check(len(qs) == WANT_RETRY_QUESTIONS,
          "三次请求各打上游 2 次 ⇒ 抓到 %d 条真实 question" % WANT_RETRY_QUESTIONS,
          "实际 %d 条" % len(qs))
    check(all(WANT_RETRY_MARK not in q for q in qs),
          "⭐ 真正发给上游的 question 里**没有任何纠正文字**（不干扰上游上下文）",
          "实际 %r" % ([q[-80:] for q in qs[:1]],))
    # ⚠️ 2026-12-07 变异测试抓到（m_body_empty / u_courses_empty）：原来 detail 里直接
    #    `qs[4]`——而 check() 的 detail 参数**先求值**，qs 不足 5 条时抛 IndexError
    #    ⇒ 判据崩（变异脚本按「崩溃」算，不算红）。detail 一律改切片，长度不足让 cond 自己 False。
    _qpairs = ([qs[i] == qs[i + 1] for i in range(0, min(len(qs) - 1, 5), 2)]
               if len(qs) > 1 else [])
    check(len(qs) == WANT_RETRY_QUESTIONS and _qpairs == WANT_RETRY_PAIRS,
          "⭐ 重发的那次与第一次**逐字相同**（原样重发，不追加任何东西）",
          "实际每对是否相同：%r" % (_qpairs,))

    print("[11e] 上游零字节（静默关流）⇒ 必须纳入重发（纪律⑤：端到端）", flush=True)
    em = r.get("retry_empty") or {}
    check((em.get("health") or {}).get("broken_retry") == WANT_RETRY_HEALTH,
          "空流场景 /health 的 broken_retry == %r" % WANT_RETRY_HEALTH,
          "实际 %r" % ((em.get("health") or {}).get("broken_retry"),))

    ens = em.get("nonstream") or {}
    check(ens.get("status") == WANT_RETRY_STATUS,
          "空流非流式：第一轮零字节 ⇒ 重发后 → %d" % WANT_RETRY_STATUS,
          "实际 %r" % (ens.get("status"),))
    check(ens.get("streams") == WANT_EMPTY_STREAMS_NS,
          "空流非流式：上游恰好被打 %d 次（ask 内部两轮空 + broken_retry 一轮）" % WANT_EMPTY_STREAMS_NS,
          "实际 %r" % (ens.get("streams"),))
    ench = ((ens.get("json") or {}).get("choices") or [{}])[0]
    entcs = (ench.get("message") or {}).get("tool_calls") or []
    check(ench.get("finish_reason") == WANT_EMPTY_FINISH
          and len(entcs) == 1
          and (entcs[0].get("function") or {}).get("name") == WANT_EMPTY_TOOL
          and (entcs[0].get("function") or {}).get("arguments") == WANT_EMPTY_ARGS,
          "⭐ 客户端拿到 %r(%r)，**不再是空答复**" % (WANT_EMPTY_TOOL, WANT_EMPTY_ARGS),
          "实际 %r" % (ench,))

    esm = em.get("stream") or {}
    etext = esm.get("text") or ""
    check(esm.get("streams") == WANT_EMPTY_STREAMS and "data: [DONE]" in etext,
          "空流流式：同样重发（上游 %d 次 + 客户端拿到 [DONE]）" % WANT_EMPTY_STREAMS,
          "实际 streams=%r done=%r" % (esm.get("streams"), "data: [DONE]" in etext))

    elogs = em.get("log") or []
    check(len(elogs) == WANT_EMPTY_LOGS, "空流两条请求都留了日志", "实际 %d 条" % len(elogs))
    if len(elogs) == WANT_EMPTY_LOGS:
        check(all(l.get("retry") == WANT_EMPTY_RETRY for l in elogs),
              "日志 retry == %d（两条都重发了）" % WANT_EMPTY_RETRY,
              "实际 %r" % ([l.get("retry") for l in elogs],))
        check(all(l.get("retry_arm") == WANT_EMPTY_ARM for l in elogs),
              "日志 retry_arm == %r" % WANT_EMPTY_ARM,
              "实际 %r" % ([l.get("retry_arm") for l in elogs],))
        check(all(l.get("retry_reason") == WANT_EMPTY_REASON for l in elogs),
              "⭐ 日志 retry_reason == %r（生产空答复就是这一类）" % WANT_EMPTY_REASON,
              "实际 %r" % ([l.get("retry_reason") for l in elogs],))
        check(all(l.get("retry_ok") == WANT_EMPTY_OK for l in elogs),
              "日志 retry_ok == %d（重发后拿到可用结果）" % WANT_EMPTY_OK,
              "实际 %r" % ([l.get("retry_ok") for l in elogs],))

    eqs = em.get("questions") or []
    check(len(eqs) == WANT_EMPTY_QUESTIONS and all(x == eqs[0] for x in eqs),
          "⭐ 真正发给上游的 question 抓到 %d 条，且**每一次都与第一次逐字相同**" % WANT_EMPTY_QUESTIONS,
          "实际 %d 条" % len(eqs))

    print("[11f] 解析失败 + 重发也没救回 ⇒ 这条消息**不许往下游发**", flush=True)
    fb = r.get("refuse_broken") or {}
    fns = fb.get("nonstream") or {}
    fns_text = fns.get("text") or ""
    check(fns.get("status") == WANT_REFUSE_STATUS,
          "非流式：坏消息不下发 ⇒ %d" % WANT_REFUSE_STATUS,
          "实际 %r" % (fns.get("status"),))
    check(WANT_REFUSE_TEXT_MARK not in fns_text,
          "非流式：残片正文**没有**发给客户端", "实际 %r" % (fns_text[:200],))
    fsm = fb.get("stream") or {}
    fsm_text = fsm.get("text") or ""
    check(WANT_REFUSE_TEXT_MARK not in fsm_text,
          "流式：残片正文**没有**发给客户端", "实际 %r" % (fsm_text[:200],))
    check(WANT_REFUSE_ERR_MARK in fsm_text and "data: [DONE]" not in fsm_text,
          "流式：走错误帧 %r 且**没有** [DONE]" % WANT_REFUSE_ERR_MARK,
          "实际 %r" % (fsm_text[:200],))
    check(fns.get("streams") == WANT_REFUSE_STREAMS and fsm.get("streams") == WANT_REFUSE_STREAMS,
          "上游各被打 %d 次（第一轮 + 重发一轮）" % WANT_REFUSE_STREAMS,
          "实际 ns=%r sm=%r" % (fns.get("streams"), fsm.get("streams")))
    flogs = fb.get("log") or []
    check(len(flogs) == WANT_REFUSE_LOGS, "两条请求都留了日志", "实际 %d 条" % len(flogs))
    if len(flogs) == WANT_REFUSE_LOGS:
        check(all(l.get("status") == WANT_REFUSE_STATUS and l.get("ok") == 0 for l in flogs),
              "日志 status == %d 且 ok == 0" % WANT_REFUSE_STATUS,
              "实际 %r" % ([(l.get("status"), l.get("ok")) for l in flogs],))
        check(all(l.get("proto_broken") == 1 and l.get("tool_calls") == 0 for l in flogs),
              "日志 proto_broken == 1 且 tool_calls == 0",
              "实际 %r" % ([(l.get("proto_broken"), l.get("tool_calls")) for l in flogs],))
        check(all(l.get("retry") == WANT_REFUSE_RETRY for l in flogs),
              "日志 retry == %d（确实重发过）" % WANT_REFUSE_RETRY,
              "实际 %r" % ([l.get("retry") for l in flogs],))
        check(all(str(l.get("retry_reason") or "").startswith(WANT_REFUSE_REASON_PREFIX) for l in flogs),
              "日志 retry_reason 以 %r 开头" % WANT_REFUSE_REASON_PREFIX,
              "实际 %r" % ([l.get("retry_reason") for l in flogs],))
        check(all(l.get("retry_ok") == WANT_REFUSE_RETRY_OK for l in flogs),
              "⭐ 日志 retry_ok == %d（协议仍坏 ⇒ 不算救回）" % WANT_REFUSE_RETRY_OK,
              "实际 %r" % ([l.get("retry_ok") for l in flogs],))
        check(all(WANT_REFUSE_ERR_MARK in str(l.get("error") or "") for l in flogs),
              "日志 error 含 %r" % WANT_REFUSE_ERR_MARK,
              "实际 %r" % ([l.get("error") for l in flogs],))
    fqs = fb.get("questions") or []
    check(len(fqs) == WANT_REFUSE_QUESTIONS and all(x == fqs[0] for x in fqs),
          "重发仍是**逐字相同**的 question（%d 条）" % WANT_REFUSE_QUESTIONS,
          "实际 %d 条" % len(fqs))

    print("[11b] 开关缺省 off ⇒ 不许重发（生产行为不变）", flush=True)
    of = r.get("retry_off") or {}
    check((of.get("health") or {}).get("broken_retry") == WANT_RETRY_OFF_HEALTH,
          "/health 的 broken_retry 缺省 == %r" % WANT_RETRY_OFF_HEALTH,
          "实际 %r" % ((of.get("health") or {}).get("broken_retry"),))
    check(of.get("streams") == WANT_OFF_STREAMS,
          "上游只被打 %d 次（不重发）" % WANT_OFF_STREAMS, "实际 %r" % (of.get("streams"),))
    check(of.get("status") == WANT_OFF_STATUS,
          "坏块 ⇒ %d（与现状一致）" % WANT_OFF_STATUS, "实际 %r" % (of.get("status"),))
    check(WANT_OFF_MARK in (of.get("text") or ""),
          "报错文案含 %r" % WANT_OFF_MARK, "实际 %r" % ((of.get("text") or "")[:120],))
    check((of.get("log") or {}).get("retry") == WANT_OFF_LOG_RETRY,
          "日志 retry == %d" % WANT_OFF_LOG_RETRY,
          "实际 %r" % ((of.get("log") or {}).get("retry"),))

    print("[12] 上游思考缺省不截断（纪律⑤：端到端）", flush=True)
    rl = r.get("reasoning_long") or {}
    check(rl.get("status") == WANT_REASONING_LONG_STATUS,
          "流式请求 → %d" % WANT_REASONING_LONG_STATUS, "实际 %r" % (rl.get("status"),))
    check(rl.get("reasoning_chars") == WANT_REASONING_LONG,
          "客户端拿到的思考 == %d 字（一字不截）" % WANT_REASONING_LONG,
          "实际 %r" % (rl.get("reasoning_chars"),))
    check(rl.get("hasDone") is True, "收到 data: [DONE]")

    print("[13] 有工具调用时块外正文不许丢（纪律⑤⑥：判据打在客户端收到的结果上）", flush=True)
    kt = r.get("keep_text") or {}
    kn = kt.get("nonstream") or {}
    check(kn.get("status") == WANT_KEEP_STATUS,
          "非流式 → %d" % WANT_KEEP_STATUS, "实际 %r" % (kn.get("status"),))
    kch = ((kn.get("json") or {}).get("choices") or [{}])[0]
    kmsg = kch.get("message") or {}
    kcontent = kmsg.get("content")
    check(isinstance(kcontent, str) and kcontent.strip() == WANT_KEEP_TEXT,
          "⭐ 非流式：客户端拿到的 content == %r（正文没被吞）" % WANT_KEEP_TEXT,
          "实际 %r" % (kcontent,))
    check("<tool" not in (kcontent or ""),
          "content 里没有工具块残片", "实际 %r" % ((kcontent or "")[:120],))
    ktcs = kmsg.get("tool_calls") or []
    check(len(ktcs) == WANT_KEEP_NCALLS
          and (ktcs[0].get("function") or {}).get("name") == WANT_KEEP_TOOL
          and (ktcs[0].get("function") or {}).get("arguments") == WANT_KEEP_ARGS,
          "非流式：同时拿到 %r(%r)" % (WANT_KEEP_TOOL, WANT_KEEP_ARGS),
          "实际 %r" % (ktcs,))
    check(kch.get("finish_reason") == WANT_KEEP_FINISH,
          "finish_reason == %r" % WANT_KEEP_FINISH, "实际 %r" % (kch.get("finish_reason"),))

    ks = kt.get("stream") or {}
    check(ks.get("status") == WANT_KEEP_STATUS,
          "流式 → %d" % WANT_KEEP_STATUS, "实际 %r" % (ks.get("status"),))
    kscontent = ks.get("content") or ""
    check(kscontent.strip() == WANT_KEEP_TEXT,
          "⭐ 流式：客户端拿到的 content == %r（正文没被吞）" % WANT_KEEP_TEXT,
          "实际 %r" % (kscontent,))
    check("<tool" not in kscontent,
          "流式 content 里没有工具块残片", "实际 %r" % (kscontent[:120],))
    # ⚠️ 流式每个调用发**两帧**（先 name 后 arguments）⇒ 必须按 index 归并后再断言
    kframes = ks.get("frames") or []
    kcalls = {}
    for tc in kframes:
        idx = tc.get("index", 0)
        fn = tc.get("function") or {}
        cur = kcalls.setdefault(idx, {"name": "", "arguments": ""})
        cur["name"] += fn.get("name") or ""
        cur["arguments"] += fn.get("arguments") or ""
    check(len(kcalls) == WANT_KEEP_NCALLS,
          "流式：归并后恰好 %d 个调用" % WANT_KEEP_NCALLS,
          "实际 %r（原始帧 %d 条）" % (sorted(kcalls), len(kframes)))
    kfirst = kcalls.get(0) or {}
    check(kfirst.get("name") == WANT_KEEP_TOOL
          and kfirst.get("arguments") == WANT_KEEP_ARGS,
          "流式：同时拿到 %r(%r)" % (WANT_KEEP_TOOL, WANT_KEEP_ARGS),
          "实际 %r" % (kfirst,))
    check(ks.get("hasDone") is True, "流式收到 data: [DONE]")

    print("[14] 上游退化输出：无限的 </｜DSML｜>（纪律⑤⑥：判据打在客户端收到的字节上）", flush=True)
    scl = r.get("stray_closers") or {}
    scln = scl.get("nonstream") or {}
    check(scln.get("status") == WANT_LOOP_STATUS,
          "非流式 → %d" % WANT_LOOP_STATUS, "实际 %r" % (scln.get("status"),))
    nmsg = (((scln.get("json") or {}).get("choices") or [{}])[0]).get("message") or {}
    check(nmsg.get("content") == WANT_LOOP_CONTENT,
          "⭐ 非流式：客户端只拿到真正文 %r（%d 个闭合标签一个都没下发）" % (WANT_LOOP_CONTENT, WANT_LOOP_N),
          "实际 %r" % (nmsg.get("content"),))
    check(WANT_LOOP_CLOSER not in str(nmsg.get("content") or ""),
          "非流式：content 里没有闭合标签", "实际 %r" % (str(nmsg.get("content"))[:120],))
    scls = scl.get("stream") or {}
    check(scls.get("status") == WANT_LOOP_STATUS,
          "流式 → %d" % WANT_LOOP_STATUS, "实际 %r" % (scls.get("status"),))
    check((scls.get("content") or "") == WANT_LOOP_CONTENT,
          "⭐ 流式：客户端拼出来的正文 == %r" % WANT_LOOP_CONTENT,
          "实际 %r" % ((scls.get("content") or "")[:160],))
    check(WANT_LOOP_CLOSER not in (scls.get("text") or ""),
          "流式：整条 SSE 里一个闭合标签都没有", "实际 %r" % ((scls.get("text") or "")[:200],))
    check(scls.get("hasDone") is True,
          "流式：跑完并收到 data: [DONE]（没有被「无限的」标签挂死）")
    sclog = scl.get("log") or []
    check(len(sclog) == WANT_LOOP_LOGS, "三条请求都留了日志", "实际 %d 条" % len(sclog))
    if len(sclog) == WANT_LOOP_LOGS:
        # ⭐ 硬编码三条各自的期望（纪律①：不从被测对象里取）
        check([l.get("native_loop_closers") for l in sclog]
              == [WANT_LOOP_N, WANT_LOOP_N, WANT_LOOP_REASON_N, WANT_LOOP_REASON_N,
                  WANT_LOOP_REASON_BIG, WANT_SOUP_TOKENS, None, WANT_OPEN_SOUP_TOKENS],
              "⭐ 日志 native_loop_closers == [%d, %d, %d, %d, %d]（正文两条 + 思考三条；纪律③）"
              % (WANT_LOOP_N, WANT_LOOP_N, WANT_LOOP_REASON_N, WANT_LOOP_REASON_N,
                 WANT_LOOP_REASON_BIG),
              "实际 %r" % ([l.get("native_loop_closers") for l in sclog],))
        srec14 = [l for l in sclog if l.get("stream") == 1]
        check(len(srec14) == 6 and srec14[0].get("native_loop_cut") == 1,
              "⭐ 流式（正文通道 2000 个）：native_loop_cut == 1（熔断生效）",
              "实际 %r" % ([(l.get("stream"), l.get("native_loop_cut")) for l in sclog],))
        check(len(srec14) == 6 and srec14[1].get("native_loop_cut") is None,
              "流式（思考通道 100 个）：< 熔断阈值 512 ⇒ 只塌陷、不熔断",
              "实际 %r" % ([(l.get("stream"), l.get("native_loop_cut")) for l in sclog],))
        check([l.get("status") for l in sclog] == [200, 200, 200, 200, 502, 200, 200, 200],
              "前四条算成功；第五条（思考超阈值）如实 502 —— 熔断不许装成功",
              "实际 %r" % ([(l.get("status"), l.get("ok")) for l in sclog],))
        check(len(srec14) == 6 and srec14[2].get("native_loop_cut") == 1,
              "⭐ 思考通道 600 个（≥512）：native_loop_cut == 1（熔断器连思考一起数）",
              "实际 %r" % ([(l.get("stream"), l.get("native_loop_cut")) for l in sclog],))

    # ⭐⭐ 思考通道（2026-12-13 二次事故）：客户端拿到的 reasoning 里不许有闭合标签
    rcl = r.get("stray_closers_reasoning") or {}
    check(rcl.get("status") == WANT_LOOP_STATUS,
          "思考通道 → %d" % WANT_LOOP_STATUS, "实际 %r" % (rcl.get("status"),))
    check(WANT_LOOP_CLOSER not in (rcl.get("text") or ""),
          "⭐ 思考通道：整条 SSE 里一个闭合标签都没有",
          "实际 %r" % ((rcl.get("text") or "")[:200],))
    check((rcl.get("reasoning") or "") == WANT_LOOP_REASON_TEXT,
          "⭐ 思考通道：客户端拼出来的 reasoning == %r" % WANT_LOOP_REASON_TEXT,
          "实际 %r" % ((rcl.get("reasoning") or "")[:160],))
    check((rcl.get("content") or "") == WANT_LOOP_CONTENT,
          "思考塌陷不影响正文（正文仍是 %r）" % WANT_LOOP_CONTENT,
          "实际 %r" % ((rcl.get("content") or "")[:160],))
    check(rcl.get("hasDone") is True,
          "思考通道：跑完并收到 data: [DONE]")

    # ⭐⭐ 非流式：reasoning_content 走的是 chat.ts 的组装，不是流式缓冲 ⇒ 单独钉
    rcn = r.get("stray_closers_reasoning_nonstream") or {}
    check(rcn.get("status") == WANT_LOOP_STATUS,
          "非流式（思考通道）→ %d" % WANT_LOOP_STATUS, "实际 %r" % (rcn.get("status"),))
    nmsg4 = (((rcn.get("json") or {}).get("choices") or [{}])[0]).get("message") or {}
    check((nmsg4.get("reasoning_content") or "") == WANT_LOOP_REASON_TEXT,
          "⭐ 非流式：reasoning_content == %r" % WANT_LOOP_REASON_TEXT,
          "实际 %r" % ((nmsg4.get("reasoning_content") or "")[:160],))
    check(WANT_LOOP_CLOSER not in (rcn.get("text") or ""),
          "非流式：整条响应里一个闭合标签都没有",
          "实际 %r" % ((rcn.get("text") or "")[:200],))

    # ⭐⭐ 标签汤：闭合标签 + 空开标签 + 无 < 残片 交替（旧规则一个都抓不到）
    sp = r.get("stray_closers_soup") or {}
    check(sp.get("status") == WANT_LOOP_STATUS,
          "标签汤 → %d" % WANT_LOOP_STATUS, "实际 %r" % (sp.get("status"),))
    check((sp.get("content") or "") == WANT_LOOP_CONTENT,
          "⭐ 标签汤：客户端只拿到真正文 %r" % WANT_LOOP_CONTENT,
          "实际 %r" % ((sp.get("content") or "")[:200],))
    check(WANT_LOOP_CLOSER not in (sp.get("text") or ""),
          "标签汤：整条 SSE 里一个闭合标签都没有",
          "实际 %r" % ((sp.get("text") or "")[:200],))
    check("爪DSML" not in (sp.get("text") or ""),
          "标签汤：新变体 </爪DSML>（夹垃圾字）也没漏出去",
          "实际 %r" % ((sp.get("text") or "")[:200],))
    check("\uff5cDSML\uff5c>" not in (sp.get("text") or ""),
          "标签汤：连「无 < 残片」也没漏出去",
          "实际 %r" % ((sp.get("text") or "")[:200],))
    check(sp.get("hasDone") is True, "标签汤：跑完并收到 data: [DONE]")

    # ⭐⭐ 合法三层嵌套：3 个连续收口必须保留（这是今天 502 的真凶）
    nc = r.get("nested_call") or {}
    check(nc.get("status") == WANT_LOOP_STATUS,
          "合法三层嵌套 → %d（不许判 truncated）" % WANT_LOOP_STATUS,
          "实际 %r" % (nc.get("status"),))
    check(len(nc.get("frames") or []) == 2,
          "⭐ 合法嵌套：拿到 2 条 tool_call 增量帧（name + args）",
          "实际 %r" % (nc.get("frames"),))
    check("truncated" not in (nc.get("text") or ""),
          "合法嵌套：响应里没有 truncated 报错",
          "实际 %r" % ((nc.get("text") or "")[:160],))
    check(nc.get("hasDone") is True, "合法嵌套：跑完并收到 data: [DONE]")

    # ⭐ 空开标签汤（只有开标签）
    osoup = r.get("stray_open_soup") or {}
    check(osoup.get("status") == WANT_LOOP_STATUS,
          "空开标签汤 → %d" % WANT_LOOP_STATUS, "实际 %r" % (osoup.get("status"),))
    check((osoup.get("content") or "") == WANT_LOOP_CONTENT,
          "⭐ 空开标签汤：客户端只拿到真正文 %r" % WANT_LOOP_CONTENT,
          "实际 %r" % ((osoup.get("content") or "")[:160],))
    check("DSML" not in (osoup.get("text") or ""),
          "空开标签汤：SSE 里连 DSML 字样都没有",
          "实际 %r" % ((osoup.get("text") or "")[:160],))
    check(osoup.get("hasDone") is True, "空开标签汤：跑完并收到 data: [DONE]")

    print()
    if fails:
        print("❌ TS 网关 e2e 失败 %d 项：%s" % (len(fails), "、".join(fails)))
        return 1
    print("✅ TS 网关 e2e 通过（真 HTTP 入口 + 桩上游）")
    return 0


if __name__ == "__main__":
    try:
        _rc = main()
    except Exception as _e:  # noqa: BLE001
        print("💥 判据崩了：%s: %s" % (type(_e).__name__, str(_e)[:300]))
        sys.exit(3)
    sys.exit(_rc)
