# polymas-openai

把 **上游平台 / Polymas「AI 课程中心」**里每门课自己的 **AI 学伴（AI 课代表）**
包装成一个 **OpenAI 兼容接口**——用法跟同族的 [`aixueban-openai`](../aixueban-openai)
一模一样，但**不需要浏览器、不需要图形验证码、不需要登录流程**。

> 这是一份 **Python 参考实现**。它的作用是**把实测出来的上游契约固化下来**，
> 让 Rust 生产版照着抄不会有偏差。设计细节见 [`docs/设计.md`](docs/设计.md)。

---

## 它能干嘛

你的账号在 AI 教学中心里有 **9 门课**，分**三套平台**——网关把能用的都罩住了：

| 课程 | 类型 | 身份 | 状态 |
|---|---|---|---|
| 26-27-1思想道德与法治 | `hikeAiCourse` | 小德 `c6GT2xVH24` | ✅ |
| 国家安全教育 | `hikeAiCourse` | 安安 `Sdb4PJAP0P` | ✅ |
| 网络空间安全导论 | `hikeAiCourse` | `YGDPffRC7I` | ✅ |
| 职业生涯规划 | `hikeAiCourse` | 职引 `cPep9ShDK5` | ✅ |
| **程序设计基础** | `mapCourse` | `mapUid=2039169827987841024` | ✅ **能写代码** |
| **高等数学I(理)** | `mapCourse` | `mapUid=2094326312302137344` | ✅ |
| 形势与政策-2026-2027-1 | `spocCourse` | 翻转课 | ❌ 见下 |
| 26-27（1）思想道德与法治 | `spocCourse` | 翻转课 | ❌ 见下 |
| 军事理论 | `spocCourse` | 翻转课 | ❌ 见下 |

这些学伴**真的读过这门课的知识库**（实测问「这门课主要讲什么？」，
答的是课程定位、学分学时、章节大纲，不是泛泛而谈）：

- 国家安全教育 ⇒「考核方式为考查，平时成绩 30%（考勤 10% + 课堂表现 10% + 平台作业 10%）+ 期末随堂课程论文 70%」
- 高等数学I(理) ⇒「课程代码 GE1031，72 学时 4 学分；课堂表现 10% + 课堂测试 10% + 课后作业 20% + 期末考试 60%」
- 程序设计基础 ⇒「围绕 C 语言：基础语法 → 选择/循环结构 → 数组 → 函数 → 预处理/结构体/文件操作 → 学生信息管理系统综合实例」

⚠️ **翻转课那 3 门暂不可用**（实测，不是猜的）：
它们的 AI 在**上游平台主站**（`wenda.upstream.example.com`）那侧，polymas 云端
明确回「助手不存在」；而主站那侧的 `aiAbutment/…/findRepresentative`
本账号实测返回**空数组**（这 3 门课没配 AI 助教），
且那个接口的 `jt-cas` 是**一次性票据**（用一次就 401）。
⇒ 网关会明确告诉你「暂不可用」，而不是含糊地说「没有 AI 学伴」。

接上以后，任何支持 `/v1/chat/completions` 的客户端
（opencode、Cursor、Cherry Studio、Open WebUI…）都能问它们。

⭐⭐⭐ **而且现在能当 agent 用**（2026-12-01 晚新增）：
客户端传 `tools` ⇒ 网关把工具清单塞进提示词 ⇒ 上游吐协议 JSON
⇒ 网关翻成**标准 `tool_calls`** ⇒ 客户端自己执行工具再回灌 ⇒ **循环成立**。
（上游不支持原生 `tool_calls` ⇒ 这条路是「提示词逼 JSON」那一套，详见下面 §agent 能力。）
不传 `tools` 的老客户端**行为逐字节不变**。

---

## ⭐ 三个「比爱学伴强」的地方

### 1. 思考过程是**真的**（`reasoning_content`）

上游 SSE 有一条 `REASONING` 事件，载的是**模型真实的推理链**，不是提示词回显。
网关把它透出成 OpenAI 兼容的 `reasoning_content`（DeepSeek / OpenRouter 约定）：

- 非流式：`choices[0].message.reasoning_content`
- 流式：`choices[0].delta.reasoning_content`（**逐段实时**，不用等答案出来）

实测（问「17 个气球送 3 又买 2」）：

```
我们需要回答中文。需要优先参考给的参考资料……先抓核心：17 - 3 + 2 = 16。
步骤：原有17，送出3，剩14；又买2，变16。答案16个。需要遵循输出格式，Markdown，LaTeX。
```

### 2. 上游模型**可以切**（10 个）

`GET /v1/models` 会列出全部：

| modelCode | 默认 | 思考强度档位 |
|---|---|---|
| `deepseek-v4.1-flash` | ✅ | minimal / low / medium / high / max |
| `glm-5.3` | | none / minimal / low / medium / high / xhigh / max |
| `qwen3.8-max` | | — |
| `qwen3.8-flash` | | high / max |
| `Doubao-Seed-2.1-pro` | | minimal / low / medium / high |
| `Doubao-Seed-2.0-mini` | | — |
| `doubao-seed-evolving` | | minimal / low / medium / high |
| `Doubao-Seed-2.1-turbo` | | minimal / low / medium / high |
| `glm-5.3-flash` | | minimal / low / medium / high / max |
| `qwen3.7-max` | | — |

`model` 字段直接带：

```bash
-d '{"model":"polymas/国家安全教育/glm-5.3", "messages":[...]}'
```

⚠️ 不同模型的推理风格差别很大：同一个问题，`glm-5.3` 出 **1568 字英文**推理链（9.2s），
`deepseek-v4.1-flash` 出 229 字中文（17.6s）。
⚠️ **图谱课有两条路**：课程问答路（Dify，`taskName` 固定 ⇒ 换不了模型，**但查课程知识库**）与 **AI 学伴路**（请求体带 `model` ⇒ **能切 `kg-kimi`/`kg-doubao`/`kg-tongyi`/`kg-wenxin`/`kg-deepseek`/`kg-damingbai`/`kg-bot`**，但**不查课程知识库**）。
   ⚠️ 平台只认 7 个**特定字符串**，传别的**不报错但静默降级**成通用模型 ⇒ 用「你是哪个模型」自查命中，别看 200 就以为用上了。
⇒ 写法：`polymas/高等数学I(理)/kg-kimi`（或扁平别名 `math-kimi` / `cs-kimi`）；**不指定模型时行为不变**（仍走查课程库那条）。
⇒ ⭐ 每轮都是**独立会话**（实测隔离有效 ⇒ 同门课多项目并行不串上下文），代价是**没有多轮记忆**；
  ⚠️ 平台**不告诉你 `KIMI` 是第几代**（标签无版本、接口无列表、响应无标识）⇒ 想换更新的代只能找平台。

### 3. ⭐ **图谱课真的能写代码**（而且带课程风格）

「程序设计基础」是 **C 语言**课（NN1021），但它的 AI **能写 Python**，
而且 C 代码明显用了课程教的**指针双端比较**：

```python
def is_palindrome(s: str) -> bool:
    s = s.strip().lower()
    return s == s[::-1]
```

```c
// 根据本课程讲解的内容，可通过指针和数组结合的方式来判断字符串是否为回文
int isPalindrome(const char *str) {
    const char *left = str, *right = str;
    while (*right) right++;
    right--;
    while (left < right) {
        if (*left != *right) return 0;
        left++; right--;
    }
    return 1;
}
```

⇒ **「用程序设计课当编码能力底座」这条路是成立的**：
图谱课 = 课程知识库 RAG（**懂你的课、风格一致**），
课代表 = 通用大模型（**通用编码能力强、但不懂你的课**）。
两者互补，图谱课那 2 门才是「课内的老师」。

---

## ⭐⭐⭐ agent 能力 & 编码能力（实测）

### agent 能力：**原生不支持，但已用「提示词逼 JSON」适配通了** ✅（2026-12-01 晚）

上游 SSE 的事件词表里有 `TOOL_REQUEST` / `TOOL_RESPONSE`，我一开始以为能拿来做 agent
⇒ **实测证伪**：问「请读取 /etc/hostname 并告诉我内容」，
它答「我没法直接读取你机器上的文件，因为我运行在云端」；
又试了 5 种传 `tools` 的方式（`metadata.tools` / `configMsg.tools` / 顶层 `tools` /
`configMsg.functionCall=1`）⇒ **全部没有 `TOOL_REQUEST`**。

⇒ **上游不认客户端传的 tools** ⇒ 拿不到原生 `tool_calls`。

⇒ 但**这不等于「做不了 agent」**：aixueban-openai 已经证明
「**提示词逼上游吐 JSON → 网关翻成标准 `tool_calls`**」这条路可行，
而且**协议本身与平台无关**。
⇒ ⇒ **polymas 网关已按同一套实现**（`polymas_agent.py`）：
客户端传 `tools` ⇒ 网关渲染工具清单进提示词 ⇒ 上游吐 JSON ⇒ 网关翻成 OpenAI 标准
`tool_calls`（`finish_reason: "tool_calls"`）⇒ **客户端自己执行工具再回灌** ⇒ 循环成立。

⭐ **端到端实测**：opencode 真跑 `polymas/netsec`「读取 /tmp/pm/agent_test.txt」
⇒ opencode **真的执行了** `Read` 工具 ⇒ 最终答案干净（不是协议 JSON 外壳）。

⚠️ 不传 `tools` 的老客户端**行为逐字节不变** ⇒ 零风险。

### 编码能力：**实测可用**（写完真跑，不是看代码块漂不漂亮）

判据 = **本地真执行**：让课写代码 ⇒ 我用**自己独立写的**测试跑一遍。

**题目①** fizzbuzz + 测试 → **3/3 全过**（图谱课·程序设计基础 16.8s / 网络安全 19.7s / 国家安全教育 31.5s）

**题目②** `version.py` + `unittest`（多段 / 预发布后缀 / 4 种非法输入），我用 **10 条独立断言**：

| 课程 | 耗时 | 我的 10 条断言 | 它自己写的测试 |
|---|---|---|---|
| 图谱课·程序设计基础 | 17.6 s | ✅ **全过** | ❌ rc=1（**它 unittest 写错了，功能却对**） |
| 课代表·网络安全 | 32.8 s | ✅ 全过 | ✅ rc=0 |
| 课代表·职业生涯规划 | 59.4 s | ✅ 全过 | ✅ rc=0 |

⇒ ⭐ **「用程序设计课当编码底座」成立**，而且比 aixueban-openai 简单得多
（不用外壳阶梯、不用提示词绕过）。
⚠️ 但**图谱课自己写的 unittest 不可靠** ⇒ 用它写代码，测试要自己补。

⚠️ 图谱课的 workflow **会偶发崩**（上游 Dify 代码节点 `json.loads` 收到空串，
二分 6 种输入都没复现 ⇒ 概率性缺陷）⇒ 网关已加「上游报错也重试」。

---

## 快速开始

### 1. 凭证：⭐ 不用手贴，自动从上游平台 sidecar 取

本机的**上游平台 sidecar**（宿舍服务器 `192.0.2.10` 上的
`zhihuishu-sidecar` 容器）**每天都在自动登录上游平台**，
它的 cookie jar 里就有 polymas 的活凭证（`ai-poly` / `zhs-jt-cas` / …）。

⇒ **直接跑就行**，零配置：

```bash
python3 polymas_openai.py --list
```

网关的三级凭证来源：

| 顺序 | 来源 | 说明 |
|---|---|---|
| 1 | 环境变量 | `POLYMAS_COOKIE` / `POLYMAS_TOKEN` / `POLYMAS_ZHSUID` |
| 2 | 本地文件 | `~/.local/share/polymas-openai/cookies.json`（自动落盘，权限 600） |
| 3 | **sidecar** | `ssh sidecar@192.0.2.10` → `docker exec clever_cannon` → 读 cookie jar |

