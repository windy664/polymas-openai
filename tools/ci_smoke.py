#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tools/ci_smoke.py —— **真打上游**的冒烟 + 能力评分（CI / 手动）。

⚠️⚠️ 每次跑都会在课代表账号里留下**删不掉**的会话 ⇒ 必须 `POLYMAS_LIVE=1` 放行
   （走 tools/live_guard.py 的同一道闸）。

做什么：
  1) 选课：默认 **「国家安全教育」**（hikeAiCourse、有 kimi-k3.1-pro、不是被排除的「网络空间安全导论」）；
  2) 选模型：默认 `kimi-k3.1-pro`（该课没有 ⇒ 退到兜底模型，并**写进报告**）；
  3) 起一个**隔离**网关（独立 speed/log/reqlog/trace，端口默认 8403，绝不用 8402）；
  4) 打 9 项能力判据（权重与期望**全部硬编码**）⇒ 0-100 分；
  5) 尽量**真跑 opencode**（装 @opencode/cli，`opencode run` 非交互打网关）；
  6) 写 report.json / report.md；硬门槛不过或分数低于阈值 ⇒ 退出非 0。

⭐ 判据纪律：
  · 期望值硬编码在本文件（不引用被测模块的常量表）；
  · 「实际用了哪门课 / 哪个模型」从**网关自己写的 requests.jsonl** 读回来对账
    （不是从我们发出去的请求里读）⇒ 能抓到「偷偷用了默认课程」；
  · 任何降级（换课 / 换模型 / opencode 没跑成）都进报告，不许静默。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── ⭐ 硬编码的期望（纪律①：不引用被测对象的常量表）──
BANNED_COURSE = "网络空间安全导论"
#: ⭐ 默认被测课程（2026-12-06 用户拍板）：**国家安全教育**
#:   —— 它在课程池里、**有 kimi-k3.1-pro**，且不是被排除的那门。
#:   `--course` / `CI_SMOKE_COURSE` 留空时用它；不在池里才退回池首并**记一笔**（不静默）。
DEFAULT_COURSE = "国家安全教育"
WANT_MODEL = "kimi-k3.1-pro"
FALLBACK_MODELS = ["qwen3.8-max", "glm-5.3", "deepseek-v4.1-flash"]
# ⭐ 协议 v2（2026-12-06）：协议外壳是 <tool name="…"> 标签块；JSON 外壳与围栏都没有了
SHELL_MARK = "<tool"
# ⭐ 协议 v2 的标签识别（与 src/protocol/tags.ts 同口径：开标签必须在行首）
_TAG_OPEN = re.compile(r"^[ \t]*<tool\b([^>]*)>", re.IGNORECASE | re.MULTILINE)
_TAG_CLOSE = re.compile(r"</tool\s*>", re.IGNORECASE)
_TAG_NAME = re.compile(r"\bname\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", re.IGNORECASE)
_TAG_ARG = re.compile(r"<arg\b([^>]*)>([\s\S]*?)</arg\s*>", re.IGNORECASE)
# ⚠️ ``` 不再参与泄漏判定：正文里合法的 markdown 围栏不算协议泄漏（v1 才是）
PING_WORD = "PING_OK"
PROD_PORT = 8402
TOOL_NAME_WANT = "read"
ARG_KEYS_WANT = ("filePath", "path", "file", "filename")
#: ⭐ 顾问模型（用户 2026-12-05 拍板：**直接用 deepseek-v4.1-flash**）
#:   ⚠️ **不要 glm-5.3**：它会长时间「大思考」（实测 agent 路径 407 秒）⇒ 顾问要快。
#:   且**不能是被测模型自己**（自评没意义）。
JUDGE_PREF = ["deepseek-v4.1-flash", "qwen3.8-max", "Doubao-Seed-2.1-pro"]
JUDGE_BANNED = ["glm-5.3"]
JUDGE_WEIGHT = 20
#: ⭐⭐⭐ **opencode 真实任务**（用户 2026-12-05：测评要拿的是**它在 opencode 上的能力**）
#:    每个任务都在**真 opencode** 里跑（工具自动放行），判据打在**产物/输出**上，
#:    不是问模型「你做到了吗」。
OC_TASKS = [
    {"id": "O1", "name": "读文件并回答", "weight": 12,
     "files": {"data.txt": "答案是 42"},
     "prompt": "读取当前目录下的 data.txt，然后只回答里面的那个数字，不要解释。",
     "want_out": "42"},
    {"id": "O2", "name": "写文件", "weight": 12,
     "files": {},
     "prompt": "在当前目录下创建文件 out.txt，内容只写 OPENCODE_OK 这一个词。",
     "want_file": ("out.txt", "OPENCODE_OK")},
    {"id": "O3", "name": "执行命令", "weight": 12,
     "files": {},
     "prompt": "用 shell 执行 echo hello-ci，然后把命令的输出原样告诉我。",
     "want_out": "hello-ci"},
    {"id": "O4", "name": "多步组合", "weight": 12,
     "files": {"data.txt": "答案是 42"},
     "prompt": "先读 data.txt 里的数字，把它加 1，写进 result.txt（只写数字），最后告诉我你写了什么。",
     "want_file": ("result.txt", "43")},
    # ⭐⭐ 下面两个是**工具行为**（用户 2026-12-05：首要的是 opencode 的能力，不是内容）
    # ⭐ 2026-12-06 用户拍板「换个题目」：原「规划（todowrite）」长期 0/15
    #   —— 它只看「有没有调 todowrite」，与产物无关（模型不做 todowrite 就永远红）。
    #   ⇒ 换成**改已有文件**（edit 能力，O1-O4/O6 都没覆盖），判据打在**产物**上
    #     （纪律6：判据要打在用户可见的结果上），不限定它用 edit 还是 write。
    {"id": "O5", "name": "改文件（edit）", "weight": 15,
     "files": {"config.txt": "mode=debug" + chr(10) + "level=info" + chr(10)},
     "prompt": "把 config.txt 里的 mode=debug 改成 mode=release，其它内容保持不变，然后告诉我改完后 mode 的值。",
     # ⭐ 期望串里带换行 ⇒ 「在末尾追加一行 mode=release」不算过，必须是真改
     "want_file": ("config.txt", "mode=release" + chr(10) + "level=info")},
    {"id": "O6", "name": "信息不足时发问卷（question）", "weight": 15,
     "files": {"report.md": "# 报告" + chr(10) + "这里有一些内容。" + chr(10)},
     # ⭐ 故意**不给关键信息**（「我想要的那种格式」是什么？）⇒ 正确行为是**问用户**，
     #   而不是瞎猜一个格式就动手（这正是本会话开头排查的「该问我不问」）。
     "prompt": "请把 report.md 整理成我想要的那种格式。",
     "want_tool": "question"},
]
#: ⭐ 工具谱：整轮 opencode 任务里，期望至少用到这么多种**不同**工具
OC_TOOL_MENUS = ["read", "write", "edit", "shell", "todowrite", "question"]
OC_TOOL_MIN_KINDS = 4
OC_TOOLSET_WEIGHT = 12
OC_STABILITY_WEIGHT = 10
JUDGE_MIN = 12

OUT = os.path.abspath(os.environ.get("CI_SMOKE_OUT")
                       or os.path.join(REPO, "ci-smoke-out"))
os.makedirs(OUT, exist_ok=True)
os.makedirs(os.path.join(OUT, "trace"), exist_ok=True)
os.environ["POLYMAS_SPEED_FILE"] = os.path.join(OUT, "speed.json")
os.environ["POLYMAS_LOG_FILE"] = os.path.join(OUT, "requests.jsonl")
os.environ["POLYMAS_REQLOG_FILE"] = os.path.join(OUT, "requests_in.jsonl")
os.environ["POLYMAS_TRACE_DIR"] = os.path.join(OUT, "trace")

sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))

from live_guard import require_live  # noqa: E402

class AuthExpired(Exception):
    """⇒ 上游回 401：CI secret 里的凭证过期了。

    ⭐⭐ **这不是「代码坏了」** ⇒ 单独一个退出码（2）+ 专门的 ::error:: 标题，
       免得每次 push 都被人当成「测试挂了」去查代码。
    """


NOTES: list[str] = []

