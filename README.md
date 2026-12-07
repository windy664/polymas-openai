# polymas-openai

把 **上游平台 Polymas「AI 课程中心」**里每门课自己的 **AI 学伴** 包装成 **OpenAI 兼容接口**：
客户端只要支持 `/v1/chat/completions` 就能问它们。
**不需要浏览器、不需要图形验证码、不需要登录流程。**

> **生产实现是 TypeScript**：`src/`，`node src/main.ts` 直跑 `.ts`，**无构建、无 package.json、无 node_modules**
> （靠 Node 的类型剥离，需 Node >= 22.6；本机 v26）。
> 旧的 Python 网关（`polymas_*.py`，10 个文件）已于 2026-12-06 从仓库删除。
> 文档索引见 [`docs/README.md`](docs/README.md)——那里标了每份文档是**现行 / 参考 / 历史**。

---

## 能干嘛

账号里有 **9 门课**，分三套平台：

| 课程 | 类型 | 身份 | 状态 |
|---|---|---|---|
| 26-27-1思想道德与法治 | `hikeAiCourse` | 小德 `c6GT2xVH24` | ✅ |
| 国家安全教育 | `hikeAiCourse` | 安安 `Sdb4PJAP0P` | ✅ |
| 网络空间安全导论 | `hikeAiCourse` | `YGDPffRC7I` | ✅ |
| 职业生涯规划 | `hikeAiCourse` | 职引 `cPep9ShDK5` | ✅ |
| 程序设计基础 | `mapCourse` | `mapUid=2039169827987841024` | ✅ 能写代码 |
| 高等数学I(理) | `mapCourse` | `mapUid=2094326312302137344` | ✅ |
| 形势与政策-2026-2027-1 | `spocCourse` | 翻转课 | ❌ 见下 |
| 26-27（1）思想道德与法治 | `spocCourse` | 翻转课 | ❌ 见下 |
| 军事理论 | `spocCourse` | 翻转课 | ❌ 见下 |

- 这些学伴**真的读过这门课的知识库**：问「这门课主要讲什么」，答的是课程定位、学分学时、章节大纲，不是泛泛而谈。
- **翻转课那 3 门暂不可用**（实测，不是猜的）：它们的 AI 在上游平台主站（`wenda.upstream.example.com`）那侧，polymas 云端明确回「助手不存在」；
  而主站那侧的 `aiAbutment/.../findRepresentative` 本账号实测返回**空数组**（这 3 门课没配 AI 助教），且那个接口的 `jt-cas` 是**一次性票据**（用一次就 401）。
  ⇒ 网关会明确告诉你「暂不可用」，而不是含糊地说「没有 AI 学伴」。
- **能当 agent 用**：客户端传 `tools` ⇒ 网关把工具清单塞进提示词 ⇒ 上游吐协议 ⇒ 网关翻成标准 `tool_calls` ⇒ 客户端执行再回灌 ⇒ 循环成立。
  不传 `tools` 的老客户端**行为逐字节不变**。

权威清单永远以 `GET /polymas/courses` 与 `GET /v1/models` 为准，本文不写死数量。

---

## 快速开始

### 1. 凭证：不用手贴，自动从上游平台 sidecar 取

本机的上游平台 sidecar（`192.0.2.10` 上的 `zhihuishu-sidecar` 容器）每天都在自动登录上游平台，
它的 cookie jar 里就有 polymas 的活凭证（`ai-poly` / `zhs-jt-cas` / ...）。

三级来源：

| 顺序 | 来源 | 说明 |
|---|---|---|
| 1 | 环境变量 | `POLYMAS_COOKIE` / `POLYMAS_TOKEN` / `POLYMAS_ZHSUID` |
| 2 | 本地文件 | `~/.local/share/polymas-openai/cookies.json`（自动落盘，权限 600） |
| 3 | **sidecar** | `ssh sidecar@192.0.2.10` → `docker exec clever_cannon` → 读 cookie jar |

**凭证过期自动续**：polymas 的会话**服务端过期**比 JWT 的 `exp` 还早（实测 11:46 还能用，19:23 同一串 cookie 一律 401）。
光从 cookie jar 拉一份没用——拉回来的还是那个已作废的值。
⇒ 网关的做法是：**拉 → 验活 → 不行就让 sidecar 走一遍 polymas 的 SSO 静默换发 → 再拉**。

手动续一次：

```bash
node tools/ts_secrets_probe.mjs --refresh
```

### 2. 起网关