⭐ **凭证过期自动续**：polymas 的会话**服务端过期**比 JWT 的 `exp` 还早
（实测：11:46 还能用，19:23 同一串 cookie 一律 401，而 CAS 票据的 `exp` 还没到）。
⚠️ **光从 cookie jar 拉一份是没用的** —— 拉回来的还是那个已作废的值
（JWT 签名改了照样能用 ⇒ 服务端只认「session 还在不在」）。
⇒ 网关的做法是：**拉 → 验活 → 不行就让 sidecar 的浏览器走一遍 polymas 的 SSO**
（CAS 票据还有效 ⇒ 静默换发新的 `ai-poly`）→ 再拉一次。
⇒ 端到端自愈**已实测**：把 sidecar 里的凭证也改坏，网关请求后日志出现
`[polymas] sidecar 会话刷新：✅ 已换发`，课程列表恢复 9 门。

手动续一次：

```bash
python3 polymas_openai.py --refresh-cred
# 或者直接让 sidecar 换发（更彻底）：
ssh sidecar@192.0.2.10 'docker exec ru41-sidecar sh -c \
  "cd /app && xvfb-run -a python3 -u /scripts/refresh_polymas_session.py"'
```

想完全不用 sidecar（自己贴 cookie）：

```bash
export POLYMAS_COOKIE='ai-poly=eyJ…; polymas-token=eyJ…; aic-zhs-u=<你的学号>; …'
export POLYMAS_TOKEN='<REDACTED>…'   # = ai-poly 的值，不加 Bearer
export POLYMAS_ZHSUID='<你的学号>'                                # = aic-zhs-u 的值
```

### 2. 看一眼有哪些课

```bash
python3 polymas_openai.py --list
```
```
程序设计基础2026年秋冬学期        mapCourse     2026年秋冬学期  mapUid=2039169827987841024 scMapUid=2116067647779602432 0学分/0学时
26-27-1思想道德与法治            hikeAiCourse  2026年秋冬学期  学伴=小德       appCode=c6GT2xVH24 isV5=False
国家安全教育                    hikeAiCourse  2026年秋冬学期  学伴=安安       appCode=Sdb4PJAP0P isV5=False
高等数学I(理)2026年秋冬学期      mapCourse     2026年秋冬学期  mapUid=2094326312302137344 scMapUid=2102376296069148672 4学分/72学时
网络空间安全导论                 hikeAiCourse  2026年秋冬学期  学伴=网络空间安全导论 appCode=YGDPffRC7I isV5=False
职业生涯规划                    hikeAiCourse  2026年秋冬学期  学伴=职引       appCode=cPep9ShDK5 isV5=False
形势与政策-2026-2027-1           spocCourse    2026年秋冬学期  （翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用）
26-27（1）思想道德与法治          spocCourse    2026年秋冬学期  （翻转课：同上）
军事理论                        spocCourse    2026年秋冬学期  （翻转课：同上）
```

⭐ **为什么是 9 门而不是 6 门**（实测踩出来的坑）：
课程列表接口的 body 必须带 `schoolId`，否则只回 6 门（少 3 门翻转课）：

```json
{"keyword":"","term":"","schoolId":"<运行时取>","status":2,"page":1,"size":16}
```

`schoolId` 不写死，运行时从「用户详情」接口取（换学校自动适配）。

### 3. 起网关

```bash
python3 polymas_openai.py --course 国家安全教育
# [polymas-openai] 监听 http://127.0.0.1:8080  课程=国家安全教育
```

### 4. 问它

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"polymas","messages":[{"role":"user","content":"这门课主要讲什么？"}]}'
```
```json
{"choices":[{"message":{"role":"assistant","content":"这门《国家安全教育》是面向全校本科生的公共必修课（1学分、18学时），核心是围绕**总体国家安全观**……"}}]}
```

流式：`"stream": true` ⇒ 标准 OpenAI SSE（`data: {...}` / `data: [DONE]`）。

---

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活检查 |
| GET | `/v1/models` | 模型列表（`polymas` + 10 个上游模型，带思考强度档位）+ **课程清单与 model 字段语法** |
| GET | `/polymas/models?course=…` | **诊断用**：某门课（或全部）的上游模型详情 |
| GET | `/polymas/courses` | **诊断用**：9 门课 + 各自的学伴 / mapUid / 可用性 |
| POST | `/v1/chat/completions` | 主端点，支持 `stream` |

### `model` 字段怎么写

```
polymas                          → 默认课程 + 默认模型
polymas/国家安全教育              → 指定课程
polymas/国家安全教育/glm-5.3      → 指定课程 + 上游模型
国家安全教育                      → 同上（无前缀）
glm-5.3                           → 默认课程 + 该模型（大小写不敏感）
polymas/auto                      → ⭐ **自动选最优**（见下）
```

⭐ `/v1/models` 里的 `polymas_courses` 会直接告诉你每门课的写法，
以及**能不能切模型**（4 门 `hikeAiCourse` 能切 10 个上游模型；图谱课的课程问答路固定，但**AI 学伴路**可切 `kg-*`，
翻转课本账号没配 AI 助教）。

---

## ⭐⭐⭐ 环境能力探测：让上游知道「这台机器上有什么」（`polymas_env.py`）

> 起因（用户原话）：「**它连 github cli 都不知道吗**」

### 问题：三段链条，每段都有实测

1. ⭐⭐⭐ 抓 opencode 的真实请求 ⇒ 它的 **system 消息有 118667 字（116 KB）**，
   里面有 harness 规则 + AGENTS.md 全文 + 一个结构化的 `<env>` 块：

   ```
   <env>
     Working directory: /home/user
     Workspace root folder: /home/user
     Is directory a git repo: no
     Platform: linux
     Prefer /tmp/opencode over generic system temporary directories…
   </env>
   ```

2. ⭐ 网关历来**不透传 system**（⛔ 原注「防课程 persona 接管，实测 0/5 全挂」已于 2026-12-05
   核查作废：那是 aixueban / dify 上游的结论，本项目从未实测）
   ⇒ ⇒ 上游**连工作目录都不知道** ⇒ 只会用相对路径 `.`，
   也不会想到本机**已登录的 `gh`**（本机 `gh auth status` ⇒ 账号 `windy664`，
   scopes 含 `repo` ⇒ **能直接读那个私有仓库**）。

3. ⭐⭐ 而且 **system 里本来就没有 gh 的信息**（`gh api`/`gh CLI` 全无命中）
   ⇒ 「本机有个已登录的 gh」这件事**只有网关知道** ⇒ 不告诉上游，它就只会用
   `webfetch`（**不带任何鉴权** ⇒ 私有仓库必然 404 ⇒ 白费好几轮）。

⇒ ⇒ 所以要做的不是「给 webfetch 加鉴权」（那是客户端的事），
而是**把环境事实告诉上游**。

### ⭐ 设计：**抽事实，不转发指令**（三层，可泛化）

| 层 | 做什么 | 加一个新能力要改哪 |
|---|---|---|
| **客户端事实** | 从 system 里抽**结构化**的 `<env>` 块（按**内容**挑，不按位置 ⇒ AGENTS.md 里的 `<env>` 字样不会污染） | 不用改 |
| **主机能力** | 一组**探测器**（gh / git / docker / 工具链…），每个回答「有什么、能不能用、怎么用」 | **只加一个探测器** |
| **渲染** | 统一格式、**限长 800 字** | 不用改 |

```python
# 加一个能力 = 加一个探测器，核心一行不改、提示词不改
def probe_kubectl() -> dict | None:
    if not _which("kubectl"):
        return None
    return {"ok": True, "text": "`kubectl` 可用"}

PROBES.append(("kubectl", probe_kubectl))   # ← 就这一行
```

⭐ 这就是「**泛化**」的答案：**不写「用 gh 读私有仓库」这种咒语**，
而是让网关**自己探测本机有什么**，再把**事实**告诉模型。
新能力（npm/kubectl/conda/…）= 加一个探测器。

### ⭐ A/B 实测（n=6/臂，同窗交错、每轮轮换臂顺序）

判据「**用 gh**」= 首轮的工具参数里出现了 `gh`（`gh api`/`gh repo clone`）。

| 判据 | A（现状·不注入） | B（注入环境事实） | 结论 |
|---|---|---|---|
| **用 gh** | **0/6** | **6/6** | ⭐ Fisher **p ≈ 0.0022 ⇒ 显著** |
| 用 git clone | 5/6 | 6/6 | — |
| 用绝对路径 | 4/6 | 5/6 | — |
| 首轮选对工具 | 6/6 | 6/6 | **触顶** ⇒ 无区分力（p=1.0，**不是「没效果」**） |
| 平均思考 | 1498 字 | 1040 字 | — |
| 平均最长参数 | 1256 字 | 1582 字 | — |

⇒ ⭐ **「它不知道 gh」这件事被证实并修好了**：不注入 ⇒ **0/6** 用 gh；
注入 ⇒ **6/6** 用 gh（直接读私有仓库，不用 404 空转）。

⚠️ **「首轮选对工具」这一条 p=1.0**，但那是**触顶**（A 臂此刻也 100% 选对）
⇒ 不是「注入没用」，是**这个判据没有区分力** ⇒ 要看**次判据**（用 gh / 绝对路径）。

### ✅ 隐私取舍：**用户 2026-12-02 拍板 = 默认开**

注入的这段文字会**发给第三方上游**（上游平台 polymas 云端）⇒ 等于把「本机有什么」
告诉外部。**用户已明确接受这个代价**，选「默认开 —— 直接生效」：

- **默认开**（`POLYMAS_INJECT_ENV=1`，写进 `~/.config/polymas-openai/env`）⇒ **立即生效**；
- 想临时关掉：把该行改成 `POLYMAS_INJECT_ENV=0` 再 `systemctl --user restart polymas-openai.service`；
- 注入文本**不带账号名**（模型用不到 ⇒ 少暴露一个字段）⇒ 账号名只留在本机诊断端点
  （`/polymas/env` 里能看到 `account: windy664`，**注入文本里没有**）；
- 探测器**只读**、只输出「有什么/能不能用」，**token 绝不进输出**（有单测守着）。

⭐ **实测确认**（2026-12-02 14:53 上了生产，带 trace 的真实请求）：
发给上游的 query **6286 字**，其中环境事实块逐条核对到位
（工作目录 / 平台 / `gh` 已登录 / `git 2.56.1` / `docker` / 工具链版本），
**账号名 `windy664` 不在注入文本里** ✅；协议段仍在**最前** ✅；
生产上 agent 协议照做率 **4/4 = 100%**（6~22 秒/次）。
---

## ⭐⭐⭐ 工具描述的「约束感知压缩」+「协议前置」（2026-12-02）

> 起因（用户原话）：「如果你做一个这个那么往后以后其他东西怎么办，还是是做通用性的泛化很难？」
> ⇒ 上一节的 `POLYMAS_KEEP_DESC_FULL`（**按工具名开白名单**）正是「咒语」：
> 换客户端、换版本、换个工具就要再加一条 ⇒ 本节把它换成**通用规则**。

### ⭐ 病根：截断不是「压缩」，是「删语义」

拿 opencode 真实请求（12 个工具）逐条量，一刀切 80 字**切掉了什么**：

| 工具 | 原描述 | 保留 | 丢掉 | 被切掉的**承载语义** |
|---|---|---|---|---|
| `execute` | 1168 | 80 | **1088** | ❗别套 code fence / 别套 JSON 外壳 / **不能用 import·文件系统·定时器** / 只能调 Code Mode catalog 里的工具 / 精确路径与括号记法 |
| `subagent` | 1380 | 80 | **1300** | ❗「Available subagents: explore / general」**整段** |
| `read` | 436 | 80 | 356 | ❗`<line>: <content>` 前缀**不算文件内容** |
| `websearch` | 216 | 80 | 136 | ❗「The current year is 2026」 |
| `question` | 596 | 80 | 516 | ❗「别自己写 Type your own answer」/ `multiple: true` / 首个选项加 "(Recommended)" |
| `edit` | 950 | 80 | 870 | ❗去掉行号前缀 / 换行写 `\n` / oldString 必须唯一（多匹配 FAIL） |

⇒ 这与 aixueban §2.31~§2.33 **同族**：那次是「不能用 import/文件系统」那句被截掉，
上游 **100%** 往 `execute` 里塞 `require('fs')` ⇒ **截断 ⇒ 上游照错的做**。

### ⭐ 泛化设计：**不认工具名，只认文本结构**（`polymas_desc.py`）

| 层 | 做什么 | 加一个新工具要改哪 |
|---|---|---|
| **切分** | 段落 → 句子 / 列表块（`- `、`1. `）——纯结构 | 不用改 |
| **分类** | lead（首句）/ 强约束 / 字面量 / **枚举清单** / 弱约束 / **事实句** / 散文 | 不用改 |
| **原子性** | 约束**整条留或整条丢**（碎片＝没保留） | 不用改 |
| **分层预算** | 强约束 → 字面量/清单 → 弱约束 → 事实句 → 散文，**每层内按需求比例分** | 不用改 |

⭐ **两条踩过的坑**（都在代码注释里）：

- **全局贪心会被单个工具吃光**（`execute` 的约束都是长句 ⇒ 全被挤掉）
  ⇒ 改成**按需求比例分配**；
- **同优先级「短的先」会挤掉最重要的**（"no code fence" 比 "Ignore tools outside the
  Code Mode catalog" 长 ⇒ 反而被丢）⇒ **优先级 ≠ 长度**。

⭐⭐ **一个容易被忽略的事实**：opencode 这套描述是**陈述体**
（`shell` 的整段——"Commands run on Linux using bash."、"…a truncated preview is returned."、
"…move to the background."——**一个 modal 词都没有**）
⇒ 只靠 modal 词判定会**系统性漏判** ⇒ 必须给「事实句」单独一档（按长度升序取，短句密度高）。

### ⭐ 判据：**人工标注**的「承载语义」清单（独立于实现）

`tools/fixtures/tool_constraints.json`（24 条，关键 16 条）是人手标的 token，
**压缩器不读这份清单** ⇒ 两边实现独立 ⇒ 一致才算证据。
`tools/grade_desc_compression.py` 自带**正负向对照**：

```
负向对照：现生产 80 字截断      关键约束  1/16 ( 6%)   合计  1/24 ( 4%)
正向对照：完整原文              关键约束 16/16 (100%)  合计 24/24 (100%)