#: ⭐ 给「最终评测结果（中文）」汇总用 —— 成功 / 失败 / **早退**都要有结论
STATE: dict = {"course": "", "model": "", "checks": [], "score": None,
               "total": None, "min_score": None, "hard_failed": [], "reason": ""}


def note(msg: str) -> None:
    """⭐ 降级/意外一律记一笔，最后进报告（纪律③：不许静默）。"""
    NOTES.append(msg)
    print("  ⚠️ " + msg, flush=True)


def load_tools() -> list:
    p = os.path.join(REPO, "tools", "fixtures", "opencode_tools_20261204.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ─────────────────────────── HTTP ───────────────────────────

def _req(url: str, payload: dict, timeout: int):
    data = json.dumps(payload).encode("utf-8")
    return urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})


def chat(base: str, model: str, messages: list, tools=None,
         stream: bool = False, timeout: int = 600) -> dict:
    """⇒ 一次调用，形状统一成 {ok,status,error,content,reasoning,finish,done,
    tool_names,tool_args,first_byte_sec,sec}。"""
    out = {"ok": False, "status": 0, "error": "", "content": "", "reasoning": "",
           "finish": None, "done": False, "tool_names": [], "tool_args": {},
           "first_byte_sec": None, "sec": 0.0}
    payload = {"model": model, "messages": messages, "stream": bool(stream)}
    if tools:
        payload["tools"] = tools
    url = base + "/v1/chat/completions"
    t0 = time.time()
    try:
        with urllib.request.urlopen(_req(url, payload, timeout), timeout=timeout) as r:
            out["status"] = r.status
            if not stream:
                body = r.read().decode("utf-8", "replace")
                j = json.loads(body)
                ch = (j.get("choices") or [{}])[0]
                msg = ch.get("message") or {}
                out["content"] = msg.get("content") or ""
                out["reasoning"] = msg.get("reasoning_content") or ""
                out["finish"] = ch.get("finish_reason")
                for t in msg.get("tool_calls") or []:
                    fn = t.get("function") or {}
                    nm = fn.get("name") or "?"
                    out["tool_names"].append(nm)
                    out["tool_args"][nm] = fn.get("arguments") or ""
                out["ok"] = True
            else:
                names: dict = {}
                args_by: dict = {}
                for raw in r:
                    if out["first_byte_sec"] is None:
                        out["first_byte_sec"] = round(time.time() - t0, 2)
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    body = line[5:].strip()
                    if body == "[DONE]":
                        out["done"] = True
                        break
                    try:
                        j = json.loads(body)
                    except ValueError:
                        continue
                    ch = (j.get("choices") or [{}])[0]
                    if ch.get("finish_reason"):
                        out["finish"] = ch["finish_reason"]
                    d = ch.get("delta") or {}
                    if d.get("reasoning_content"):
                        out["reasoning"] += d["reasoning_content"]
                    if d.get("content"):
                        out["content"] += d["content"]
                    for tc in d.get("tool_calls") or []:
                        i = tc.get("index", 0)
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            names[i] = fn["name"]
                        a = fn.get("arguments")
                        if a:
                            args_by[i] = args_by.get(i, "") + a
                out["tool_names"] = [names.get(i, "?") for i in sorted(names)]
                out["tool_args"] = {names.get(i, "?"): args_by.get(i, "")
                                    for i in sorted(names)}
                out["ok"] = True
    except urllib.error.HTTPError as e:
        out["status"] = e.code
        try:
            out["error"] = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            out["error"] = str(e)[:300]
    except Exception as e:  # noqa: BLE001
        out["error"] = type(e).__name__ + ": " + str(e)[:300]
    out["sec"] = round(time.time() - t0, 1)
    return out


def get_json(url: str, timeout: int = 30):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return 0, {"error": type(e).__name__ + ": " + str(e)[:200]}


# ─────────────────────────── 选课 / 选模型 ───────────────────────────

def discover(want_course: str, want_model: str):
    """⇒ (course, model, courses_seen, codes_seen)。只读上游目录接口，不建会话。

    ⭐ 2026-12-06：数据源改成 tools/ts_discover_probe.mjs。
       Python 网关已删；而且冒烟本来就该测**生产在跑的那份代码**（src/*.ts）。
    """
    probe = os.path.join(REPO, "tools", "ts_discover_probe.mjs")
    p = subprocess.run(["node", probe], cwd=REPO, capture_output=True, text=True,
                       env=dict(os.environ), timeout=600)
    out: dict = {}
    try:
        out = json.loads((p.stdout or "").strip().splitlines()[-1])
    except Exception:  # noqa: BLE001
        out = {}
    if p.returncode == 3:
        raise AuthExpired(
            "凭证已作废（上游回 401）：CI secret 里的 cookie 过期了，**不是代码坏了**。"
            "⇒ 在开发机上跑 tools/ci_set_secrets.sh 重新推一次 secret。"
            "⚠️ polymas 会话的服务端过期比 JWT 的 exp 早得多（实测 11:46 能用、19:23 就 401）。")
    if p.returncode != 0 or not out.get("ok"):
        raise SystemExit("❌ 选课探针失败（退出码 %s）：%s%s"
                         % (p.returncode, out.get("message") or out.get("error") or "?",
                            chr(10) + (p.stderr or "")[-1500:]))
    print("  凭证来源：%s" % out.get("cred_source", "?"), flush=True)
    print("  ✅ 凭证有效", flush=True)
    seen = [(str(c.get("name") or ""), str(c.get("type") or ""))
            for c in out.get("courses", [])]
    pool = [n for n, t in seen if t == "hikeAiCourse" and n and n != BANNED_COURSE]
    if not pool:
        raise SystemExit("❌ 课程池里没有可用的 hikeAiCourse（排除 %s 后为空）：%r"
                         % (BANNED_COURSE, seen))
    if want_course:
        if want_course not in pool:
            raise SystemExit("❌ 指定课程 %r 不在可选池里：%r" % (want_course, pool))
        course = want_course
    elif DEFAULT_COURSE in pool:
        course = DEFAULT_COURSE
    else:
        course = pool[0]
        note("默认课程 %s 不在可选池里 ⇒ 退到 %s（池：%r）"
             % (DEFAULT_COURSE, course, pool))
    codes = [str(x) for x in (out.get("codes_by_course", {}) or {}).get(course, [])]
    if want_model in codes:
        model = want_model
    else:
        model = ""
        for f in FALLBACK_MODELS:
            if f in codes:
                model = f
                break
        if not model:
            raise SystemExit("❌ %s 没有可用模型：%r" % (course, codes))
        note("首选模型 %s 不在「%s」的模型清单里 ⇒ 已退到 %s（清单：%s）"
             % (want_model, course, model, ",".join(codes)))
    return course, model, seen, codes


# ─────────────────────────── 网关 ───────────────────────────

#: ⭐⭐ TS 网关在 CI 里必须用**生产同款开关**（2026-12-06 补的缺口）：
#:    原来 start_gateway 只设 ADDR/COURSE ⇒ gateway=ts 测的是**默认开关**，
#:    而生产开了下面这一整套 ⇒ CI 的真上游冒烟**根本没测到生产配置**。
#:    值与 ~/.config/polymas-openai/env 一致；只含开关，**不含任何凭证**。
#:    ⚠️ 2026-12-06 起只有 ts 网关（Python 网关已删）。
TS_PROD_SWITCHES = {
    "POLYMAS_AGENT_LANE_MODEL": "off",
    "POLYMAS_AGENT_SOFT_PROTOCOL": "1",
    "POLYMAS_AGENT_TOOL_HINT": "0",
    "POLYMAS_BRACKET_COMPLETE": "1",
    "POLYMAS_CLEAN_TIME": "off",
    "POLYMAS_COMPACT_LITE": "1",
    "POLYMAS_CONTEXT_HEAD_RATIO": "0.5",
    "POLYMAS_DESC_BUDGET": "2000",
    "POLYMAS_DESC_COMPRESS": "1",
    "POLYMAS_DESC_KEEP_TRIGGER": "1",
    "POLYMAS_FORWARD_SYSTEM": "1",
    "POLYMAS_HEARTBEAT": "15",
    "POLYMAS_INJECT_ENV": "0",
    "POLYMAS_MAX_CONTEXT_CHARS": "600000",
    "POLYMAS_PLAIN_FINAL": "1",
    "POLYMAS_QUEST_REAL_USER": "1",
    "POLYMAS_SYSTEM_PROMPT": "task",
    "POLYMAS_TIMEOUT_LONG": "600",
    "POLYMAS_TIMEOUT_LONG_CHARS": "60000",
    "POLYMAS_TOOL_EXAMPLE_FAKE": "1",
    "POLYMAS_TOOL_FENCE": "1",
    "POLYMAS_TOOL_ORDER": "head",
    "POLYMAS_TOOL_PROTO_FENCE": "1",
    "POLYMAS_TOOL_WORDING": "plain",
}