```bash
systemctl --user start polymas-openai.service   # 生产，127.0.0.1:8402
node src/main.ts                                # 临时实例，默认 8403（绝不撞 8402）
POLYMAS_COURSE=国家安全教育 node src/main.ts
```

### 3. 看有哪些课 / 问一句

```bash
curl -s http://127.0.0.1:8402/polymas/courses

curl http://127.0.0.1:8402/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"polymas","messages":[{"role":"user","content":"这门课主要讲什么？"}]}'
```

流式：`stream: true` ⇒ 标准 OpenAI SSE（`data: {...}` / `data）。

---

## 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 存活检查 + `code_fresh`（源码比进程新 = 跑的是旧代码） |
| GET | `/v1/models` | 模型清单（含思考强度档位）+ 课程清单与 `model` 字段语法 |
| GET | `/polymas/models?course=...` | **诊断用**：某门课（或全部）的上游模型详情 |
| GET | `/polymas/courses` | **诊断用**：9 门课 + 各自的学伴 / mapUid / 可用性 |
| POST | `/v1/chat/completions` | 主端点，支持 `stream` |

### `model` 字段怎么写

```
polymas                          -> 默认课程 + 默认模型
polymas/国家安全教育              -> 指定课程
polymas/国家安全教育/glm-5.3      -> 指定课程 + 上游模型
国家安全教育                      -> 同上（无前缀）
glm-5.3                           -> 默认课程 + 该模型（大小写不敏感）
polymas/auto                      -> 自动选最优（按分桶实测跟随，不写死模型名）
```

`/v1/models` 里的 `polymas_courses` 会直接告诉你每门课的写法，以及**能不能切模型**。

---

## agent 能力是怎么来的

上游**不支持原生 `tool_calls`**，所以这条路是「提示词教协议」：

1. **教**：按模型家族下菜——有官方依据的型号教它自己的原生信封（DeepSeek DSML / Kimi K3 XTML / GLM-5.x arg_key / Qwen3.8 function），其余退回统一的 `<tool>` 标签。
2. **解**：解析层同时认上面几种信封、混写、以及**外壳丢失的裸参数块**（用 schema 签名反推工具名；重建不出来也**不许 502**：剥残片 + 正文照发 + 留痕降级）。
3. **翻**：统一翻成标准 `tool_calls`（`finish_reason=tool_calls`）；流式与非流式都有兜底（上游只发 `out_complete`、不发增量时也不许空答复）。
4. **留痕**：协议失败 / 降级 / 重发都落日志字段（`proto_broken` / `proto_recovered` / `proto_rescue` / `proto_degraded`），**绝不往客户端正文写网关自己的说明**（那会污染 agent 上下文）。

---

## 已知限制

| 项 | 状态 |
|---|---|
| 翻转课那 3 门 | 查清楚了但暂不可用（AI 在上游平台主站那侧，本账号没配 AI 助教） |
| 多轮对话 | 契约已明确（`conversation_id` / `sessionNid`），**未实现**（每问一句都是新会话） |
| **图谱课很慢** | 上游耗时**随机波动**（实测 10 s ~ 300 s，与并发无关）⇒ 已做真流式（上游一开口就转）；`POLYMAS_KG_TIMEOUT` 默认 600 s（要比客户端长，否则两边同时超时） |
| 图谱课问「学分/学时」 | 「程序设计基础」在平台元数据里 `mapCredit/mapClassHour` 是 **0** ⇒ 上游会答「知识库未涉及」；真实值在课程简介里 |
| 思考强度 `reasoningEffort` | 上游每个模型都标了档位，但**字段名没找对**（三处都试过，输出无变化）⇒ 未接入 |
| 上游账号历史 | 每次提问都会在课代表账号里留一条**删不掉**的会话 ⇒ 真上游测试刻意只发少量请求 |

---

## 环境变量

开关都在 `src/` 里，**权威清单以代码为准**：

```bash
grep -rho 'POLYMAS_[A-Z0-9_]*' src/ | sort -u
```

常用：`POLYMAS_ADDR`（监听地址）/ `POLYMAS_COURSE`（默认课程）/ `POLYMAS_IDLE_RESET_MINUTES`（空闲清历史，缺省 15）/
`POLYMAS_PROTO_REPAIR` / `POLYMAS_BROKEN_RETRY` / `POLYMAS_KIMI_NATIVE_HISTORY` / `POLYMAS_MAX_REASONING_CHARS` /
`POLYMAS_DUMP_RESPONSE`（响应体转储，**缺省关**）/ `POLYMAS_DUMP_MAX_BYTES`（缺省 65536）。

逐项解释见 [`docs/env开关清单-2026-12-05.md`](docs/env开关清单-2026-12-05.md)——⚠️ 那是 **Python 时代**写的，TS 侧名字基本沿用，有出入一律以 `src/` 为准。

---

## 测试与 CI

唯一裁决入口是 `.github/workflows/tests.yml`，五个 job：

| job | 跑什么 | 什么时候 |
|---|---|---|
| `changes` | 判断这次改动要不要跑真上游 | 每次 |
| **离线判据** | `tools/ci_offline.py`：**core 26 条**（25 条 `test_*.py` + 1 条静态闸门），full 28 条；每条都有中文名；缺文件 / 超时 / 非零退出**都算红** | 每次 push / PR |
| 变异测试 | 3 个套件：`mut_smoke_tier` / `mut_ts_gateway` / `mut_hist_oldproto`（把实现改坏，看判据会不会红） | 每次（当前不阻塞合并） |
| 真上游冒烟 + 能力评分 | `tools/ci_smoke.py --tier=fast|full`：fast 每次 push、full 每晚 cron | 改了 `src/**` / `tools/**` |
| 各模型协议转换冒烟 | `tools/ci_proto_matrix.py`：每个模型一条会话，验「教的信封 → 模型照做 → 派发成 tool_calls」 | push 跑 5 个家族代表，cron 跑全部 |

几条硬纪律：

- 判据的**期望值独立硬编码**，不引用被测模块的常量表（否则表里写什么都算过）。
- 凭证过期 ⇒ **退出码 2**，标题写「凭证已过期（不是代码坏了）」，不跟「代码坏了」混。
- 跑完自检后生产配置目录必须**涨 0 字节**（离线自检隔离设备会写的每一个文件）。
- 新增判据**必须**在 `tools/ci_offline.py` 的 `ZH` 里配中文名，没配会响亮报出来。

```bash
python3 -u tools/ci_offline.py --list core   # CI 里跑的就是这个
```

---

## 目录

```
src/main.ts        生产入口（node 直跑、无构建）
src/upstream/      上游客户端：凭证三级来源 / 请求加密 / SSE / sidecar 换发
src/gateway/       TsGateway：warmup / 选路 / 熔断 / trace
src/prompt/        提示词装配：工具协议 / 描述压缩 / 历史截断 / 开关
src/protocol/      协议解析与修复：宽松 JSON / 标签式调用 / 各家原生信封 / 裸参数块
src/openai/        OpenAI 兼容层：响应帧 / 心跳 / token 估算
src/reasoning/     思考内容处理
src/log/           结构化日志：请求 / 入站 / 轮转 / 人类可读摘要
src/catalog/       课程目录 / 模型清单 / GB2312 拼音 / 速度统计
src/server/        HTTP 处理：GET 路由 / 鉴权 / 非流式 / 流式
src/fresh.ts       /health 的 code_fresh

tools/ci_offline.py           离线判据运行器（中文名表在 ZH）
tools/ci_smoke.py             真上游冒烟 + 能力评分（fast / full）
tools/ci_proto_matrix.py      各模型协议转换冒烟
tools/test_*.py               离线判据（清单与中文名见 tools/ci_offline.py）
tools/ts_*_probe.mjs          判据用的 TS 探针（零网络、零副作用）
tools/fixtures/               判据语料与变异规格
tools/watch_log.py            实时日志查看器（入站 / 出站 / 错误视图）
tools/check_gateway_fresh.py  新鲜度自检 + 空闲才重启
corpus/                       协议解析语料

docs/README.md                文档索引（现行 / 参考 / 历史）
docs/设计.md                  完整设计（Python 时代，架构仍有参考价值）
docs/评测问题台账.md          ISS-xxx 问题台账 + 生产现状 + 剩余缺口
```

---

## 安全提醒

- 凭证**别写进文件**（默认走 sidecar 自动取；实在要手贴就走环境变量）。
- 自动落盘的 `~/.local/share/polymas-openai/cookies.json` 权限是 **600**，别提交到 git。
- 这份代码把 cookie 当普通字符串处理 ⇒ **只在本机跑**，别对外暴露。
- 真打上游 / 打生产必须**显式放行**（`POLYMAS_LIVE=1`），否则闸门直接拦住。

---

## 文档

`docs/` 下的研究记录**不是都还代表现状**。先看 [`docs/README.md`](docs/README.md)：每份都标了「现行 / 参考 / 历史」，
并且列了本轮删掉的过期文档（内容都能从 git 历史取回）。