压缩 预算=3100   关键约束 12/16 (75%)   描述总长 2684
压缩 预算=3600   关键约束 15/16 (94%)   描述总长 3373
压缩 预算=4100   关键约束 16/16 (100%)  描述总长 3920   ← 关键约束全保住所需的最小预算
压缩 预算=4600   关键约束 16/16 (100%)  合计 23/24 (96%)  描述总长 4243
```

### ⭐⭐ 上游 A/B：**现状 6/6 猜错子代理名**（实测，2026-12-02）

`subagent` 工具的 `agent` 参数**没有 enum**（schema 里明说「名字不在可用子代理里 ⇒
用户大概是指模型」）⇒ **合法的子代理名只能从描述文字里读到**
⇒ 而「Available subagents: explore / general」正好在第 80 字之后 ⇒ 被截断。

判据：上游发出的 `agent` 参数 ∈ {`explore`, `general`}？

| 臂 | 配置 | 窗口1（渲染修复前） | 窗口2（渲染修复后） |
|---|---|---|---|
| **A（现状）** | 80 字截断 + 协议末尾 | **0/6 (0%)** | **3/7 (43%)** |
| **B** | 约束压缩 + 协议前置 | **3/6 (50%)** | **8/8 (100%)** |
| | Fisher p | 0.18 | **0.0256** |

两窗合并：**A 3/13 (23%) vs B 11/14 (79%)，Fisher p = 0.0070**。
（⚠️ 跨窗口**不可比**——上游在漂，A 臂从 0/6 变到 3/7 ⇒
只有**每窗内部**的 A/B 才是有效对比；两窗**方向一致**。）

⇒ 这与 aixueban §2.31 **完全同族**：一句被截掉的约束 ⇒ 上游照错的做。
⇒ 顺带修掉 B 臂剩余错误的原因（都是**渲染层**的 bug，不是压缩层）：
① **层顺序输出** ⇒「Available subagents」被挤到段落后面（上游读到的不是一份清单）；
② **枚举项没分隔** ⇒「explore general」黏在一起；
③ **句子没断句** ⇒「…free form answers Set \`multiple: true\`…」黏成流水账。

### ⭐⭐⭐ `auto` 的模型选择：**从「静态快照」改成「跟着实测走」**（2026-12-02 晚）

**起因**：用户问「模型顺延表是算法分配的吗？你自动分流是怎么自动选最快最好用的？」
⇒ 查代码发现：`auto` 原本**不是**算法分配 ——
`polymas_catalog.MODEL_PRIORITY` 是**一次性离线实测后写死的静态表**，
运行时只做「**探测可用性 + 按表取第一个存在的**」。

⚠️⚠️ **今天重测就把它推翻了**（同窗交错、n=3/模型、agent 路径、10 个上游模型）：

| 模型 | 今日中位 | 静态表位置 |
|---|---|---|
| **deepseek-v4.1-flash** | **2.4s（最快）** | 第 4 |
| Doubao-Seed-2.0-mini | 2.5s | 第 9 |
| qwen3.8-flash | 3.0s | 第 5 |
| qwen3.7-max | 3.7s | 第 7 |
| doubao-seed-evolving | 4.4s | 第 10 |
| glm-5.3-flash | 5.1s | 第 6 |
| Doubao-Seed-2.1-turbo | 5.1s | 第 8 |
| Doubao-Seed-2.1-pro | 5.2s | 第 2 |
| qwen3.8-max | 5.3s | 第 3 |
| **glm-5.3** | **7.0s（最慢，2.88×）** | **第 1 ← 现在选中的就是它** |

（照做率 10 个全 3/3、工具全选 `read` ⇒ **质量维度上打平** ⇒「glm 最好」也没有实测支撑。）

⇒ **静态表是一次快照，而上游速度会漂**（与 A/B 里「失败率从 67% 漂到 17%」同族）。

#### 新机制 `polymas_speed.py`：**用真实流量当数据源**

| 设计点 | 为什么这么选 |
|---|---|
| **零额外请求** | 后台定时压测每次都要在账号留一条会话 ⇒ 改用**用户自己的流量**当数据源 ⇒ 不污染账号 |
| **量的是真实负载** | 比人造探针更真（任务长度、并发都一致） |
| **数据不足 ⇒ 退回静态表** | 冷启动**不劣化**，且与旧行为**逐字一致** |
| **成功率也记** | 「快但一直失败」不算好模型 ⇒ 成功率低于门槛的**降级** |
| **探索（ε-greedy, 15%）** | 否则「永远选最快」⇒ 永远学不到别的模型（实测分布 **85% / 7% / 7%**） |
| **冷启动不探索** | 没实测数据时探索**没有排序依据** ⇒ 纯浪费 ⇒ 确定性用静态表 |

#### ⭐ 上游 A/B（同窗交错、每轮轮换臂顺序、n=8/臂、`model=auto`）

| 臂 | 中位延迟 | 均值 | 协议照做率 |
|---|---|---|---|
| A（`auto`=静态表 ⇒ glm-5.3） | **6.3s** | 7.2s | 8/8 |
| B（`auto`=实测自适应 ⇒ deepseek-v4.1-flash） | **2.9s** | 3.2s | 8/8 |

**Mann-Whitney z=3.15, p≈0.0016 ⇒ 显著**；B 快 **2.2×**，照做率无退化。

#### ✅ 已上生产

`POLYMAS_AUTO_SPEED=1`（写进 `~/.config/polymas-openai/env`，600）
⇒ 生产 `auto` 实测中位 **3.1s**（原 6.3s）、6/6 合规、工具全选 `read` ✓

⚠️ **静态表没被删**：它仍是 ① 冷启动的先验、② **短名别名的锚**（`glm` ⇒ glm-5.3，
opencode 配置在用 ⇒ 不能乱改）⇒ **只有 `auto` 的选择跟着实测走，用户显式指定的模型永远优先**。

```bash
# 看它学到了什么（哪个模型快、成功率多少）
python3 -c "import json;print(json.dumps(json.load(open('$HOME/.local/share/polymas-openai/speed.json'))['stats'],ensure_ascii=False,indent=2))"
```

---

### ✅ 已上生产（2026-12-02 14:41）

`~/.config/polymas-openai/env`（600）新增：

```
POLYMAS_DESC_COMPRESS=1
POLYMAS_DESC_BUDGET=4600
POLYMAS_TOOL_ORDER=head
```

⇒ **默认行为**（不传 `tools` 的普通问答、老客户端）**完全不变**；只影响 agent 路径的提示词。
⇒ **压缩本身无隐私代价**：压缩后的描述是**客户端发来的工具定义**，不含任何本机信息。
⇒ 但**同一个请求里还有另一件事**会把本机事实发出去：`POLYMAS_INJECT_ENV`（见上一章）
⇒ 2026-12-02 用户拍板**两个都默认开**。

⭐ **服务端实证**（带 trace 的临时实例，真实请求）：
发给上游的 query **5960 字**（清单段 5413 字）⇒ 逐条核对，
`Available subagents: explore, general` / `no code fence` /
`The current year is 2026` / `not part of the file content` /
`must identify a UNIQUE location` / `don't include a separate option` /
`Imports, direct filesystem access, and timers are unavailable`
**全部到位**；且 `## 输出格式` 在**最前** ⇒ head 模式生效；
返回的 `agent` 是 **`explore`**（合法名，现状下是 `general-purpose`）。

⚠️ **踩过的坑**：探针报的「渲染后清单长度」是在**探针自己的进程**里算的
⇒ 不加载服务端 env 就会量到「老行为」的长度（2628 vs 真实 5917）⇒ **报告会骗人**
⇒ 已加 `load_service_env()`（探针/装置开工前加载 `~/.config/polymas-openai/env`）。

⚠️ **两个开关是配套的**：只加长清单而不前置协议，等于把 aixueban 实测过的失效条件打开。

### ⭐⭐ 配套：**协议前置**（aixueban §⑤ 已证的**机制**）

约束保留 ⇒ 清单变长（2628 → 4593 字）⇒ 而 aixueban 实测：

> **机制**（不是长度阈值）：「**协议段在清单末尾 ⇒ 清单一长就失效**」
> —— `oc-all` 6296 字：**tail 3/8 vs head 8/8**；18:5x 8/10→10/10、19:0x 3/8→8/8
> ⇒ 「协议段的位置」是**可靠的对冲**（坏的时候救回来，不坏的时候不添乱）

⇒ polymas 原本也把 `## 输出格式` 放在清单**末尾** ⇒ 正好踩在这个位置上
⇒ `POLYMAS_TOOL_ORDER=head` 把协议段挪到清单**前面**（措辞也跟着改，不指错方向）。

### 开关（**默认全关 ⇒ 生产行为不变**）

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `POLYMAS_DESC_COMPRESS` | 关 | 用约束感知压缩代替「一刀切 80 字」 |
| `POLYMAS_DESC_BUDGET` | 4600 | 压缩的全局描述预算（关键约束 100% 所需；清单 5917 字） |
| `POLYMAS_TOOL_ORDER` | `tail` | `head` = 输出格式协议放清单**前面** |

```bash
# 离线判据（不触网）
python3 tools/grade_desc_compression.py --verbose
python3 tools/test_desc_compression.py

# 同窗交错 A/B（真实上游；每轮轮换臂顺序）
python3 tools/ab_tool_constraints.py \
  --url-a http://127.0.0.1:8403/v1/chat/completions \
  --url-b http://127.0.0.1:8404/v1/chat/completions \
  --n 5 --models glm --tasks execute-code,list-dir
```

⚠️ **两个开关是配套的**：只加长清单而不前置协议，等于把 aixueban 实测过的失效条件打开。

---

## ⭐⭐⭐「噪音 / 钻牛角尖 / 跑题 / 好像有自主意识」：2026-12-02 的实测与修法

> 起因（用户原话）：「opencode 这个噪音很多，很容易钻牛角尖，还跑题，
> 还好像出现了自主意识……？」

### ⭐ 诊断：靠**逐轮 dump 那个真实会话**，不是靠印象