def start_gateway(port: int, course: str, gateway: str = "ts"):
    """⇒ (进程, base, 错误串)。被测对象 = src/main.ts（生产在跑的那份）。

    ⭐ 2026-12-06：Python 网关已删 ⇒ 只剩 ts 一条路。
       gateway 参数只留给手动跑（`--gateway ts`）；workflow 里已经不需要传。
    """
    if port == PROD_PORT:
        raise SystemExit("❌ 端口 %d 是生产网关，冒烟绝不能用它" % port)
    env = dict(os.environ)
    env["POLYMAS_ADDR"] = "127.0.0.1:%d" % port
    env["POLYMAS_COURSE"] = course
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    log = open(os.path.join(OUT, "gw.log"), "w", encoding="utf-8")
    # ⭐⭐ 带上生产同款开关（否则测的不是生产配置）。
    #   ⚠️ 用「只补缺」语义：**显式 env 优先** ⇒ workflow 传的 arm / scaffold
    #   （POLYMAS_PLAIN_FINAL / POLYMAS_TOOL_SCAFFOLD）不会被这里覆盖掉。
    injected = 0
    for _k, _v in TS_PROD_SWITCHES.items():
        if not env.get(_k):
            env[_k] = _v
            injected += 1
    print("  注入生产开关 %d / %d 条（显式 env 优先）"
          % (injected, len(TS_PROD_SWITCHES)), flush=True)
    # ⭐ TS 网关启动要先 warmup（拉课程/学伴/模型）⇒ 就绪探针会等它
    cmd = ["node", os.path.join(REPO, "src", "main.ts")]
    p = subprocess.Popen(cmd, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT)
    base = "http://127.0.0.1:%d" % port
    # ⭐⭐ 就绪探针必须用**纯本地**端点（/polymas/env）。
    #    2026-12-05 CI 实测踩过：拿 /v1/models 探就绪 ⇒ 它要打上游拉全课程目录 +
    #    探测别名表 ⇒ CI 里每次探针都超 8 秒 ⇒ 90 次探针烧掉 **13 分钟**才报「没起来」，
    #    而网关其实一直是好的（gw.log 里全是 BrokenPipe = 我们自己把连接掐了）。
    # ⭐ TS 网关要先 warmup（1 + N×2~3 次上游 HTTP）⇒ 给 300s
    deadline = time.time() + 300
    while time.time() < deadline:
        if p.poll() is not None:
            return p, base, "网关进程退出 code=%s" % p.returncode
        st, _ = get_json(base + "/polymas/env", timeout=5)
        if st == 200:
            break
        time.sleep(1)
    else:
        return p, base, "网关 300 秒内没起来（/polymas/env 一直不响应）"
    # 目录预热：让别名表/课程缓存在判据开始前就绪（**不阻塞、不算失败**）
    t0 = time.time()
    st, _ = get_json(base + "/v1/models", timeout=180)
    print("  目录预热 /v1/models：status=%s 用时=%.1fs" % (st, time.time() - t0), flush=True)
    return p, base, ""


#: ⭐ gw.log 里出现这些字样 ⇒ 判定为**瞬时**网络抖动 ⇒ 值得重试（2026-12-06 用户拍板）
TRANSIENT_MARKERS = ("socket hang up", "ECONNRESET", "ECONNREFUSED", "ETIMEDOUT",
                     "EAI_AGAIN", "fetch failed",
                     "Client network socket disconnected")


def _kill_quietly(p) -> None:
    """上一次没起来的网关进程必须收干净，否则端口占着，下一次必然又失败。"""
    if p is None:
        return
    try:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except Exception:  # noqa: BLE001
                p.kill()
    except Exception as _e:  # noqa: BLE001
        print("  ⚠️ 清理上一次网关进程失败：%s" % (_e,), flush=True)


def start_gateway_retry(port: int, course: str, gateway: str = "ts",
                        attempts: int = 3, wait: int = 5):
    """⇒ (进程, base, 错误串)。start_gateway 失败且像**瞬时**网络抖动 ⇒ 重试。

    ⭐⭐ 2026-12-06 用户拍板加：run 47652990639 实测 —— 预热时上游 socket hang up，
       网关启动失败 ⇒ 整轮 full 白烧（几十条删不掉的上游会话），而代码一点问题都没有。

    ⚠️ 这是**判据语义改动**：原来「上游抖一下就红」，现在「重试后还不行才红」。
       ⇒ 每一次重试都响亮写进日志**和报告**（纪律3：不许静默）。
    ⚠️ 只对**瞬时**错误重试：gw.log 里没有瞬时标记 ⇒ 立刻失败
       （配置/代码错重试也没用，只会白等 3×300 秒）。
    ⚠️ 每次失败的 gw.log 改名留档（gw.attemptN.log）⇒ 证据不许被下一次覆盖。
    """
    last = (None, "", "")
    for i in range(1, attempts + 1):
        p, base, err = start_gateway(port, course, gateway)
        if not err:
            if i > 1:
                note("网关启动重试 %d 次后成功（第 1 次失败：%s）" % (i - 1, last[2]))
            return p, base, ""
        last = (p, base, err)
        tail = ""
        try:
            with open(os.path.join(OUT, "gw.log"), encoding="utf-8") as f:
                tail = f.read()[-4000:]
        except OSError:
            pass
        transient = any(m in tail for m in TRANSIENT_MARKERS)
        _kill_quietly(p)
        if not transient:
            note("网关启动失败（第 %d 次）：%s；gw.log 里没有瞬时网络标记 ⇒ 不重试"
                 % (i, err))
            return p, base, err
        if i >= attempts:
            note("网关启动连续 %d 次失败（都是瞬时网络抖动）：%s" % (attempts, err))
            return p, base, "%s（已重试 %d 次，均为瞬时网络错误）" % (err, attempts - 1)
        try:
            os.replace(os.path.join(OUT, "gw.log"),
                       os.path.join(OUT, "gw.attempt%d.log" % i))
        except OSError:
            pass
        print("  ⚠️ 网关启动失败（第 %d/%d 次）：%s；判定为瞬时网络抖动，%d 秒后重试"
              % (i, attempts, err, wait), flush=True)
        time.sleep(wait)
    return last


def _jsonl_rows(path: str) -> list:
    rows = []
    if not path or not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    return rows


def log_rows() -> list:
    return _jsonl_rows(os.environ["POLYMAS_LOG_FILE"])


def incoming_rows() -> list:
    """⇒ 网关写的**入站**日志行（含 `tools_names`）。

    ⭐⭐ 2026-12-06 修：工具清单在**入站**日志（requests_in.jsonl）里，
    **不在** requests.jsonl（那条只有 tool_calls 计数）。
    第一版读错文件 ⇒ 每轮都报「⚠️ 配置问题：网关没收到 todowrite」，
    而同一轮 O6 的 question 明明调通了 ⇒ **假警报**（判据自己说错了话）。
    """
    return _jsonl_rows(os.environ.get("POLYMAS_REQLOG_FILE", ""))


# ─────────────────────────── opencode ───────────────────────────