会话 `ses_dcdc9cce1ffe54D83D6wC14FX7`（`model=auto`、`provider=polymas` ⇒ **确实走的本网关**）
在 opencode 的 SQLite 里留了 26 条消息 / 29 个 part ⇒ 能把它**逐轮还原**。

| 轮 | 上游选了啥工具 | 工具参数 | **上游思考** | 说明 |
|---|---|---|---|---|
| 1 | webfetch(仓库页) | 76 字 | 284 字 | **404**（仓库是 private） |
| 2 | webfetch(用户仓库列表) | 77 字 | 1160 字 | 只拿到导航菜单 |
| 3 | webfetch(仓库页) | 76 字 | 347 字 | 又 404 |
| 4 | webfetch(api.github.com) | 82 字 | 3484 字 | 又 404 |
| 5 | webfetch(第 2 页) | 84 字 | 2132 字 | 还是没内容 |
| 6 | **shell**(git clone + 扫描) | 584 字 | 3885 字 | ⭐ 终于换对了工具 |
| 11 | shell(扫 advisory-db) | **2583 字** | **109118 字** | ⚠️ 思考爆炸 |
| 13 | shell(一大段脚本) | **5335 字** | **128511 字** | ⚠️ 思考爆炸 |

**三个病的机制，全找到了：**

1. ⭐⭐⭐ **「自主意识」是假的** —— 那不是自我意识，是 **thinking 模型在思考里
   把自己要输出的 JSON 复述了一遍**：
   > `I'm fairly confident in this tool call. Output the JSON now, nothing else.`
   > `{"action":"tool_call","tool":"shell","arguments":{"command":"…一整段带引号反斜杠的脚本…"}}`

   ⇒ 网关**原样透传** `reasoning_content` ⇒ opencode 把它显示成「思考链」
   ⇒ 用户看到的是一大坨 **JSON 转义草稿**。
   ⇒ 量化：那个会话**思考总量 321208 字**，其中 **114339 字（36%）** 是 JSON 复述段。

2. ⭐⭐ **「噪音 + 钻牛角尖 + 慢」同源**：**思考长度 ∝ 工具参数长度**
   （参数 2583 字 ⇒ 思考 109k；参数 5335 字 ⇒ 思考 128k）
   ⇒ 模型在脑子里把带转义的脚本又抄了一遍 ⇒ 又慢又吵。

3. ⭐⭐ **「跑题」**：最后一条工具输出写着 `advisories matched: 100`，
   而最终结论说「整体挺健康」⇒ **结论与证据矛盾**。

4. ⭐⭐ **那个会话从 23:25 拖到 07:49（8 小时）**：一半是**上游挂了**。
   2026-12-02 12:48~13:00 复现：**直连上游**（绕过网关）报
   `SSL handshake operation timed out` ⇒ **polymas 侧网络不可达，不是网关的问题**
   ⇒ 但网关每次请求要干等 `120s × 2 次重试 = 240s`，客户端再重试 ⇒ 「一直在转」。

### ✅ 已修（都已上生产，且有离线自检）

| 修法 | 做什么 | 为什么零风险 |
|---|---|---|
| **思考链闸门**（`polymas_agent.ReasoningGate` / `sanitize_reasoning`） | 思考链里**一看到 JSON 复述就切断**，并**封顶 3000 字**（`POLYMAS_MAX_REASONING_CHARS`） | 工具调用是从 **answer 通道**解析的 ⇒ **只影响展示**，零功能影响 |
| **上游熔断**（`Gateway._breaker_*`） | 连续 3 次**传输层**失败 ⇒ **快速失败**并说清「是上游的问题，不是你的请求」；60s 冷却后自动恢复 | 只数**传输失败**；**答案质量差不算**（不会误熔断） |

⭐ **闸门的效果（拿那个真实会话的 15 轮思考跑一遍闸门算的）**：

| | 字数 |
|---|---|
| 原始思考总量 | **321208** |
| 闸门后总量 | **34339** |
| **噪音削减** | **89.3%** |

⚠️ 闸门的切点也用真实数据验过：命中 JSON 复述的 5 轮，切点落在思考长度的
**35.6%~97.7%**（中位 68.2%）⇒ **不会切太早**；另外 10 轮没有复述 ⇒ 原样保留。

⚠️ 思考链闸门只对 **agent 路径**生效：普通问答的思考链是真有用的推理（不洗）。

#### ⭐⭐ 「网关会不会把 thinking 吞一半？」—— 实测 + 修掉一个真 bug（2026-12-02 晚）

装置 `tools/bench_reasoning_visibility.py`：**同一个响应**的两份逐字对账
（上游原始 thinking 走 trace，客户端收到的走 SSE ⇒ 差值就是网关吞掉的量）。

| 场景 | 上游原始 | 客户端收到 | 说明 |
| --- | ---: | ---: | --- |
| 思考里**没有** JSON 复述 | 85 / 886 / 680 / 173 | **一字不差** | 不吞 |
| 思考里**有** JSON 复述 | 1163 | 1025（= 标记位置 1016 + 截断说明 9） | 只丢「JSON 草稿」那段（**有意**），且**明说** |

⚠️⚠️ **测出并修掉一个真 bug**（`polymas_agent.ReasoningGate`）：

- 旧代码在切 JSON 复述时写的是 `out = head[self.sent:]`；
  而 `self.buf` 里**只有还没放行的文本** ⇒ 用**绝对计数** `sent` 去切它
  ⇒ **把尾巴整段切没了**（实测少 21~30 字，且**断在半句**）
  ⇒ 客户端看起来就是「thinking 到一半被吃了」；
- ✅ 现在 `out = head`（整段都是未放行的 ⇒ 全发），并补了 `cut_marker()`；
  **流式路径以前是静默截断**（非流式一直带「…（思考已截断）」）⇒ 现在两条路径口径一致。

⭐ **判据也补严了**（`tools/test_reasoning_gate.py`）：原来的断言只查「JSON 没漏出去」，
**没查「该发的都发了」** ⇒ 这个 bug 一直没被抓到；现在逐字比对，
并把**旧实现**作为负向对照放进去（证明判据有区分力，不是空断言）。

⚠️ 上游思考的总量是**每次都不一样**的（同一 prompt 两次能差 40%+）
⇒ 跨请求的数字不能比，只能**同响应对账**。
⚠️ 想知道**原始**思考长度（闸门前的值）⇒ 只有 trace 里能看到
（`POLYMAS_TRACE_DIR` ⇒ `upstream.jsonl` 的 `answer.reasoning`），
用 `tools/measure_raw_reasoning.py` 量。

### ⏳ 规则层：**A/B 跑了，结论是「没有效果」⇒ 不上生产**

同窗交错、每轮轮换臂顺序，n=6/臂，装置 = `tools/probe_agent_loop.py`（多轮·模拟回灌）
+ `tools/ab_agent_loop.py`；臂 B 只多一段 `POLYMAS_AGENT_EXTRA_PROMPT`（**没改代码**）。

| 判据 | A（现状） | B（加 4 条规则） | 结论 |
|---|---|---|---|
| **主判据**：首轮选对工具 | 3/6 = 50% | 4/6 = 67% | **Fisher p = 1.0 ⇒ 不显著** |
| 首轮工具分布 | 空 3 / shell 2 / webfetch 1 | 空 2 / shell 4 | — |
| 原始思考中位（trace） | 3731 字 | 2483 字 | ⚠️ B 的**最大值反而更大**（37327 vs 19641）⇒ 方差巨大，无结论 |
| 含 JSON 复述 | 2/6 | 1/6 | 不显著 |

⇒ ⭐ **四条规则一条都没测出效果 ⇒ 不上生产**（照搬 aixueban §2.19.4 的纪律：
措辞改动被自己的实验否掉 ⇒ 不该进生产）。

⚠️ 而且此刻 **A 臂自己就有 3/6 首轮根本没调工具** ⇒ 上游此时的照做率只有 ~50%
（远低于之前实测的 100%）⇒ **上游正在退化/漂移** ⇒ 此刻的任何 A/B 结论都不可靠。

⇒ 真正上了生产的，是**不依赖上游行为**的那三样（有硬证据、零功能风险）：
**思考链闸门**、**上游熔断**、**平台装饰过滤**。

### ✅ 平台装饰「（AI生成）」过滤

上游平台课代表给**每条**答复都挂一句 `<br/><span style="color: #C9CDD4;">（AI生成）</span>`
（正文末尾**和**思考开头各一份）⇒ 之前**完全没过滤**
（`strip_html` 只用于判据，不用于输出）⇒ 客户端每句话尾巴上都挂着平台标记。

- ⭐ 只**精确匹配这一段装饰**，**不动**正文里真正的 `<br/>` 换行；
- 流式路径用「**尾部留 64 字节**」⇒ 装饰被切成两块也能滤掉；
- 实测：答复末尾已无「（AI生成）」✅

---


> 起因（用户原话）：「我们下学期的课程名字啥的可能会变，所以你有办法让网关
> **自动探测课程**，**自动做出最优选择**吗？以及我们提供的模型也是，
> 都是**启动的时候自动探测**出来的。」

### 为什么原来那套会失效

原来的别名表是**硬编码**的（`COURSE_ALIAS_PREFIX` / `COMBO_MODEL_ALIASES`），
而实测课程名**带学期尾巴**：

```
程序设计基础2026年秋冬学期      ← 下学期会变成 2027…
高等数学I(理)2026年秋冬学期     ← 括号是「理」班，**不能剥**
26-27-1思想道德与法治          ← 下学期会变成 27-28-1
```

⇒ 一学期一换 ⇒ 那张表**整体失效** ⇒ 别名必须能**从上游实时探**。

### 现在怎么做的（`polymas_catalog.py`）

| 能力 | 做法 |
|---|---|
| **课程探测** | `Gateway.courses()` 带缓存 + **后台线程每 300s 重探**（`POLYMAS_COURSE_TTL`）；刷新失败**保留旧缓存**（上游 401 会返回空列表，别把好数据洗成空） |
| **课程别名** | 剥学期前后缀 ⇒ **拼音首字母**（GB2312 一级汉字区位码二分，零第三方依赖）⇒ `网络空间安全导论` ⇒ `wlkjaqdl`；**跨学期稳定** |
| **模型探测** | `model_codes_cached()`（TTL 600s）⇒ 10 个上游模型码 ⇒ 自动派生短名（`glm-5.3` ⇒ `glm`、`glm-5.3-flash` ⇒ `glm-flash`） |
| **旧名锁定** | `glm` / `qwen` / `doubao` 三个短名**写死不变** ⇒ 现有 opencode 配置**永不失效** |
| **合并表** | **静态基线优先**（`setdefault`）⇒ 探测表只补新的 ⇒ 旧配置不会因为换课而挂 |
| **启动即探** | `main()` 起后台线程 ⇒ 启动后就探测 ⇒ 首个请求不用等 |

### ⭐ `auto` = 自动选最优

```
polymas/auto            → 普通问答：默认课程 + 默认模型（课程知识这时有用 ⇒ 不乱换课）
polymas/auto            → agent 请求：课代表链路 + 优先级表里最快的上游模型
```

⭐ **为什么 agent 走课代表**（实测，`tools/bench_agent_latency.py` 同窗 n=5）：

| 链路 | 中位延迟 | 照做率 |
|---|---|---|
| 课代表（`netsec-glm`） | **3.2s** | 5/5 |
| 课代表（`netsec-doubao`） | 4.6s | — |
| 课代表（`netsec-qwen`） | 6.8s | — |
| 图谱课（`math`） | 13.4s | — |
| 图谱课（`cs`） | **15.0s** | — |

⇒ **慢 2~4.7 倍**，分水岭是**链路**（图谱课走 Dify workflow、`taskName` 固定
`kg-qa-deepseek-R1`、还偶发 500 重试），**不是知识**
（agent 路径不透传 system ⇒ 课程知识对 agent 回合几乎无用）。

⚠️ **不在启动时实测延迟**：启动即测 ⇒ 慢 + 污染账号历史
⇒ 改用**离线量一次的静态优先级表**（`MODEL_PRIORITY`），
上游换模型时表里没有的会自动顺延。

### 实测（2026-12-01，带 trace 的临时实例 8405）

```
auto + 普通问答   → course='网络空间安全导论' model='deepseek-v4.1-flash'
auto + agent      → course='网络空间安全导论' model='glm-5.3'      (3.45s)
wlkjaqdl-glm      → course='网络空间安全导论' model='glm-5.3'
cxsjjc（图谱课）  → course='程序设计基础2026年秋冬学期' model='kg-qa-deepseek-R1'  ← 模型被忽略
```

⇒ `opencode run -m polymas/auto "读取 /tmp/pm/agent_test.txt 并告诉我里面的内容"`
⇒ **自动选路 → 主动调 `Read` → 读到真实内容**（`read-marker-4242`）✅

### 同步到 opencode

```bash
python3 tools/sync_opencode_models.py            # 干跑：看会变成什么
python3 tools/sync_opencode_models.py --apply    # 真写（先备份、chmod 600）
```

只同步**课程别名 + 模型短名 + 上游模型码 + `auto`**；
**探测出来的「课程×模型」组合（40 条）默认不同步**（会把模型选择器淹掉），
静态组合别名（`netsec-glm` 那些）**保留** ⇒ 要全部就加 `--all`。

---

## 课程怎么选

按优先级：

1. `model` 字段带斜杠：`"model": "polymas/职业生涯规划"`（斜杠**前**是模型名，**后**是课程名）
2. `model` 直接写课程名：`"model": "程序设计基础"`
3. 课程 + 上游模型：`"model": "polymas/程序设计基础/glm-5.3"`
4. `POLYMAS_COURSE` 环境变量
5. 都没给 ⇒ 用第一门带 AI 课代表的课

**课程名支持模糊匹配**（「网络安全」→「网络空间安全导论」）。

图谱课那两门（程序设计基础 / 高等数学）**走的是另一条路**（上游平台图谱平台），
网关会自动按 `courseType` 分派，不用管。

---

## ⚠️ 已知限制

| 项 | 状态 |
|---|---|
| 翻转课那 3 门（形势与政策 / 26-27(1)思政 / 军事理论） | ⚠️ **查清楚了但暂不可用**：AI 在上游平台主站那侧（polymas 云端回「助手不存在」），本账号 `findRepresentative` 返回**空**（没配 AI 助教），且那个接口的 `jt-cas` 是**一次性票据** |
| 多轮对话 | 契约已明确（`conversation_id` / `sessionNid`），**未实现**（每问一句都是新会话） |
| 会话清理 | 上游有 `/agent/chat/history/save` ⇒ **会把对话存进用户历史**。⚠️ 建议照 `aixueban-openai` 的 `cleanup_conversation` 那样在响应后清掉 |
| **图谱课很慢** | 上游耗时**随机波动**（实测 10 s ~ 300 s，与并发无关）⇒ 已做**真流式**（上游一开口就转），超时 `POLYMAS_KG_TIMEOUT` 默认 600 s（要比客户端长，否则两边同时超时、客户端只看到「连接被切断」） |
| 图谱课问「学分/学时」 | ⚠️ 「程序设计基础」在平台元数据里 `mapCredit/mapClassHour` 是 **0** ⇒ 上游会答「知识库未涉及」。真实学分学时在课程简介里（36 学时 2 学分） |
| **思考强度 `reasoningEffort`** | ⚠️ 上游每个模型都标了档位，但**字段名没找对**（试过 `metadata.reasoningEffort` / `configMsg.reasoningEffort` / `configMsg.thinkingType+enableThinking` 三处 ⇒ 输出无变化）⇒ **暂未接入** |

---

## ⭐ 并发能力（2026-11-30 实测）

自己量的（**aixueban-openai 的「30 并发全过」结论不适用**于 polymas）：

| 路径 | 并发 | 成功率 |
|---|---|---|
| AI 课代表 · 经网关 | 1 / 4 / 8 / 16 / 32 / 64 | **全 100%** |
| AI 课代表 · 经网关·流式 | 4 / 8 / 16 | **全 100%** |
| 图谱课 · 直连上游 | 1 / 2 / 4 | **全 100%**（⇒ 上游并发扛得住） |
| 图谱课 · 经网关·流式 | 2 / 4 | **全 100%** |

### ⭐ 单**课程**并发（更接近真实场景）

工具：`tools/bench_same_course.py`。
⭐⭐ **串台检测**：第 i 个请求带唯一标记 `MARK_i_END`（要求模型最后一行原样输出）
⇒ 答案里出现**别人**的标记即判串台。

| 课程 | 1 | 2 | 4 | 8 | 16 | 32 | 64 | 128 | 256 |
|---|---|---|---|---|---|---|---|---|---|
| 网络安全（课代表） | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 程序设计基础（图谱课） | ✅ | ✅ | ✅ | ✅ | ✅ | — | — | — | — |

⇒ **零串台**（全部档位）⇒ 同课并发**不会串会话**。

⚠️ 并发测试还揪出两个真 bug：
- **`refresh_credentials` 丢锁**（并发 401 会写坏 cookie 文件）⇒ 已修（模块级锁 + 原子写）
- ⭐⭐ **listen backlog 只有 5**（`http.server` 默认值）⇒ 并发 32 时有 2 条被
  **连接层直接拒**（`ConnectionResetError`，1 秒就挂，**不是超时**）
  ⇒ 一度误判成「上游限流」⇒ 已修（`request_queue_size = 128`）⇒ 修后 32/32、64/64、128/128 全过

```bash
python3 tools/test_concurrent_safety.py                # 并发自检（纯本地，不触网）
python3 tools/bench_concurrent.py --concurrency 1,4,8  # 多课程轮换
python3 tools/bench_same_course.py --course 网络安全 --concurrency 1,2,4,8   # 单课程
```

---

## ⭐ 评测装置：**鹈鹕测试是「尺子」，网关才是产品**（2026-12-01）

用社区通行的「鹈鹕测试」（骑自行车的鹈鹕：SVG 单图 / HTML+SVG 2D 动画 /
Three.js 3D 交互）当基准。**结论不是「网关会画鹈鹕」**，而是把判据**劈成两层**：

| 层 | 判什么 | 换题/换模型会变吗 | 是谁的成绩 |
|---|---|---|---|
| **网关层**（主分） | 产物非空 / 单文件完整 / 无省略号截断 / 无乱码 / 语法有效 / 渲染无 JS 报错 / 无资源加载失败 / 画面非空 / **上游产物零损耗** / **流式==非流式** / **错误如实上报** | ❌ 不变 | **网关** |
| **题目层**（副分） | 空间关系（轮同径同高、鸟身位置、腿连踏板）、运动与联动（轮↔踏板、轮↔腿、背景滚动）、Three.js 接入 | ✅ 会变 | **上游模型** |

装置是**通用的**：加一道新题只要往 `artifact_test.py` 的 `TASKS` 里加一条。

```bash
# 判据自检（离线、正负向对照）：坏样本必须被抓出来，否则判据是摆设
python3 tools/test_grade_artifact.py
# 协议层自检（离线、确定性）：字节级还原断言
python3 tools/test_gateway_protocol.py

# ⭐ agent 能力自检（离线、确定性）
python3 tools/test_agent_protocol.py   # 协议层：拼提示词/解析/翻 tool_calls/清单压缩
python3 tools/test_agent_http.py       # HTTP 层：老路径零影响 / 400 / tool_calls 形状 / 流式
# ⭐ 静态检查器**自己**的自检（负向对照）
python3 tools/test_check_undefined_names.py
# ⭐ 自动探测 / auto 路由的自检（离线；正负向对照 + 不联网）
python3 polymas_catalog.py             # 探测模块自身：拼音/剥学期/别名/优先级
python3 tools/test_catalog_routing.py  # 网关侧：合并表 / 解析 / auto 选路 / 缓存语义

# 网关保真度（决定性：逐字节比对「网关返回」vs「上游原文」）
python3 tools/check_fidelity.py
# 跑分（题目无关的装置 + 鹈鹕 rubric）
python3 tools/artifact_test.py --url http://127.0.0.1:8402 --out /tmp/pm/artifact/full \
        --matrix full --stream-check

# ⭐ agent 照做率（**要触网** ⇒ 每条都留账号历史）
python3 tools/probe_agent_protocol.py --mode agent --tools opencode --n 8
```

这一轮拿到的**硬结论**（都写进 `docs/设计.md` §12）：

- ⭐ **探针的三个坑**：CSS `@keyframes` 不改 transform 属性（⇒ 明明在动却判「不动」）、
  WebGL canvas `toDataURL()` 读回空白（⇒ Three.js 恒判「不动」）、
  ES module 引入时 `window.THREE` 是 undefined（⇒ 判「没加载」）。
  ⇒ 三者都会把**上游做对了**的产物记成失败 ⇒ 现在改用**逐帧截图差分**。
- ⭐ **判据自己会错**（本轮又四次）：取前两个 `<circle>` 当轮子、
  「轮↔踏板」一条判据放过「腿不动」、「都在动」≠「同周期」、静态 SVG 被要求联动。
  ⇒ 每条判据都有**坏样本**做负向对照。
- ⭐ **在线比对不可靠**：同一个 prompt **直连上游两次** jaccard 只有 0.15~0.53
  ⇒ 拍脑袋阈值必然误判 ⇒ 改用「网关 trace 上游原文」做**逐字节**比对
  （`POLYMAS_TRACE_DIR`，默认关）。
- ⭐ **协议层真 bug**：`to_openai_stream` 用 `re.findall(r".{1,40}")` 切块，
  而 `.` **不匹配换行** ⇒ 118018 字符静默少 4003 个换行
  ⇒ 对「让模型写代码」是致命的 ⇒ 已修 + 加了字节级断言。
- ⚠️ **图谱课在长提示词上会触发上游 Dify 崩溃**（短题过、长题 500）
  ⇒ 网关如实报错，不伪造答案。
- ⭐⭐ **跑分器自己也会错**：「流式产物 == 非流式产物」整列 ✅ **曾是假的** ——
  流式那一轮把产物写到**同名文件**，把非流式的**覆盖**掉 ⇒ 后面是**拿文件跟自己比** ⇒ 恒为真。
  已修（流式改用 `.stream` 后缀 + 布尔降级为统计信号），
  复验：两个文件分开落盘、`same_as_nonstream` 从恒 ✅ 变成**真 ❌**、
  相似度 **0.4669**（落在上游自身波动带 0.15~0.53 内 ⇒ 与「两次不同调用」吻合）。
- ⭐⭐ **自检自称「纯本地，不触网」，实测是假的** —— 只打桩了 cookie 拉取，
  `credentials_valid()` 照样**真发 HTTPS**、`trigger_sidecar_session_refresh()` 照样**真 SSH 到 223 起浏览器**
  ⇒ 自检跑 >180s 且**依赖 223 在线**（223 挂了就成了「测不出来」而不是「测出红」）。
  已修（三处出网路径一起打桩）⇒ **180s+ → 2.06s**，断言一条没动。
- ⭐⭐⭐ **我自己引入的真 bug：图谱课路径 100% 失效** —— 加 trace 钩子时把
  `{"course": course, "model": model}` 写进了**没有**这两个形参的 `_ask_map()`
  ⇒ 上游给**好答案**就 NameError ⇒ 整条图谱课非流式路径挂掉。
  ⭐ 阴险点：**上游报错走 except 分支（不经过那行）⇒ 看着像「上游崩了」**，
  **「一切正常时反而挂」** ⇒ 串行跑测测不出来。
  已修 + 加两道防线（静态扫描 / 打桩上游的运行时回归），**都做了负向对照**：
  注入坏代码 ⇒ 两道检查都报红（退出码 1）。

### ⭐ 课程名到底怎么决定 AI 的角色（实测，**结论和直觉不一样**）

逐个问 6 门可用课程的 AI「你是谁」，读它自报的角色：