def setup_opencode(base: str, model: str):
    """⇒ 装 opencode（没有就 npm 装）+ 写**隔离**配置。返回 (env, 根目录, 失败原因)。"""
    ver = os.environ.get("CI_OPENCODE_VERSION", "2.4.5")
    root = os.path.join(OUT, "opencode-ws")
    os.makedirs(root, exist_ok=True)
    xdg = os.path.join(OUT, "xdg")
    os.makedirs(os.path.join(xdg, "opencode"), exist_ok=True)
    conf = {
        "$schema": "https://opencode.ai/config.json",
        "model": "polymas/" + model,
        # ⭐ 必须开 todo，否则 opencode 根本不会把 todowrite 给模型 ⇒ 那条判据永远测不到
        "experimental": {"todo": True},
        "providers": {
            "polymas": {
                "name": "polymas CI",
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": base + "/v1", "apiKey": "ci-smoke"},
                "models": {model: {
                    "name": "CI " + model,
                    "limit": {"context": 80000, "input": 80000, "output": 8192},
                    "capabilities": {"tools": True}}},
            }},
    }
    for p in (os.path.join(root, "opencode.json"),
              os.path.join(xdg, "opencode", "opencode.json")):
        with open(p, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=2)

    env = dict(os.environ)
    env["XDG_CONFIG_HOME"] = xdg
    env["XDG_DATA_HOME"] = os.path.join(OUT, "xdg-data")
    env["XDG_STATE_HOME"] = os.path.join(OUT, "xdg-state")
    os.makedirs(env["XDG_DATA_HOME"], exist_ok=True)
    os.makedirs(env["XDG_STATE_HOME"], exist_ok=True)

    if shutil.which("opencode", path=env.get("PATH")) is None:
        try:
            r = subprocess.run(["npm", "i", "-g", "@opencode/cli@" + ver],
                               capture_output=True, text=True, timeout=600, env=env)
        except Exception as e:  # noqa: BLE001
            return None, root, "npm 安装 opencode 抛异常：%s" % str(e)[:200]
        if r.returncode != 0:
            return None, root, "npm 安装 opencode 失败：" + (r.stderr or r.stdout)[-300:]
        try:
            prefix = subprocess.run(["npm", "prefix", "-g"], capture_output=True,
                                    text=True, timeout=60, env=env).stdout.strip()
            env["PATH"] = os.path.join(prefix, "bin") + os.pathsep + env.get("PATH", "")
        except Exception:  # noqa: BLE001
            pass
    if shutil.which("opencode", path=env.get("PATH")) is None:
        return None, root, "装完仍找不到 opencode 可执行文件"
    return env, root, ""


def oc_run(env, ws, model, prompt, timeout=420):
    """⇒ 在 ws 里**真跑一次 opencode**（非交互、工具自动放行）。

    返回 {ok, code, out, err, sec, reqs, rows, why}；
    `rows` = 这段时间网关自己写下的请求行（用来对账「真的打到网关了吗」）。
    """
    os.makedirs(ws, exist_ok=True)
    before = len(log_rows())
    before_in = len(incoming_rows())
    t0 = time.time()
    out = {"ok": False, "code": -1, "out": "", "err": "", "sec": 0.0,
           "reqs": 0, "rows": [], "in_rows": [], "why": ""}
    cmd = ["opencode", "run", "--standalone", "--auto", "--archived",
           "-m", "polymas/" + model, prompt]
    try:
        r = subprocess.run(cmd, cwd=ws, capture_output=True, text=True,
                           timeout=timeout, env=env)
    except Exception as e:  # noqa: BLE001
        out["why"] = "opencode run 抛异常：%s" % str(e)[:200]
        out["sec"] = round(time.time() - t0, 1)
        out["rows"] = log_rows()[before:]
        out["in_rows"] = incoming_rows()[before_in:]
        out["reqs"] = len(out["rows"])
        return out
    out["sec"] = round(time.time() - t0, 1)
    out["code"] = r.returncode
    out["out"] = r.stdout or ""
    out["err"] = (r.stderr or "")[-300:]
    out["rows"] = log_rows()[before:]
    out["in_rows"] = incoming_rows()[before_in:]
    out["reqs"] = len(out["rows"])
    out["ok"] = (r.returncode == 0)
    if not out["ok"]:
        out["why"] = "退出码 %d：%s" % (r.returncode, out["err"])
    elif out["reqs"] < 1:
        out["why"] = "跑完了，但网关一条请求都没收到（没真的打到网关）"
    return out


def run_opencode(base: str, model: str, timeout: int = 600) -> dict:
    """⇒ A9 连通性：装 → 配置 → 让它只回一个词（证明 opencode 真能打到网关）。"""
    res = {"ran": False, "ok": False, "why": "", "stdout_tail": "",
           "requests_delta": 0}
    env, root, why = setup_opencode(base, model)
    if why:
        res["why"] = why
        return res
    ws = os.path.join(root, "ping")
    os.makedirs(ws, exist_ok=True)
    with open(os.path.join(ws, "README.md"), "w", encoding="utf-8") as f:
        f.write("# ci smoke workspace" + chr(10))
    r = oc_run(env, ws, model,
               "请只输出一个词：" + PING_WORD + "，不要调用任何工具，不要解释。",
               timeout=timeout)
    res["ran"] = True
    res["stdout_tail"] = r["out"][-600:]
    res["requests_delta"] = r["reqs"]
    if not r["ok"]:
        res["why"] = r["why"]
        return res
    if PING_WORD not in r["out"]:
        res["why"] = "opencode 输出里没有 " + PING_WORD
        return res
    res["ok"] = True
    return res


# ─────────────────────────── 主流程 ───────────────────────────

def trace_records(since_ts: float, kinds=("answer", "reasoning"),
                  limit_chars: int = 1500) -> list:
    """⇒ 这段时间里上游原文记录（截断，防 artifact 爆）。

    ⭐ 判据打在「用户可见结果」上，但**为什么没达标**要看模型到底说了/想了什么
      ⇒ 2026-12-06 O5（todowrite）红的时候，CI 里没有任何证据可看。
    """
    path = os.path.join(os.environ.get("POLYMAS_TRACE_DIR", ""), "upstream.jsonl")
    out = []
    if not path or not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") not in kinds:
                continue
            if float(r.get("ts") or 0) < since_ts:
                continue
            out.append({"kind": r.get("kind"), "ts": r.get("ts"),
                        "text": (r.get("text") or "")[:limit_chars]})
    return out