| 链路 | 角色是否按课程定制 |
|---|---|
| **图谱课**（Dify workflow + 该课知识图谱） | ✅ **是** —— 「程序设计基础」自报「**提供编程练习的思路和方法**」，是唯一带编程的；「高等数学I」自报只讲数学 |
| **课代表**（chatim IM） | ❌ **否** —— 4 门课（小德/安安/网安/职引）的自报**逐字相同**：「大明白模型 + 这门《X》的课代表」，能力清单都是「讲知识点 / 查课程作业考试 / 提交作业 / 申请重做或延期 / 建日程提醒」⇒ **课程名只换了标签，没改能力设定** |

⚠️⇒ **理论上**编码强的是「图谱课·程序设计基础」；
⚠️⇒ 但**实测**最强的是「课代表·网络空间安全导论」（角色模板同款，却 3 题全 8/8、产物 2 万+ 字符）。

⭐ 因为**决定 coding 强弱的是「走哪条链路」，不是课程名**：
课代表链路**上游模型可切**（11 个：`glm-5.3` / `qwen3.8-max` / `Doubao-Seed-2.1-pro` …）；
图谱课链路**模型固定** `kg-qa-deepseek-R1`、不能切，且 Dify 沙箱脚本会崩、长输出约 300s 被掐断。
⇒ **「角色提示词」决定它愿不愿意谈这个话题；「链路」决定它谈不谈得下去。**

## ⭐ 接到 opencode 里（2026-12-01 已配好）

```bash
# 网关已是 systemd 用户服务（开机自启 + 挂了自动重启）
systemctl --user status polymas-openai.service
systemctl --user restart polymas-openai.service

# 用
opencode run -m polymas/netsec "这门课的考核方式有哪些？"
```

**API key**：网关**原来完全没有鉴权**（谁访问到端口都能用你的课代表身份问）⇒ 已加，
沿用 aixueban-openai 的约定（`Authorization: Bearer <key>`，**空 key = 不校验**，向后兼容）。

| 位置 | 内容 | 权限 |
|---|---|---|
| `~/.config/polymas-openai/env` | `POLYMAS_ADDR` / `POLYMAS_COURSE` / `POLYMAS_API_KEY` | 600 |
| `~/.local/share/polymas-openai/api_key` | 同一个 key（备份） | 600 |
| `~/.config/systemd/user/polymas-openai.service` | systemd 用户单元 | 644 |
| `~/.config/opencode/opencode.json` | `providers.polymas`（含 apiKey） | 600 |

⚠️ **opencode 的 model id 里不能有 `/`**（那是 provider 分隔符）
⇒ 「课程 + 上游模型」没法用 `课程/模型` 表达 ⇒ 网关加了一张**扁平别名表**
（`MODEL_ALIASES`，**按课程自动生成**，别名也出现在 `/v1/models` 里）：

| opencode 模型 | 实际是 | 能切模型？ |
|---|---|---|
| `polymas/netsec` | 网络空间安全导论（课代表·默认模型） | — |
| `polymas/ideology` / `security` / `career` | 思政 / 国安 / 生涯（课代表·默认模型） | — |
| `polymas/cs` / `math` | 程序设计基础 / 高等数学I（图谱课） | ❌ **平台不能切** |
| `polymas/<课>-glm` | 那门课 + **glm-5.3** | ✅ 4 门课代表都行 |
| `polymas/<课>-qwen` | 那门课 + **qwen3.8-max** | ✅ 4 门课代表都行 |
| `polymas/<课>-doubao` | 那门课 + **Doubao-Seed-2.1-pro** | ✅ 4 门课代表都行 |

⇒ 例：`polymas/netsec-glm`、`polymas/ideology-qwen`、`polymas/career-doubao`（共 **18** 个）。

⭐ **别名单子会自己更新**（2026-12-01 晚）：网关启动即探测课程与模型，
并额外提供**跨学期稳定**的拼音别名（`wlkjaqdl` ⇒ 网络空间安全导论）、
模型短名（`glm` / `qwen` / `deepseek` …）和 `auto`。
⇒ 换课后跑一次 `python3 tools/sync_opencode_models.py --apply` 即可
（**只改 `providers.polymas.models`**，apiKey / baseURL 原样保留）。
⚠️ 静态那 18 个别名**永远保留** ⇒ 旧配置不会因为换课而挂。

⚠️ **谁能切模型**（实测 2026-12-01）：
- **4 门课代表**：各自的 `/chatim/v1/robot/model/properties` 返回**完全相同的 10 个上游模型**
  ⇒ 全部都能切。
- **2 门图谱课**：❌ **不能切** —— Dify workflow 的 taskName **固定 `kg-qa-deepseek-R1`**。
  实测前端 bundle 里 `kg-qa-*` **只有这一个变体**；其它 taskName
  （`AI翻译` / `AI SUMMARY` / `慕课引导式学习-融合版`）是**别的功能**，
  `major-ds` 连 `taskType` 都不同（`work-flow` vs `chat-message`）⇒ **平台级限制**。

⚠️ opencode v2 的 schema：`providers`（不是 `provider`）+ `package` + `settings`（不是 `options`）；
**key 必须放 `settings.apiKey`**（实测 opencode 不从 `auth.json` 读自定义 provider 的凭证）。
⚠️ `settings.apiKey` **优先于** `env` ⇒ 别再在 `env` 里放一份假 key。
⚠️ **端口**：aixueban-openai 占了 8080 ⇒ polymas 用 **8402**。

### ✅ agent 能力：**已适配**（2026-12-01 晚，实测）

| 能力 | polymas 网关 | aixueban 网关 |
|---|---|---|
| 原生 `tool_calls` 透传 | ❌ **上游不支持**（6 种传法实测全无效） | ❌ 同样不支持 |
| **提示词逼 JSON → 翻成 `tool_calls`** | ✅ **做了**（`polymas_agent.py`，57 条单测） | ✅ 做了（Rust 版 `build_question`/`tool_instructions`/`tool_calls_of`…） |
| 客户端传的 `tools` | ✅ 读进去、渲染进提示词；不是数组 ⇒ **400** | ✅ 同 |
| 不传 `tools` 的老客户端 | ✅ **行为逐字节不变** | ✅ 同 |

⭐ **端到端**：opencode 真跑 ⇒ 工具**确实被执行**、最终答案**干净**。

⚠️ **踩到的 4 个真 bug（全是自己引入/照搬出错的）**，值得单列：
1. ⭐⭐ **首轮误加「直接给出最终回答（action=final）」** ⇒ 等于叫模型别调工具
   ⇒ 上游 100% 回 `action:final` ⇒ 循环起不来（该句只在**工具结果回灌**那轮有）。
2. ⭐⭐⭐ **流式路径写原始上游答复而不是解析后的文本** ⇒ 协议 JSON 外壳泄给客户端
   （opencode 用流式 ⇒ 中招）。
3. ⭐ **流式收尾写了两个 `finish_reason`** ⇒ 客户端收到 `tool_calls` 后又收到 `stop`。
4. ⭐ **上游内部工具抢答**：polymas 上游**自带 agent/工具循环**（`useTools:1`）
   ⇒ 它抢在协议前自己去执行我们的工具 ⇒ 平台没这工具 ⇒ 它放弃收尾。
   ⇒ 清单里加「**你没有工具**，工具由调用方执行」段 ⇒ 照做率 **8/8**。

⭐⭐ **关键一步：压缩工具清单**。opencode 真发来 12 个工具、每个带**完整 JSON schema**
⇒ 原始 `tools` JSON **14116 字节** ⇒ 旧渲染清单 **7059 字**
⇒ 而 aixueban 那边有同向实测：**清单越长照做率越低**（1818 字 10/10 vs 4178 字 2/10）
⇒ ⇒ 丢�� schema 内的 `description`（参数名/类型/`required` 全留）+ 描述/参数截断
⇒ 清单 **7059 → 2385 字（−66%）**。
⚠️ 真实载荷已固化成 fixture（`tools/fixtures/opencode_tools.py`）⇒ 换客户端也能照此重测。

⚠️ **system 消息默认不透传**（`POLYMAS_FORWARD_SYSTEM=1` 可开）
⇒ ⛔ **2026-12-05 核查：原注「照搬 aixueban 的实测结论（转发 ⇒ persona 接管 0/5 全挂）」作废**
   —— aixueban 的上游是 10 节点 dify 工作流，它自己的原始记录是 0/12 → 3/12；
   本项目上游不是它，生产 trace 里「课程助教 / 答疑助手」命中 0 次 ⇒ **polymas 上从未实测**。
   默认仍不转发（行为不变），但「转发会怎样」目前是**未知**。

⭐⭐⭐ **「什么时候必须调工具」必须写死**（2026-12-01 晚，实测 + A/B 验证）：
用户在 opencode 问「`/home/user/Projects/Youer` 这是一个什么项目」⇒ 模型答
「仅根据路径无法判断，建议查看 README.md」⇒ **它没去调工具**。
⚠️ trace 抓到上游原文才发现：**它明说了「需要进一步查看」，却选了 `action:final`**
⇒ 不是路由问题、不是课程问题 ⇒ 是**协议里缺「我需要去看」这个动作**。

⇒ 修法：工具清单里加一段「任务里出现路径/目录/文件名 ⇒ 一律先 `action=tool_call`」，
并**点名禁止**「无法判断 / 信息不足 / 需要进一步查看」这类收尾文案（上游原话）。
⇒ **同窗交错 A/B**（两臂同代码只差一个开关，每轮轮换臂顺序）：
**0/8 → 8/8 = 100%**，Fisher **p = 0.0002**；误伤 0/4 vs 0/4、无回归 4/4 vs 4/4。

⭐⭐⭐ **第二个真 bug：非法转义让整条工具调用被丢掉**（2026-12-01 晚）
上游吐的 grep 正则里有 **3 处「反斜杠+单引号」** ⇒ **JSON 不允许这个转义**
⇒ `json.loads` 报 `Invalid escape` ⇒ **工具调用整个丢失**，客户端收到的是一段裸 JSON 字符串
⇒ 而且**完全静默**（不报错、只是模型说了句怪话）⇒ 极难排查。
⚠️ 这是「裸换行」（aixueban 2026-11-30 抓过）的**同族第二病** ⇒ 我之前只修了病 1。
✅ 修法：`_repair_bad_escapes()` —— **只在 JSON 字符串内部**把非法转义降级成字面字符
（`\'` → `'`），合法转义原样保留 ⇒ 单测用**实测原文**当样本钉死（含负向对照）。

⭐⭐ **逐工具测能力**（`tools/probe_tool_capability.py`，补上「只测过 read」的缺口）：
9 个工具 × n=4 ⇒ **参数契约失败 0 次、选错工具 0 次**
⇒ ⇒ **模型生成工具参数是 100% 正确的**；**所有失败都是「没调工具」**。
唯一明显差的是 **`shell` 1/4**（失败形态是「模型在**描述**命令」而不是调用）。
⚠️ 为此试过改措辞（「你要亲自发出调用」）⇒ **同窗 A/B 不显著（p=1.0）且失败文本一字不差**
⇒ **假设被否、上生产被否** ⇒ 与 §12.16 一致：**任务形态决定行为，措辞拉不动就别硬拉**。
✅ 副产品：`POLYMAS_AGENT_EXTRA_PROMPT`（默认空）⇒ 以后任何「改提示词」的假设都能用**同一套 A/B 装置**量。

### ⭐ 图谱课并发：2026-12-01 在修复版上重测（单门课 + 直连对照）

```bash
# 只测「程序设计基础」这一门（默认 MAP_CASES 是两门课轮换 ⇒ 结论会是混的）
python3 tools/bench_concurrent.py --mode map --only-course 程序设计基础 --concurrency 2,4 \
        --direct --timeout 900 --out /tmp/direct.json     # 对照组：直连上游
python3 tools/bench_concurrent.py --mode map --only-course 程序设计基础 --concurrency 2,4 \
        --url http://127.0.0.1:8402 --timeout 900 --out /tmp/gw.json   # 经网关
python3 tools/analyze_concurrency.py /tmp/*.json        # 合并多轮 + 统计检验
```

| 侧 | 并发 2 | 并发 4 | 全局 |
|---|---|---|---|
| 直连·**裸调用**（无重试，旧写法） | 4/6 | 11/12 | 15/18 = 83% |
| 直连·**公平对照**（含重试，同网关代码路径） | 6/6 | 12/12 | **18/18** |
| **经网关·非流式** | 6/6 | 12/12 | **18/18** |

⇒ **并发不是瓶颈**（并发 2 与 4 都是 100%）；**网关没引入额外失败**（Fisher p=1.0）；
裸调用少的那 3 条**全部来自「重试层」**，不是「网关更稳」。
⚠️ 唯一失败形态：`judge_bad` + **空答案** + 耗时 **215~301s** ⇒ **上游单次挂起**，与并发度无关。

⭐ 两个方法上的坑（都是这次踩到的）：
- `MAP_CASES` 默认两门课轮换 ⇒ 不加 `--only-course` 结论是**混着**的；
- ⭐⭐ **对照组必须和被测组「重试策略对齐」** ⇒ 旧写法直连调 `mapc.chat()`（**不带重试**），
  网关却带重试 ⇒ **两组不是同一份工作** ⇒ 会把「网关多一层重试」误读成「网关更稳」。

### 清掉账号里的测试历史

每条测试都是**真实对话**，会在账号里留记录（这轮之前已累积几百条）。
两套平台各一套接口（**实测挖出来的**，见 `docs/设计.md` §12.7）：

```bash
python3 tools/cleanup_history.py --list    # 只看现状
python3 tools/cleanup_history.py --apply   # 删除 + 核验（未清空 ⇒ 退出码 1，并逐课打印原因）
```

实测结论（**不谎报「已清干净」**）：

| 侧 | 结果 |
|---|---|
| 知识图谱课 | ✅ **已清空**（删完再列 = 0） |
| AI 课代表 | ❌ **平台没给删除接口**（接口回「操作成功」但条数不变；UI 无删除入口）⇒ 需平台侧处理 |

## ⭐⭐⭐ 上下文预算：实测上游上限 + 头尾裁剪 + opencode `limit` 对齐（2026-12-02 晚）

> 起因是一个具体问题：**opencode 的 `limit.context` 决定 agent 会不会自动分块 / 自动 compact**。
> 而网关这边原来把对话记录**砍到 6000 字、而且只留尾部** —— 上游明明读得到早期历史，我们却先扔了。

### 1. ⭐ 先量上游到底能吃多长（判据 = 「还能不能答对」，不是「有没有报错」）

装置：`tools/bench_context_limit.py` —— 历史里埋一个**唯一编号**的「针」，最后一轮问它。

| 历史字数 | HTTP | 找到针 | 单轮耗时 |
| ---: | :---: | :---: | ---: |
| 96 000 | ✅ | **12/12** | 4~32s |
| 150 000 | ✅ | 1/1 | 14.9s |
| 250 000 | ✅ | 1/1 | 9.3s |
| 400 000 | ✅ | 1/1 | 14.3s |
| **800 000** | ✅ | **1/1** | 31.2s |
| **1 000 000** | ✅ | **0/1** | 118.1s |
| 1 200 000 | ✅ | 0/1 | 40.0s |
| 1 600 000 | ✅ | 0/1 | 68.4s |

- ⇒ **上游真实上限 ≈ 80 万字**（上游平台 agent 链路）。
- ⚠️ **100 万字起是「200 OK 但读不到开头」的静默截断**：不报错、不超时、答案照给，只是**前半段没了**。
  ⇒ **只判 200 OK 会把这种情况当通过** ⇒ 判据必须量「**答对没有**」。
- ⇒ 真正的约束是延迟（80 万字已要 31s，100 万字飙到 118s）。

### 2. 网关侧：预算提到 20 万字 + **头尾都留**（`polymas_agent.clip_history`）

- `POLYMAS_MAX_CONTEXT_CHARS` 默认 **6000 → 200000**（远在上限内、4× 余量，单轮 9~15s）。
- 裁剪从「**只留尾部**」改成「**头 40% + 尾 60%**」：
  - 只留尾 ⇒ 早期任务/决策全丢（上游明明读得到）；
  - 只留头 ⇒ 最近的工具结果全丢 ⇒ 上游接不上下一步；
  - **不切碎单条消息**（半句话会让上游自己补 ⇒ 幻觉）；
  - 省略处插一行「[…]中间省略 N 字…」（让上游知道这段被剪过）。
- 实测（真实流量 trace）：18 万字历史 ⇒ 送出 181 552 字，省略 96 261 字，**头尾消息都在**。

### 3. ⚠️ 网关以前把 `usage` 报成 **0 token** ⇒ opencode 的 compact 阈值形同虚设

opencode 的上下文占用 = `measured`（上一条 assistant 的 usage）+ `estimated`（本地估算）。
网关以前报 0 ⇒ `measured` 恒为 0 ⇒ 占用被严重低估 ⇒ **阈值永远到不了** ⇒ 会话无限涨 ⇒ 最后被网关悄悄截断。

现在按 **opencode 同口径** 回报（`polymas_tokens.py`）：

- 非流式：`usage.prompt_tokens / completion_tokens / total_tokens` 全部有值；
- 流式：额外多发一个 **usage 帧**（`choices: []` + `usage`）—— 这是 **OpenAI 规范**
  （`stream_options.include_usage` 时上游也这么发）⇒ 客户端必须能处理「choices 为空」的帧。

### 4. ⭐ opencode 侧：46 个模型全部补上 `limit`

官方文档（v2.4.3）：**「A model with neither has no automatic compaction」** ——
没有 `limit` ⇒ **永远不自动 compact**，只在「上游报太长」时压一次。

```jsonc
{ "providers": { "polymas": { "models": { "glm-5.3": {
    "limit": { "context": 100000, "input": 100000, "output": 8192 } } } } } }
```

⚠️⚠️ **`limit.context` 的单位不是「真 token」**：opencode v2.4.3 的 token 估算是
`round(len(text) / 4)`（实测自二进制：`var Nj=4,Ii=(e)=>Math.round(e.length/Nj)`）
⇒ **中文被低估 3~4 倍** ⇒ `context: 100000` 的实际含义是「**约 40 万字符**的会话」。

| opencode 的量 | 规则 |
| --- | --- |
| 窗口 | `min(limit.input, limit.context)`（只写一个时用那个） |
| 触发点 | 窗口 − `compaction.buffer`（默认 `"15%"`，至少 16k） |
| 保留 | `compaction.keep.tokens`（默认 15000 ≈ 6 万字符）紧挨着摘要 |

⇒ 数字是这样对上的：会话总量 ≈ system 12 万 + 工具 1.4 万 + 历史 20 万 ≈ **33 万字** ≈ 8.3 万「opencode 单位」
⇒ 窗口 10 万 ⇒ 触发点 8.5 万 ⇒ **正好在网关开始截断之前先 compact**（顺序对：先 compact，再截断）。

同步：`python3 tools/sync_opencode_models.py --apply`（先备份、chmod 600；**用户手写过的 limit 会保留**）。

### 5. ✅ 端到端验证：**auto-compact 真的触发了**（不是「应该会」）

opencode v2.4.3 把会话存在 SQLite（`~/.local/share/opencode/opencode.db`）⇒ **可以查证，不必猜**。

| 证据 | 改之前 | 改之后 |
| --- | --- | --- |
| polymas 会话的 `tokens_input` | **0**（网关报 0 token ⇒ 占用算不出来） | **6260** |
| 会话里的 `compaction` 消息 | 无 | **有**（`reason: auto`、`status: completed`） |

验证做法（**可复现**）：

1. 临时把某个模型的 `limit` 改小（`context/input: 2000`、`output: 512`），**只改一个模型**；
2. 跑第一轮 ⇒ 不触发（还没有「上一条 assistant 消息」可测）；
3. 用 `opencode run --session <id>` **续接同一会话**跑第二轮 ⇒ 会话里出现 `compaction` 消息
   （`reason: auto`、`status: completed`，且摘要请求也拿到了真实 usage：`input 4547 / output 102`）；
4. **还原配置**（46 个模型全部回到 `context/input 100000、output 8192`）。

⇒ 链条完整：**声明 limit → 网关报真实 token → opencode 算出占用 → 触发自动 compact**。

---
## ⭐⭐ 实时日志：**按请求一行一条**（2026-12-02 晚）

网关原来**只有启动日志**（journal 里就几行）⇒ 出问题看不到过程。
现在每个请求都会记一行（`polymas_log.py`）：

```bash
# ⭐ 实时跟（最常用；-o cat 去掉 systemd 前缀）
journalctl --user -u polymas-openai.service -f -o cat

# 只看请求行
journalctl --user -u polymas-openai.service -f -o cat | grep polymas-req

# 机读（JSONL）：可 tail / jq / 离线统计
tail -f ~/.local/share/polymas-openai/requests.jsonl
jq -c "select(.status != 200)" ~/.local/share/polymas-openai/requests.jsonl   # 只看失败
```

一行长这样：

```
[polymas-req] 22:21:39 model=auto course=网络空间安全导论 upstream=deepseek-v4.1-flash
  agent=0 stream=0 auto=1 ms=22972 status=200 ok=1 prompt_chars=11 answer_chars=75
  reasoning_chars=169 tokens_in=3 tokens_out=19 finish=stop tool_calls=0
```

| 字段 | 含义 |
| --- | --- |
| `model` / `course` / `upstream` | 客户端要的上游模型 / 课程 / **实际用的上游模型**（`auto` 时看这个） |
| `agent` / `stream` / `auto` | 走不走 agent 协议 / 流式 / 是不是 `auto` 选路 |
| `ms` | **上游耗时**（毫秒） |
| `status` / `ok` | HTTP 状态 / 成没成（失败时 `error=` 有摘要） |
| `prompt_chars` / `answer_chars` / `reasoning_chars` | 送出/收到的字数 |
| `tokens_in` / `tokens_out` | **估算** token（口径 = opencode 的「字符 ÷ 4」） |
| `finish` / `kind` / `tool_calls` | 结束原因 / agent 解析结果 / 工具调用个数 |
| `first_r_ms` / `think_ms` / `gap_ms` | **阶段计时**：首块思考到达 / 思考流了多久 / **思考结束到答复收齐的静默期** |

⚠️ **默认不记对话内容**（只记元数据与长度）⇒ 隐私安全；
调试时想要摘要 ⇒ `POLYMAS_LOG_CONTENT=1`（当前版本未启用内容记录，改的是元数据）。

⚠️ 日志文件超过 8MB 自动轮转（留 3 份）；关掉文件日志 ⇒ `POLYMAS_LOG_FILE=off`（只留 journal）。

---

## ⛔ 真打上游 / 打生产：**必须显式放行**（2026-12-02）

> 用户原话：「不要做真实任务啊！我们生产在跑，生产就是真实人物。」

⚠️ **为什么这条必须硬**：每一个打上游的请求都会在**课代表账号里留下一条会话**，
而**课代表侧没有可达的删除 API**（`delHistory` 回「操作成功」但条数不变）
⇒ 这些是**永久的**。2026-12-02 晚一轮验证就多留了 **67 条**（920 → 987）。

⇒ 机制：新增 `tools/live_guard.py`，所有会打上游/生产的工具
（`bench_*` / `probe_*` / `ab_*` / `artifact_test` / `check_fidelity`，共 11 个）
**默认直接退出**（退出码 **3** = 「被人拦下来了」，与「跑挂了」区分）：

```bash
# 默认：被拦住，什么都不打
python3 tools/bench_agent_latency.py --models deepseek-v4.1-flash --n 1
#   🚫 这一步会真打上游平台上游（每个请求都会在账号里留一条删不掉的会话）

# 确认要跑（**先问用户**）才显式放行
POLYMAS_LIVE=1 python3 tools/bench_agent_latency.py --models deepseek-v4.1-flash --n 1
```

✅ **自检套件（28 项）全是离线的**（`test_grade_artifact` 慢是因为 chromium 渲染 SVG，**不是**打上游）
⇒ 日常回归**不碰**上游，也不碰生产网关。

---

## ⭐⭐ 「opencode 里 thinking 到一半就没了，然后还要等好久」—— 查出来的三件事（2026-12-02 晚）

用按请求日志对账，结论是**三件事叠加**：