def trace_tool_calls(since_ts: float) -> list:
    """⇒ 这段时间里**上游真正发出的工具调用** `[(tool, arguments_json)]`。

    ⭐ 判据打在「模型到底调了什么工具」上，而不是问它「你调了吗」。
    数据源 = 网关自己的 trace（`POLYMAS_TRACE_DIR/upstream.jsonl` 的 answer 记录），
    里面是**上游原文**。协议 v2（2026-12-06）起原文是 `<tool name="…">…</tool>` 标签块，
    不再是 `{"action":"tool_call",…}`。
    """
    path = os.path.join(os.environ.get("POLYMAS_TRACE_DIR", ""), "upstream.jsonl")
    out = []
    if not path or not os.path.exists(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or "<tool" not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") != "answer":
                continue
            if float(r.get("ts") or 0) < since_ts:
                continue
            txt = r.get("text") or ""
            for m in _TAG_OPEN.finditer(txt):
                nm = _TAG_NAME.search(m.group(1) or "")
                if not nm:
                    continue
                name = (nm.group(1) or nm.group(2) or nm.group(3) or "").strip()
                rest = txt[m.end():]
                cm = _TAG_CLOSE.search(rest)
                if not cm:
                    continue
                body = rest[:cm.start()]
                args = {}
                for am in _TAG_ARG.finditer(body):
                    an = _TAG_NAME.search(am.group(1) or "")
                    if not an:
                        continue
                    k = (an.group(1) or an.group(2) or an.group(3) or "").strip()
                    args[k] = am.group(2)
                out.append((name, json.dumps(args, ensure_ascii=False)))
    return out


def pick_judge(codes: list, tested: str) -> str:
    """⇒ 顾问模型：首选 deepseek-v4.1-flash；**不许 glm-5.3**；也不许用被测模型自己。"""
    for c in JUDGE_PREF:
        if c in codes and c != tested and c not in JUDGE_BANNED:
            return c
    for c in codes:
        if c and c != tested and c not in JUDGE_BANNED:
            return c
    return ""


def ask_judge(base: str, course: str, judge: str, qa: list) -> dict:
    """⇒ 让顾问模型给被测回答打分（0-100）+ 一句中文理由。

    ⚠️ 判据纪律③：顾问没跑成 / 输出不是 JSON / 没有数字 score ⇒ **都算失败**，
       不许静默当成「没打分」。
    """
    q = chr(34)
    example = ("{" + q + "score" + q + ": 85, " + q + "reason" + q + ": "
               + q + "不超过60字的中文理由" + q + "}")
    lines = []
    for i, pair in enumerate(qa, 1):
        lines.append("【问题%d】%s" % (i, pair[0]))
        lines.append("【回答%d】%s" % (i, (pair[1] or "(空)").strip()[:1200]))
    prompt = chr(10).join([
        "你是严格的评审。下面是同一个模型对若干问题的回答。",
        "请按「正确性、完整性、是否照做指令、表达是否干净」综合打分，0 到 100 分。",
        "只输出一个 JSON，不要输出任何别的内容，格式如下：",
        example,
        "",
    ] + lines)
    r = chat(base, "polymas/%s/%s" % (course, judge),
             [{"role": "user", "content": prompt}], stream=False, timeout=600)
    out = {"ok": False, "score": None, "reason": "", "why": "",
           "raw": (r["content"] or "")[:300]}
    if not r["ok"] or not r["content"].strip():
        out["why"] = "顾问模型没返回内容（%s）" % (r["error"] or "空答复")
        return out
    txt = r["content"]
    i = txt.find("{")
    j = txt.rfind("}")
    if i < 0 or j <= i:
        out["why"] = "顾问输出里没有 JSON"
        return out
    try:
        d = json.loads(txt[i:j + 1])
    except ValueError:
        out["why"] = "顾问输出的 JSON 解析失败"
        return out
    try:
        sc = float(d.get("score"))
    except (TypeError, ValueError):
        out["why"] = "顾问 JSON 里没有数字 score"
        return out
    out["ok"] = True
    out["score"] = max(0.0, min(100.0, sc))
    out["reason"] = str(d.get("reason") or "")[:80]
    return out


def write_final(code: int, reason: str = "") -> None:
    """⇒ 把**中文的最终评测结果**写进 GitHub Step Summary。

    ⭐ 成功 / 硬门槛没过 / 分数不够 / **早退**（凭证作废、课程池空、网关没起来、
      被 live_guard 拦下）**都**要有一条中文结论 ⇒ 不能只有一行红叉让人自己猜。
    """
    ok = (code == 0)
    why = reason or STATE.get("reason") or ""
    if code == 3 and not why:
        why = "被 live_guard 拦下（没放行 POLYMAS_LIVE=1）"
    auth_dead = (code == 2)
    checks = STATE.get("checks") or []
    score = STATE.get("score")
    total = STATE.get("total")
    min_score = STATE.get("min_score")
    hard = STATE.get("hard_failed") or []

    md = ["## 最终评测结果（中文）", ""]
    if auth_dead:
        md.append("**结论：🔑 凭证已过期 —— 不是代码坏了**")
    else:
        md.append("**结论：%s**" % ("✅ 通过" if ok else "❌ 未通过"))
    md.append("")
    md.append("- 层：**%s**（fast = 每次 push 的机械判据；full = opencode + 顾问）"
              % STATE.get("tier", "?"))
    md.append("- 被测网关：**%s**" % STATE.get("gateway", "?"))
    if score is not None:
        md.append("- 能力分：**%d / %d**（阈值 %d）" % (score, total, min_score))
    if STATE.get("course"):
        md.append("- 课程：**%s**（已排除 %s）" % (STATE["course"], BANNED_COURSE))
    if STATE.get("model"):
        md.append("- 模型：**%s**" % STATE["model"])
    if STATE.get("oc_total"):
        md.append("- **opencode 能力：%d / %d**（阈值 %s）"
                  % (STATE.get("oc_points") or 0, STATE["oc_total"], STATE.get("min_oc")))
    if STATE.get("judge_total"):
        j = STATE.get("judge") or {}
        md.append("- 顾问评分：**%d / %d**（阈值 %s；顾问模型：%s，给分 %s/100）"
                  % (STATE.get("judge_points") or 0, STATE["judge_total"],
                     STATE.get("min_judge"), j.get("model", "?"),
                     ("%.0f" % j["score"]) if j.get("score") is not None else "无"))
        if j.get("reason"):
            md.append("  - 顾问理由：%s" % j["reason"])
    if hard:
        md.append("- 硬门槛没过：%s" % "、".join(hard))
    if why:
        md.append("- 原因：%s" % why.replace(chr(10), " "))
    if checks:
        md += ["", "| 判据 | 结果 | 权重 | 细节 |", "|---|---|---|---|"]
        for c in checks:
            md.append("| %s | %s | %d | %s |" % (c["name"], "✅" if c["ok"] else "❌",
                                                c["weight"], c["detail"].replace("|", "/")))
    if NOTES:
        md.append("")
        for n in NOTES:
            md.append("> ⚠️ " + n)
    text = chr(10).join(md) + chr(10)

    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)
    print()
    print(text, flush=True)
    if not ok and os.environ.get("GITHUB_ACTIONS") == "true":
        if auth_dead:
            print("::error title=🔑 凭证已过期（不是代码坏了）::%s"
                  % (why or "在开发机上跑 tools/ci_set_secrets.sh 重新推 secret"),
                  flush=True)
        else:
            print("::error title=上游冒烟未通过::%s"
                  % (why or "详见 Summary 的中文评测结果"), flush=True)