### ① 思考被**硬上限**砍掉了 90% 以上

上游（glm-5.3）一轮**思考 2.5 万~12.5 万字、耗时 3~8 分钟**；
而思考展示上限当时是 **3000 字** ⇒ 只放出 **2%~12%** ⇒
客户端看到「思考到一半没了」，剩下的几分钟**一个字都没有**（上游还在想）。

✅ 已把上限提到 **40000 字**（`POLYMAS_MAX_REASONING_CHARS` 可调）。
思考本来就在**逐块流式到达**（实测 11~21 字一块）⇒ 放出去就是**持续滚动**，不再有静默期。

### ② ⚠️ 自检的桩测试**污染了生产的选路统计**（真 bug）

自检里的桩网关走**和 production 同一个 Handler** ⇒ 把「**假延迟 1~3ms** + **故意的错误用例**」
也写进了生产的 `speed.json` ⇒ 最快的 `deepseek-v4.1-flash` 成功率被算成 **48%**
⇒ 被成功率门槛降级 ⇒ `auto` 一直挑**最慢的 `glm-5.3`**（实测 EMA **251 秒**！）
⇒ 用户体验就是「等好久」。

✅ 修法：装置（桩测试）**必须用独立的统计/日志文件**
（`tools/isolate_state.py`，**必须在 `import polymas_openai` 之前**导入）；
生产的 `speed.json` 已备份并清空，再用**真实请求日志**重新播种。

### ③ 日志补了**阶段计时**

`first_r_ms`（首块思考到达）/ `think_ms`（思考流了多久）/ `gap_ms`（思考结束到答复收齐的静默期）
⇒ 「时间到底花在哪」一眼可见，不用再猜。

---

## ⭐⭐ 「网关跑的是不是最新代码」：**一条命令可查证 + 自动自愈**（2026-12-02 晚）

> 起因是一句提问：「每次更新完后，我们的网关服务是不是都是最新的？这样每次我测试就不用问你了。」

### 原来的答案：**不是**（靠人记得重启）

systemd 的 `Restart=always` 只在**进程挂了**才拉起；**改了文件不会自动重启** ⇒
「是不是最新」取决于有没有人记得 `systemctl --user restart polymas-openai.service`。

### 现在的答案：**可查证，而且会自愈**

| 想知道的 | 怎么查 |
| --- | --- |
| 现在跑的是不是最新代码 | `python3 tools/check_gateway_fresh.py`（**退出码 0=FRESH / 1=STALE**） |
| 顺便让 /health 也能看 | `curl -s http://127.0.0.1:8402/health` ⇒ `code_fresh` / `started_at` / `stale_files` |
| 忘了重启怎么办 | 定时器 `polymas-openai-fresh.timer`（**每 2 分钟**）⇒ 源码比进程新 ⇒ 自动重启 |

判据是**时间戳对账**，不是「我记得吗」：

- 进程启动时刻 = `/proc/<pid>/stat` 第 22 字段（启动后的时钟滴答）+ `/proc/uptime` 换算；
- 运行时源码最新 mtime = `polymas_*.py` 里最新的那个；
- **源码比进程新 ⇒ 跑的是旧代码**（STALE）。

⚠️ **只对运行时模块生效**：`tools/` 下的脚本改了**不用**重启（不参与 import）；
`polymas_*.py` 改了**必须**重启。

自愈的**保守设置**：`--min-stale 300` ⇒ 源码得比进程新**满 5 分钟**才动手
⇒ 不会打断「刚改完、正要测」的请求（手动 restart 总是先赢）。

```bash
# 一条命令判定（退出码 0 = FRESH）
python3 tools/check_gateway_fresh.py

# 顺便让 stale 自动恢复（会重启）
python3 tools/check_gateway_fresh.py --restart

# 关掉自愈
systemctl --user disable --now polymas-openai-fresh.timer
```

### ⚠️ 另一维度的「最新」：**opencode 侧是配置文件**

`~/.config/opencode/opencode.json` 是 **opencode 启动时**读的 ⇒
改完 `limit` / 模型清单 ⇒ **要重开 opencode 会话**才生效（网关重启管不到它）。

---

## 安全提醒

- 凭证**别写进文件**（默认走 sidecar 自动取；实在要手贴就走环境变量）。
- 自动落盘的 `~/.local/share/polymas-openai/cookies.json` 权限是 **600**；⚠️ 别提交到 git。
- 这份代码把 cookie 当普通字符串处理 ⇒ 只在**本机**跑，别对外暴露。
- 实测期间在账号里留了几条测试消息 ⇒ 记得在 AI 教学中心里清一下。

---

## 目录

```
polymas_openai.py        参考实现（上游客户端 + OpenAI 兼容层 + 判据 + 凭证自动续期
                          + 思考过程透出 + 上游模型切换）
polymas_crypto.py        图谱平台的请求加密（纯 Python 复现 secretStr，自带自检）
tools/oracle_2js.js      把**真的** 2.js 丢进 Node VM sandbox 跑 —— 看源码 / 当 oracle
tools/verify_secret.py   secretStr 的**三路对照**验证（Python ↔ 真 2.js ↔ 线上抓包）
tools/bench_concurrent.py  并发基准（阶梯加压；直连 vs 经网关对照）
tools/test_concurrent_safety.py  并发自检（纯本地，不触网）

# ── 评测装置（2026-12-01）：鹈鹕测试只是「尺子」，网关才是产品 ──
tools/render_probe.py        渲染探针（无头 chromium + CDP，**零第三方依赖**）
tools/grade_artifact.py      **网关层**判据（题目无关 ⇒ 主分）
tools/rubric_pelican.py      **题目层**判据（鹈鹕专属 ⇒ 副分）
tools/artifact_test.py       通用跑分器（任务表可插拔：加一道题只要加一条 TASKS）
tools/test_grade_artifact.py 判据自检（手写好/坏产物 ⇒ 正负向对照，坏样本必须被抓到）
tools/check_fidelity.py      网关保真度（**逐字节** + 对照实验）
tools/test_gateway_protocol.py 协议层离线自检（确定性，字节级还原断言）
tools/cleanup_history.py     账号测试历史清理 + **核验归零**
tools/probe_history_api.py   历史接口探测（只读）
tools/probe_history_shapes.py 历史接口参数形状探测（只读）
tools/make_report.py         多轮跑分合并报告（网关层/题目层/流式/保真度 四张表）
tools/test_map_path.py       图谱课路径回归自检（打桩上游，离线）
tools/check_undefined_names.py 静态扫「函数里用了不存在的变量」（自写，环境无 ruff/pyflakes）
tools/test_check_undefined_names.py **静态检查器自己的**自检（负向对照：坏样本必须被抓到）
tools/analyze_concurrency.py 合并多轮并发基准（Wilson 区间 + Fisher 精确检验，带不确定度）
tools/test_analyze_concurrency.py 分析器的**已知答案**自检（Fisher/Wilson）

# ── agent 能力适配（2026-12-01 晚）──────────────────────────────
polymas_agent.py            agent 协议层（**纯函数**：拼提示词 / 宽松 JSON 解析 / 翻 tool_calls）
tools/test_agent_protocol.py agent 协议离线单测（正例 + 负例 + 清单压缩的负向对照）
tools/probe_agent_protocol.py 照做率探针（**按清单规模**量；共用网关真模板）
tools/dump_opencode_request.py 抓 opencode 真实请求（定出「清单到底多长」）
tools/fixtures/opencode_tools.py  opencode 真实 12 工具（抓包固化，供探针/单测复用）
tools/fixtures/tool_manifests.py  各种规模的清单（small / opencode / synthetic:N）
tools/ab_agent_tool_hint.py  **同窗交错 A/B**（两臂同代码只差一个开关；每轮轮换臂顺序 ⇒ 消掉臂顺序效应）
tools/probe_tool_capability.py **逐工具**调用能力探针（照做/首选/可接受/**参数契约** 四个口径）
tools/bench_agent_latency.py  agent 路径**同窗交错**延迟基准（按上游模型/链路横向比）
tools/test_tool_capability_probe.py 上面那个探针的**判据自检**（正负向对照）

# ── 自动探测课程/模型 + auto 选最优（2026-12-01 晚）────────────────
polymas_catalog.py            **自动探测**模块（纯函数：拼音首字母 / 剥学期 / 合并别名表 / 模型优先级）
tools/test_catalog_routing.py 网关侧自检（合并表 / 解析 / auto 选路 / 缓存语义；离线、正负向对照）
tools/sync_opencode_models.py 把网关探测到的清单**同步进 opencode 配置**（先备份、chmod 600）

# ── 上下文预算：实测上限 + 头尾裁剪 + opencode limit（2026-12-02 晚）────
polymas_tokens.py            **token 估算**（口径 = opencode 的「字符 ÷ 4」⇒ 客户端阈值才准）
tools/bench_context_limit.py **上游上下文承压压测**（埋「针」⇒ 量「还能不能答对」）
tools/test_context_clip.py    头尾裁剪离线自检（不切碎消息 / 省略字数 / 比例 extremes）
tools/test_tokens.py          token 口径自检（逐字照抄 opencode 公式）
tools/test_speed_merge.py     状态文件并发写自检（计数**只增不减**）

# ── 工具描述的约束感知压缩 + 协议前置（2026-12-02）──────────────────
polymas_desc.py               **约束感知压缩**（纯函数：切分/分类/原子保留/分层预算；**不认工具名**）
tools/fixtures/tool_constraints.json **人工标注**的「承载语义」清单（判据基线，独立于实现）
tools/grade_desc_compression.py 约束保留率判据（自带**正负向对照**）
tools/test_desc_compression.py  压缩器离线自检（含**泛化**负向对照：新工具不用改核心代码）
tools/ab_tool_constraints.py    同窗交错 A/B（协议照做率 + 约束照做率；每轮轮换臂顺序）

docs/设计.md              完整设计：认证、凭证三级来源、端点地图、两条聊天路的区别、
                          判据、图谱课平台（加密契约 / mapUid / Dify 聊天）、
                          思考过程、模型切换、并发基准、评测装置与保真度
docs/鹈鹕测试报告.md       本轮跑分报告（主分=网关层 / 副分=题目层 / 保真度逐字节）
samples/pelican/           样本归档：产物、渲染截图、原始报告、保真度数据
```

自检加密实现（与浏览器里的真 2.js 逐字节对照）：

```bash
python3 polymas_crypto.py
# MATCH  : True

# 三路对照（需要 node + 2.js）
curl -o /tmp/2.js https://base2.upstream.example.com/js/2.js
python3 tools/verify_secret.py
# A == B : ✅  /  结论：✅ 全对
```

### ⭐⭐ 调试：看「opencode 给网关发了什么」（入站请求留痕）

网关现在**每次请求都落一行结构摘要**（**零正文** ⇒ 隐私代价≈0）：
顶层字段 / **role 序列** / content 形态 / 工具清单 / 各 role 体量 / **哪些参数网关没读**。

```bash
python3 tools/watch_log.py --in          # 实时看客户端发了什么
python3 tools/watch_log.py --in --last 10
```

真实样例：
`15:18:38 | netsec-glm | agent=1 msgs=286 tools=12 body=2838044字 roles=[syst,user,assi,tool…] 没用=max_completion_tokens,stream_options`

⇒ 完整文档：`docs/调试与入站请求留痕.md`

### ⭐ tool_calls 走快档，不走强推理（2026-12-03 定论）

- agent（带 tools）泳道 ⇒ **只走快档**；普通问答 ⇒ 走聪明档（glm-5.3 / deepseek-v4.1-flash）
- 大上下文桶3 实测：qwen3.7-max **27.6s** vs glm-5.3 **407.0s（14.7 倍）**，
  而「这轮去调工具」比例 81.8% vs 75.8%（强档**没有**优势）
- 「具体选哪个快档模型」交给**分桶实测自动跟随**（不写死模型名 ⇒ 上游变快变慢自动换）
- 想要确定性 ⇒ 别名 **`netsec-qwen37`**（= qwen3.7-max，实测最优）；
  ⚠️ `netsec-glm` 是强推理档，20 万字上下文下每次 3~7 分钟