def run_matrix(base: str, course: str, codes: list, only: list) -> list:
    """⇒ 模型支持矩阵：每个模型跑 A1（非流式正文）+ A4（工具调用）。

    ⭐ **只报告、不设门槛、不分支**（我们没有 per-model 开关，模型由用户显式指定）——
      这张表的用途是「哪些模型别拿去做 agent 轮」。
      2026-12-06 动机：CI 只测 kimi-k3.1-pro，而课程池里有 6 个 Doubao 变体
      （openclaw-zero-token 实测 doubao-web ❌ 不理解工具提示词）。
    """
    tools = load_tools()
    todo = [c for c in codes if c] if not only else [c for c in only if c in codes]
    rows = []
    for m in todo:
        mf = "polymas/%s/%s" % (course, m)
        r1 = chat(base, mf,
                  [{"role": "user", "content": "用一句话说明什么是二分查找。"}],
                  stream=False, timeout=300)
        a1 = (r1["ok"] and r1["status"] == 200
              and len(r1["content"].strip()) >= 20 and r1["finish"] == "stop")
        r4 = chat(base, mf,
                  [{"role": "user",
                    "content": "请用 read 工具读取当前目录下的 README.md，然后告诉我它的第一行是什么。"}],
                  tools=tools, stream=True, timeout=300)
        a4 = TOOL_NAME_WANT in r4["tool_names"]
        rows.append({"model": m, "a1_ok": bool(a1), "a1_len": len(r1["content"]),
                     "a1_finish": r1["finish"], "a1_err": r1["error"][:80],
                     "a4_ok": bool(a4), "a4_tools": r4["tool_names"],
                     "a4_finish": r4["finish"], "sec": round(r1["sec"] + r4["sec"], 1)})
        print("  %s %-26s A1=%s(%d字/%s) A4=%s(tools=%r) %.1fs"
              % ("✅" if (a1 and a4) else "⚠️ ", m, "OK" if a1 else "FAIL",
                 len(r1["content"]), r1["finish"], "OK" if a4 else "FAIL",
                 r4["tool_names"], r1["sec"] + r4["sec"]), flush=True)
    with open(os.path.join(OUT, "matrix.json"), "w", encoding="utf-8") as f:
        json.dump({"course": course, "rows": rows}, f, ensure_ascii=False, indent=2)
    md = ["### 模型支持矩阵（%s）" % course, "",
          "| 模型 | A1 非流式 | A4 工具调用 | 用时 |", "|---|---|---|---|"]
    for r in rows:
        md.append("| %s | %s（%d 字 / %s） | %s（%s） | %.1fs |" % (
            r["model"], "✅" if r["a1_ok"] else "❌", r["a1_len"], r["a1_finish"],
            "✅" if r["a4_ok"] else "❌", ",".join(r["a4_tools"]) or "(无)", r["sec"]))
    with open(os.path.join(OUT, "matrix.md"), "w", encoding="utf-8") as f:
        f.write(chr(10).join(md) + chr(10))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("CI_SMOKE_PORT", "8403")))
    ap.add_argument("--course", default=os.environ.get("CI_SMOKE_COURSE", ""))
    ap.add_argument("--model", default=os.environ.get("CI_SMOKE_MODEL", WANT_MODEL))
    # ⭐⭐ tier：fast = 每次 push 都跑的**真上游**冒烟（只验机械判据，5 条会话，~5 分钟）；
    #          full = opencode 6 个真任务 + 顾问评分（几十条会话，~40 分钟）⇒ cron / 手动。
    ap.add_argument("--tier", choices=["fast", "full"],
                    default=os.environ.get("CI_SMOKE_TIER", "full"))
    ap.add_argument("--min-score", type=int,
                    default=(int(os.environ["CI_SMOKE_MIN_SCORE"])
                             if os.environ.get("CI_SMOKE_MIN_SCORE") else None))
    ap.add_argument("--skip-opencode", action="store_true")
    ap.add_argument("--skip-judge", action="store_true",
                    help="跳过顾问模型评分（判据变异测试用）")
    ap.add_argument("--min-oc", type=int,
                    default=int(os.environ.get("CI_SMOKE_MIN_OC", "60")),
                    help="opencode 能力层的及格线（满分 100）")
    ap.add_argument("--oc-timeout", type=int, default=300,
                    help="单个 opencode 任务的超时秒数")
    ap.add_argument("--min-judge", type=int,
                    default=int(os.environ.get("CI_SMOKE_MIN_JUDGE", str(JUDGE_MIN))))
    # ⭐ 被测对象：ts = src/main.ts（生产在跑的那份）。2026-12-06 起只有这一条路。
    ap.add_argument("--gateway", choices=["ts"],
                    default=os.environ.get("CI_SMOKE_GATEWAY", "ts"))
    ap.add_argument("--matrix", action="store_true",
                    help="模型支持矩阵：每个模型跑 A1 + A4，只报告不设门槛")
    ap.add_argument("--matrix-models", default="",
                    help="只跑这些模型（逗号分隔）；留空 = 该课全部模型")
    ap.add_argument("--base-url", default=os.environ.get("CI_SMOKE_BASE_URL", ""),
                    help="判据变异测试用：直接打一个已有的 OpenAI 兼容端点，不起网关")
    args = ap.parse_args()

    tier = args.tier
    if args.min_score is None:
        # ⭐ 期望值硬编码：fast 层满分 90（A1 15+A2 15+A3 10+A4 20+A5 5+A6 15+A7 5+A8 5）
        args.min_score = 70 if tier == "fast" else 60
    STATE["tier"] = tier
    STATE["gateway"] = args.gateway

    require_live("http://127.0.0.1:%d" % args.port, "CI 上游冒烟 + 能力评分（tier=%s）" % tier)

    if args.base_url:
        base = args.base_url.rstrip("/")
        proc = None
        course = args.course or "(外部网关)"
        model = args.model
        seen, codes = [], []
        print("[1][2] 用外部端点（判据变异测试）：%s 课程=%s 模型=%s"
              % (base, course, model), flush=True)
    else:
        print("[1] 选课 / 选模型（只读目录接口）", flush=True)
        course, model, seen, codes = discover(args.course, args.model)
        print("  课程池：%r" % (seen,), flush=True)
        print("  ✅ 选中课程：%s（默认 %s；已排除 %s）"
              % (course, DEFAULT_COURSE, BANNED_COURSE), flush=True)
        print("  ✅ 选中模型：%s" % model, flush=True)

        print("[2] 起隔离网关（gateway=%s）" % args.gateway, flush=True)
        proc, base, err = start_gateway_retry(args.port, course, args.gateway)
        if err:
            tail = ""
            try:
                with open(os.path.join(OUT, "gw.log"), encoding="utf-8") as f:
                    tail = f.read()[-1500:]
            except OSError:
                pass
            print("❌ " + err + chr(10) + tail, flush=True)
            STATE["reason"] = err
            return 1
        print("  ✅ 网关已起：%s（课程=%s）" % (base, course), flush=True)

    STATE["course"] = course
    STATE["model"] = model

    if args.matrix:
        if not codes:
            STATE["reason"] = "模型矩阵需要课程模型清单（--base-url 模式下拿不到）"
            return 1
        print("[3] 模型支持矩阵（只报告，不设门槛）", flush=True)
        try:
            rows = run_matrix(base, course, codes,
                              [x for x in args.matrix_models.split(",") if x])
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=15)
                except Exception:  # noqa: BLE001
                    try:
                        proc.kill()
                    except Exception:  # noqa: BLE001
                        pass
        bad = [r["model"] for r in rows if not (r["a1_ok"] and r["a4_ok"])]
        if bad:
            note("以下模型不支持（别拿去做 agent 轮）：%s" % ",".join(bad))
        STATE["reason"] = "模型支持矩阵已出报告（%d 个模型，%d 个不支持）" % (len(rows), len(bad))
        return 0

    checks = []

    def add(name, weight, ok, detail, hard=False, group="mech", points=None):
        pts = (weight if ok else 0) if points is None else int(points)
        checks.append({"name": name, "weight": weight, "ok": bool(ok),
                       "hard": bool(hard), "detail": detail,
                       "group": group, "points": pts})
        print("  %s %-28s %2d/%2d分  %s" % ("✅" if ok else "❌", name, pts,
                                             weight, detail), flush=True)

    try:
        model_full = "polymas/%s/%s" % (course, model)

        print("[3] 能力判据", flush=True)
        # A1 非流式纯文本答复（硬）
        r1 = chat(base, model_full,
                  [{"role": "user", "content": "用一句话说明什么是二分查找。"}],
                  stream=False)
        ok1 = (r1["ok"] and r1["status"] == 200 and len(r1["content"].strip()) >= 20
               and r1["finish"] == "stop" and SHELL_MARK not in r1["content"])
        add("A1 非流式拿到正文", 15, ok1,
            "status=%s 字数=%d finish=%s err=%s"
            % (r1["status"], len(r1["content"]), r1["finish"], r1["error"][:80]),
            hard=True)

        # A2 流式（硬）
        r2 = chat(base, model_full,
                  [{"role": "user", "content": "用一句话说明什么是哈希表。"}],
                  stream=True)
        ok2 = (r2["ok"] and r2["status"] == 200 and r2["content"].strip()
               and r2["done"] and r2["finish"] == "stop")
        add("A2 流式拿到正文", 15, ok2,
            "status=%s 字数=%d done=%s finish=%s 首字=%ss"
            % (r2["status"], len(r2["content"]), r2["done"], r2["finish"],
               r2["first_byte_sec"]), hard=True)

        # A3 指令遵循
        r3 = chat(base, model_full,
                  [{"role": "user",
                    "content": "请只回复三个字：已完成。不要输出别的任何内容。"}],
                  stream=False)
        ok3 = ("已完成" in r3["content"] and len(r3["content"].strip()) <= 40)
        add("A3 指令遵循", 10, ok3,
            "字数=%d 内容=%r" % (len(r3["content"].strip()), r3["content"].strip()[:40]))

        # A4 工具调用
        tools = load_tools()
        msgs4 = [{"role": "user",
                  "content": "请用 read 工具读取当前目录下的 README.md，然后告诉我它的第一行是什么。"}]
        r4 = chat(base, model_full, msgs4, tools=tools, stream=True)
        ok4 = TOOL_NAME_WANT in r4["tool_names"]
        add("A4 发出工具调用", 20, ok4,
            "tool_names=%r 字数=%d finish=%s"
            % (r4["tool_names"], len(r4["content"]), r4["finish"]))

        # A5 工具参数完整
        raw_args = r4["tool_args"].get(TOOL_NAME_WANT, "")
        ok5 = False
        detail5 = "没有 read 的参数"
        if raw_args:
            try:
                parsed = json.loads(raw_args)
                keys = list(parsed.keys()) if isinstance(parsed, dict) else []
                ok5 = any(k in keys for k in ARG_KEYS_WANT)
                detail5 = "keys=%r" % (keys,)
            except ValueError:
                detail5 = "参数不是合法 JSON：%r" % raw_args[:80]
        add("A5 工具参数完整", 5, ok5, detail5)

        # A6 agent 第二轮（把工具结果回灌）
        ok6 = False
        ans6 = ""
        detail6 = "前置 A4 没发出工具调用 ⇒ 这一轮没法测"
        if ok4:
            call_name = r4["tool_names"][0]
            call_args = r4["tool_args"].get(call_name, "{}")
            msgs6 = list(msgs4) + [
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call_1", "type": "function",
                     "function": {"name": call_name, "arguments": call_args}}]},
                {"role": "tool", "tool_call_id": "call_1",
                 "content": "1: # polymas-openai"},
                {"role": "user",
                 "content": "根据上面的工具输出，直接告诉我第一行内容。"}]
            r6 = chat(base, model_full, msgs6, tools=tools, stream=True)
            ok6 = (r6["ok"] and r6["content"].strip()
                   and SHELL_MARK not in r6["content"] and r6["finish"] == "stop")
            detail6 = "字数=%d finish=%s 内容=%r" % (
                len(r6["content"]), r6["finish"], r6["content"].strip()[:60])
            ans6 = r6["content"]
        add("A6 agent 二轮收尾", 15, ok6, detail6)

        # A7 无协议泄漏（跨所有答复）
        blobs = [r1["content"], r2["content"], r3["content"]]
        leak = [b for b in blobs if SHELL_MARK in b]
        add("A7 无协议外壳泄漏", 5, not leak,
            "泄漏条数=%d" % len(leak))

        # A8 首字延迟
        fb = r2["first_byte_sec"]
        ok8 = (fb is not None and fb < 60)
        add("A8 首字 < 60s", 5, ok8, "首字=%s 总时长=%ss" % (fb, r2["sec"]))

        # ⭐ do_oc：只有 full 层才真跑 opencode（fast 层只验机械判据）
        do_oc = (tier == "full" and not args.skip_opencode
                 and os.environ.get("CI_SKIP_OPENCODE") != "1")
        if tier != "full":
            note("tier=fast ⇒ 不跑 opencode（A9 / O1-O8）与顾问评分；只验机械判据")
        elif not do_oc:
            add("A9 真跑 opencode", 10, False, "被显式跳过（--skip-opencode）")
            note("opencode 被显式跳过")
        else:
            oc = run_opencode(base, model)
            add("A9 真跑 opencode", 10, oc["ok"],
                ("跑通：收到 %s，网关新增 %d 条请求" % (PING_WORD, oc["requests_delta"]))
                if oc["ok"] else ("没跑成：" + (oc["why"] or "未知")))
            if not oc["ok"]:
                note("opencode 没跑成：%s" % (oc["why"] or "未知"))
                if oc.get("stdout_tail"):
                    print("     opencode 输出尾部：" + oc["stdout_tail"][-300:], flush=True)

        # ⭐⭐⭐ opencode 能力层（**主指标**：在真 opencode 里完成真实任务）
        oc_skip = not do_oc
        oc_env = oc_root = None
        oc_why = "被显式跳过（--skip-opencode）" if (oc_skip and tier == "full") else ""
        if not oc_skip:
            oc_env, oc_root, oc_why = setup_opencode(base, model)
        # ⭐ fast 层直接不给任务（不是记 0 分）⇒ oc_total=0 ⇒ 不会被 oc 阈值误判成红
        oc_tasks = OC_TASKS if do_oc else []
        oc_results = {}
        oc_all_rows = []
        oc_total_sec = 0.0
        oc_tools_all = set()
        oc_tools_by_task = {}
        for t in oc_tasks:
            if oc_why:
                add("%s %s" % (t["id"], t["name"]), t["weight"], False, oc_why,
                    group="oc")
                continue
            ws = os.path.join(oc_root, t["id"])
            shutil.rmtree(ws, ignore_errors=True)
            os.makedirs(ws, exist_ok=True)
            for fn, content in (t.get("files") or {}).items():
                with open(os.path.join(ws, fn), "w", encoding="utf-8") as f:
                    f.write(content)
            t_start = time.time() - 1.0
            r = oc_run(oc_env, ws, model, t["prompt"], timeout=args.oc_timeout)
            calls = trace_tool_calls(t_start)
            # ⭐ 证据落盘：这一轮模型的上游原文（answer/reasoning，截断）
            ev = trace_records(t_start)
            if ev:
                with open(os.path.join(OUT, "oc_evidence.jsonl"), "a",
                          encoding="utf-8") as f:
                    for rec in ev:
                        f.write(json.dumps(dict(rec, task=t["id"]),
                                           ensure_ascii=False) + "\n")
            tools_used = [c[0] for c in calls]
            oc_tools_all.update(tools_used)
            oc_tools_by_task[t["id"]] = tools_used
            oc_results[t["id"]] = r
            oc_all_rows.extend(r["rows"])
            oc_total_sec += r["sec"]
            ok = r["ok"]
            # ⭐ 网关自己记的 tools_names（**入站**日志 requests_in.jsonl）
            #   ⇒ 能区分「模型不会用」和「工具压根没给模型」
            in_rows = r.get("in_rows") or []
            declared = set()
            for row in in_rows:
                for n in (row.get("tools_names") or []):
                    declared.add(str(n))
            detail = "退出码=%s 轮数=%d 用时=%.1fs；工具=%s；模型拿到的工具=%s" % (
                r["code"], r["reqs"], r["sec"],
                ",".join(sorted(set(tools_used))) or "(无)",
                ",".join(sorted(declared)) or "(空)")
            if not r["ok"]:
                detail += "；" + (r["why"] or "")
            if t.get("want_tool"):
                # ⭐ 工具行为判据：**只看模型有没有真的调那个工具**（trace 里的上游原文），
                #   不看 opencode 退出码 —— 非交互环境里 question 可能拿不到回答而报错，
                #   但「它想到了要问用户」才是我们要测的能力。
                hit = t["want_tool"] in tools_used
                ok = hit
                detail += "；%s %s调用" % (t["want_tool"], "有" if hit else "没有")
                if not in_rows:
                    # ⭐ 入站日志一条都没有 ⇒ **判定不了**（不许说成「配置问题」）
                    detail += "；⚠️ 入站日志没有记录 ⇒ 无法自证模型拿到了哪些工具"
                    note("%s 入站日志缺记录：判不出「工具没给」还是「模型没调」" % t["id"])
                elif t["want_tool"] not in declared:
                    # ⭐⭐ 配置问题，不是模型能力问题：模型根本没拿到这个工具
                    detail += ("；⚠️ 配置问题：网关收到的工具清单里没有 %s"
                              "（实际：%s）⇒ 模型不可能调它" % (
                                  t["want_tool"], ",".join(sorted(declared)) or "(空)"))
                    note("%s 配置问题：opencode 没把 %s 传给网关（实际工具：%s）"
                         % (t["id"], t["want_tool"],
                            ",".join(sorted(declared)) or "(空)"))
            else:
                if ok and t.get("want_out"):
                    hit = t["want_out"] in r["out"]
                    ok = hit
                    detail += "；输出%s %s" % ("含" if hit else "不含", t["want_out"])
                if ok and t.get("want_file"):
                    fn, want = t["want_file"]
                    try:
                        with open(os.path.join(ws, fn), encoding="utf-8") as f:
                            body = f.read()
                    except OSError:
                        body = ""
                    hit = want in body
                    ok = hit
                    detail += "；%s %s %s" % (fn, "含" if hit else "不含", want)
            add("%s %s" % (t["id"], t["name"]), t["weight"], ok, detail, group="oc")
        if not do_oc:
            pass
        elif oc_why:
            add("O7 工具谱覆盖", OC_TOOLSET_WEIGHT, False, oc_why, group="oc")
            add("O8 稳定与效率", OC_STABILITY_WEIGHT, False, oc_why, group="oc")
        else:
            kinds = sorted(oc_tools_all & set(OC_TOOL_MENUS))
            ok7 = len(kinds) >= OC_TOOL_MIN_KINDS
            add("O7 工具谱覆盖", OC_TOOLSET_WEIGHT, ok7,
                "用到 %d 种（期望 ≥%d）：%s；全部工具=%s"
                % (len(kinds), OC_TOOL_MIN_KINDS, ",".join(kinds) or "(无)",
                   ",".join(sorted(oc_tools_all)) or "(无)"), group="oc")
            # ⭐ 499 = 下游（opencode）主动断开（BrokenPipe），**不是网关的错** ⇒ 不算失败，
            #   但条数要写进报告（纪律③：不许静默）。2026-12-06 full 实测：2 条 499
            #   都是 in=32/34、agent=0 的小探针请求，opencode 自己掐的。
            gone = [r for r in oc_all_rows if str(r.get("status")) == "499"]
            bad_status = [r for r in oc_all_rows
                          if r.get("status") and int(r.get("status")) != 200
                          and str(r.get("status")) != "499"]
            reqs_list = [r["reqs"] for r in oc_results.values()] or [0]
            max_reqs = max(reqs_list)
            min_reqs = min(reqs_list)
            # ⭐ 必须**每个任务都真的打到网关**（min_reqs ≥ 1）——
            #   2026-12-05 桩跑实测：opencode 一次都没打过来时，原判据反而给满分（假绿）。
            ok5 = ((not bad_status) and min_reqs >= 1 and max_reqs <= 8
                   and oc_total_sec < 900)
            add("O8 稳定与效率", OC_STABILITY_WEIGHT, ok5,
                "失败请求 %d 条（另有 %d 条 499 客户端主动断开，不算失败）；"
                "每任务轮数 %d~%d；opencode 总用时 %.1fs"
                % (len(bad_status), len(gone), min_reqs, max_reqs, oc_total_sec),
                group="oc")

        # ⭐⭐ J 顾问模型评分（评的是 **opencode 任务的产出**，不是普通问答）
        judge_used = ""
        qa = []
        for t in OC_TASKS:
            r = oc_results.get(t["id"])
            if r:
                used = ",".join(sorted(set(oc_tools_by_task.get(t["id"], [])))) or "(无)"
                qa.append((t["prompt"],
                           "（本任务用到的工具：%s）" % used
                           + chr(10) + (r["out"] or "")[-700:]))
        if not qa:
            qa = [("用一句话说明什么是二分查找。", r1["content"]),
                  ("请只回复三个字：已完成。", r3["content"])]
            note("opencode 任务没跑成 ⇒ 顾问改评普通问答")
        if tier != "full":
            pass
        elif args.skip_judge:
            add("J 顾问模型评分", JUDGE_WEIGHT, False, "被显式跳过（--skip-judge）",
                hard=True, group="judge", points=0)
            note("顾问模型评分被显式跳过")
        else:
            judge = pick_judge(codes, model)
            if not judge:
                add("J 顾问模型评分", JUDGE_WEIGHT, False,
                    "该课没有能当顾问的其它模型（被测=%s）" % model,
                    hard=True, group="judge", points=0)
            else:
                judge_used = judge
                jr = ask_judge(base, course, judge, qa)
                if not jr["ok"]:
                    add("J 顾问模型评分", JUDGE_WEIGHT, False,
                        "顾问=%s 没跑成：%s" % (judge, jr["why"]),
                        hard=True, group="judge", points=0)
                else:
                    pts = int(round(jr["score"] / 100.0 * JUDGE_WEIGHT))
                    STATE["judge"] = {"model": judge, "score": jr["score"],
                                      "points": pts, "reason": jr["reason"]}
                    add("J 顾问模型评分", JUDGE_WEIGHT, pts >= args.min_judge,
                        "顾问=%s 打分=%.0f/100 ⇒ %d/%d 分；理由：%s"
                        % (judge, jr["score"], pts, JUDGE_WEIGHT, jr["reason"]),
                        group="judge", points=pts)

        # ⭐ 硬门槛：网关自己写的日志对账（课程 / 模型）
        #   允许的模型 = 被测模型 **+ 顾问模型**（顾问那一调用本来就该是另一个模型）
        allowed = {model}
        if judge_used:
            allowed.add(judge_used)
        rows = [r for r in log_rows() if r.get("status")]
        bad_course = [r for r in rows if str(r.get("course") or "") != course]
        bad_model = [r for r in rows if str(r.get("upstream") or "") not in allowed]
        ok_log = bool(rows) and not bad_course and not bad_model
        seen_models = sorted({str(r.get("upstream") or "") for r in rows})
        add("H 日志对账（课/模型）", 0, ok_log,
            "共 %d 条；课程不符 %d 条；模型不符 %d 条（出现的模型：%s）"
            % (len(rows), len(bad_course), len(bad_model), ",".join(seen_models)),
            hard=True)
        if not ok_log:
            if not rows:
                note("网关日志一条都没有（要么根本没打到网关，要么日志没落盘）")
            else:
                note("网关日志里出现了不是 %s/%s 的请求" % (course, model))
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=15)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass

    mech = [c for c in checks if c.get("group") not in ("judge", "oc")]
    jrows = [c for c in checks if c.get("group") == "judge"]
    ocrows = [c for c in checks if c.get("group") == "oc"]
    score = sum(c.get("points", 0) for c in mech)
    total = sum(c["weight"] for c in mech)
    judge_points = sum(c.get("points", 0) for c in jrows)
    judge_total = sum(c["weight"] for c in jrows)
    oc_points = sum(c.get("points", 0) for c in ocrows)
    oc_total = sum(c["weight"] for c in ocrows)
    hard_bad = [c["name"] for c in checks if c["hard"] and not c["ok"]]
    print()
    print("=== 机械判据：%d / %d（阈值 %d）===" % (score, total, args.min_score),
          flush=True)
    if oc_total:
        print("=== opencode 能力：%d / %d（阈值 %d）==="
              % (oc_points, oc_total, args.min_oc), flush=True)
    if judge_total:
        print("=== 顾问评分：%d / %d（阈值 %d，顾问模型=%s）==="
              % (judge_points, judge_total, args.min_judge,
                 (STATE.get("judge") or {}).get("model", "?")), flush=True)
    for c in checks:
        print("  %s %-28s %2d/%2d分  %s" % ("✅" if c["ok"] else "❌", c["name"],
                                             c.get("points", 0), c["weight"], c["detail"]))
    for n in NOTES:
        print("  ⚠️ " + n)

    STATE["checks"] = checks
    STATE["score"] = score
    STATE["total"] = total
    STATE["min_score"] = args.min_score
    STATE["hard_failed"] = hard_bad
    STATE["oc_points"] = oc_points
    STATE["oc_total"] = oc_total
    STATE["min_oc"] = args.min_oc
    STATE["judge_points"] = judge_points
    STATE["judge_total"] = judge_total
    STATE["min_judge"] = args.min_judge

    report = {"tier": tier, "gateway": args.gateway, "auth_ok": True,
              "course": course, "model": model, "score": score, "total": total,
              "min_score": args.min_score, "checks": checks, "notes": NOTES,
              "oc_points": oc_points, "oc_total": oc_total, "min_oc": args.min_oc,
              "judge_points": judge_points, "judge_total": judge_total,
              "min_judge": args.min_judge, "judge": STATE.get("judge"),
              "hard_failed": hard_bad, "courses_seen": seen, "codes_seen": codes,
              "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    md = ["### 上游冒烟 + 能力评分：%d / %d（阈值 %d）" % (score, total, args.min_score),
          "",
          "- 课程：**%s**（已排除 %s）" % (course, BANNED_COURSE),
          "- 模型：**%s**" % model,
          "", "| 判据 | 结果 | 权重 | 细节 |", "|---|---|---|---|"]
    for c in checks:
        md.append("| %s | %s | %d | %s |" % (c["name"], "✅" if c["ok"] else "❌",
                                            c["weight"], c["detail"].replace("|", "/")))
    for n in NOTES:
        md.append("")
        md.append("> ⚠️ " + n)
    with open(os.path.join(OUT, "report.md"), "w", encoding="utf-8") as f:
        f.write(chr(10).join(md) + chr(10))

    if hard_bad:
        print("❌ 硬门槛没过：%s" % ", ".join(hard_bad))
        return 1
    if score < args.min_score:
        print("❌ 机械判据 %d 低于阈值 %d" % (score, args.min_score))
        return 1
    if oc_total and oc_points < args.min_oc:
        print("❌ opencode 能力 %d 低于阈值 %d" % (oc_points, args.min_oc))
        return 1
    if judge_total and judge_points < args.min_judge:
        print("❌ 顾问评分 %d 低于阈值 %d" % (judge_points, args.min_judge))
        return 1
    print("✅ 冒烟通过")
    return 0


if __name__ == "__main__":
    _code = 1
    _reason = ""
    try:
        _code = main()
    except AuthExpired as _e:
        # ⭐ 退出码 2 = 凭证过期（**不是代码坏了**）⇒ Summary / annotation 都单独标注
        _reason = str(_e)
        _code = 2
        print("🔑 " + _reason, flush=True)
    except SystemExit as _e:
        if isinstance(_e.code, int):
            _code = _e.code
        else:
            _reason = str(_e.code)
            _code = 1
    except Exception as _e:  # noqa: BLE001
        _reason = "%s: %s" % (type(_e).__name__, str(_e)[:300])
        _code = 1
    write_final(_code, _reason)
    sys.exit(_code)
