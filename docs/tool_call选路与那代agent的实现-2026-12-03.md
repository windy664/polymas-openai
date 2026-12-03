# 两个问题：指定模型时 tool_call 要不要自动走最快模型 + 那代 agent（AutoGPT/OpenClaw）怎么实现 tool_call

> 2026-12-03。全部结论来自本机**真实流量日志** + **本地 OpenClaw 源码** + **权威一手页面**。
> 本轮**未发任何上游请求**（生产在跑）。

---

## 一、指定模型时，tools_call 层面要不要自动走最快的模型？

### 结论
**不要自动改，但要给「默认走最快 + 显式指定才用指定」这套默认值**，并且**理由要跟数据对齐**。

### 本机真实流量证据（158 轮 agent 请求）
按 prompt 规模分桶（避免上下文规模混淆）：

| 桶（prompt 字数） | 上游 | n | 中位 ms | p90 ms | tool_ok |
|---|---|---|---|---|---|
| 15 万+ | qwen3.7-max | 66 | **33 849** | 69 732 | 53/66 (80%) |
| 15 万+ | glm-5.3 | 45 | **186 681** | 486 514 | 28/45 (62%) |
| 15 万+ | qwen3.8-flash | 20 | 45 996 | 114 861 | 19/20 (95%) |
| 0-1 万 | qwen3.7-max | 4 | 4 121 | 4 553 | 4/4 |
| 0-1 万 | deepseek-v4.1-flash | 9 | 2 638 | 3 712 | 6/9 |

- **同桶同规模**：glm-5.3 比 qwen3.7-max **慢 5.5x**（中位 186.7s vs 33.8s）
- **tool_ok 反而更低**：62% vs 80% ⇒ 强推理**没换来更高的工具调用率**
- 与之前「桶3 14.7x」的结论方向一致（那次是同 prompt 严格同窗，这次是真实流量更大样本）

### 关键混淆因子（必须说清）
**显式指定 netsec-glm（=glm-5.3）的那 34 轮，prompt_chars 全部 >= 156 902**（分布 15.7 万-24.8 万）
=> 它们**不是**「同规模下 glm 更慢」，而是**专门把大上下文 + 强推理绑在一起用的**。
⚠️ 所以这批数据**不能**用来论证「glm-5.3 本身慢」，
只能论证「**在大上下文 agent 场景下选 glm-5.3，代价是 5.5x 延迟且 tool_ok 更低**」。

### 那显式指定该怎么处理？
现状代码（polymas_openai.resolve_auto）：**显式指定直接赢**，不做任何改写
（return course, (explicit or chosen)）=> 用户点名 glm-5.3 就用 glm-5.3。

我的建议（**不改代码**，先给判断）：
1. **保持「显式指定 = 尊重」**。用户点名了，就不该被系统悄悄换掉
   —— 那会让「我指定了强推理」这个意图失效，而且**不可见**（用户不知道被换了）。
2. **但默认值应该是「最快」**：目前 auto 走快档 + 分桶实测自动跟随 => 已符合。
3. **要补的是「可见性」，不是「自动替换」**：
   显式指定强档且上下文很大时，日志里应能看出「这一轮你选了强推理，
   实测同规模快档快 5.5x」=> 让用户**知情**，而不是让系统**自作主张**。
4. 真要自动降级的场景只有一个：客户端**没指定**（auto）时。
   那正是现在 SPEED.pick 在做的事。

⚠️ **不做的事**：不写死「显式指定也降级」的规则。
理由（AGENTS.md 纪律）：写死模型名 = 与「上游会漂」打架；
而且**跨批次流量数据不能当 A/B 结论**——
上面那张表是**真实流量**，不是同窗 A/B => 只能支撑「默认选路」，
**不足以支撑「覆盖用户显式选择」**这种更重的决定。

---

## 二、那代 agent（AutoGPT / OpenClaw）怎么实现 tool_call？强推理还是低推理？

### 时间线（权威一手来源）
| 时间 | 事件 | 来源 |
|---|---|---|
| 2022-10 | ReAct 论文：让 LLM **交错**生成「推理轨迹 + 任务动作」 | arXiv:2210.03629 |
| 2022-10 | LangChain 发布（作者 Harrison Chase） | 维基 LangChain |
| 2023-03-14 | GPT-4 发布 | 维基 GPT-4 |
| 2023-03-30 | **AutoGPT 发布**（Toran Bruce Richards，Significant Gravitas） | 维基 AutoGPT |
| 2023-06-13 | OpenAI **function calling** 发布（原生工具调用） | OpenAI 官方公告 |

### AutoGPT 那代（2023 年 3 月）怎么实现 tool_call？
**没有原生 tool_calls**（那时 OpenAI API 还没这个能力，比 AutoGPT 晚 2 个多月）
=> 走的是**和本网关一模一样的路子**：
- **ReAct 式提示词**：在 prompt 里规定动作格式，让模型吐出「思考 + 动作」
- **文本解析**：把模型输出按格式解析成命令（JSON / 命令串），执行后把结果回灌

维基原文（AutoGPT 条目）：
> "AutoGPT works autonomously by breaking the main goal into smaller sub-tasks and using
> tools like web browsing and file management to complete them."
> "AutoGPT is known for significant limitations, including a **tendency to get stuck in loops**,
> **hallucinate information**, and **incur high operational costs** due to its reliance on paid APIs."

ReAct 论文摘要（arXiv:2210.03629）：
> "we explore the use of LLMs to generate both **reasoning traces** and task-specific **actions**
> in an **interleaved manner**"

⚠️ **注意这条时间线**：AutoGPT（2023-03）**早于** function calling（2023-06）
=> **那代 agent 全部是「文本解析」路线**，没有原生协议可用。
=> **本网关现在做的「提示词逼 JSON -> 解析成 tool_calls」，就是那代路线的现代版**
=> 也正因为如此，**今天这个 bug（散文里的假括号抓歪、JSON 截断）当年必然更严重**
—— 那时没有 tool_calls 协议兜底，解析失败就等于整个 agent 循环断掉。
=> 这解释了 AutoGPT 那个时代「容易卡死循环 / 成本爆炸」的**机制性原因**：
**每轮都要重新解析一次文本**，解析一坏就整轮报废，而每次重试都要付强推理的钱。

### 强推理还是低推理？
**那代没有「低推理」这个选项** —— 2023 年只有 GPT-4（贵、慢）和 GPT-3.5（弱）两档，
且 agent 循环默认用 **GPT-4**（AutoGPT 条目明确写 "uses OpenAI's large language models, such as GPT-4"）。
=> **历史答案：强推理，没有快档可用**。

### 今天 OpenClaw（现代版）怎么做的？—— 本地源码实证
本机有**完整源码** /home/user/Projects/openclaw-zero-token，直接读：

**① 走原生 tool schema**（不是文本解析）
- 依赖 @mariozechner/pi-agent-core@0.57.1（src/agents/ 大量 pi-embedded-*）
- 工具以 schema 形式下发：src/agents/pi-tools.ts:462 `const tools: AnyAgentTool[] = [...]`
- 有 model-tool-support.ts：`supportsTools(model)` —— **按模型判断支不支持工具**
  => 相当于「模型能力表」，不是「推理强度表」

**② 分层的粒度是「per-agent / per-通道」，不是「per-tool_call」**
docs/concepts/multi-agent.md 的官方范例：
```json5
{
  agents: { list: [
    { id: "chat", model: "anthropic/claude-sonnet-4-5" },   // 日常：sonnet
    { id: "opus", model: "anthropic/claude-opus-4-6" },      // 重活：opus
  ]},
  bindings: [
    { agentId: "chat", match: { channel: "whatsapp" } },
    { agentId: "opus", match: { channel: "telegram" } },
  ],
}
```
=> **快慢分层是「按 agent/通道绑定不同模型」**，由**用户显式配置**，
   **不是**「系统看这次是 tool_call 就自动换快模型」。

**③ 推理强度是独立的第二维度**：7 档 ThinkLevel
src/agents/model-selection.ts:18
```ts
export type ThinkLevel = "off" | "minimal" | "low" | "medium" | "high" | "xhigh" | "adaptive";
```
决策顺序（resolveThinkingDefault，同文件 ~569 行）：
1. **per-model 配的** agents.defaults.models["provider/model"].params.thinking 优先
2. 其次全局 agents.defaults.thinkingDefault
3. 再看模型是不是 Claude 4.6 系 => adaptive
4. 模型 catalog 标了 reasoning => low
5. 否则 off

=> **关键结论**：OpenClaw 把「**用哪个模型**」和「**推理多深**」拆成两个正交旋钮：
   - 换模型 = 按 agent/通道**显式配置**
   - 调推理 = 7 档 ThinkLevel，可**按模型**配默认值
   => **它也不做「tool_call 自动走最快」**。

### 对本网关的启示
1. ✅ 本网关的「**提示词逼 JSON -> 解析成 tool_calls**」是**正确且必需**的路线
   （上游 polymas 不支持原生 tool_calls，实测 6 种传法全无效）——
   这正是 2023 年那代 agent 的做法，**今天仍然必要**。
2. ✅ **但那代 agent 没有「快档」**，所以没人做过「tool_call 该不该走快推理」这个问题。
   => 本网关的问题（快档 vs 强档哪个适合 tool_call）**是新的**，
   只能靠**自己的实测**回答（已有：同规模强档慢 5.5x、tool_ok 反而低 18 个百分点）。
3. ⭐ **分层粒度**：OpenClaw 用「per-agent 显式配置」，比本网关的「auto 自动跟随」更可控。
   => 本网关现在的 auto + model_tiers.json 相当于「自动版的 per-agent 配置」，
   方向一致；但**显式指定必须赢**（与 OpenClaw 的 explicit ?? default 优先级一致）。
4. ⚠️ **代价警示**：AutoGPT 时代的「卡死循环 + 成本爆炸」，在本网关的语境下
   对应「**每轮都要重新解析一次上游文本**」=> 解析一坏，整轮报废，
   而上游强推理每轮都要付 5.5x 的钱 => **协议脆弱 x 强推理 = 成本黑洞**。
   => 这是「agent 泳道不该用强推理档」的**机制性理由**（不只是延迟数字）。

---

## 三、给用户的直接建议

| 场景 | 建议 |
|---|---|
| 客户端**没指定**模型（auto） | 走**快档 + 分桶实测自动跟随**（现状，已上线） |
| 客户端**指定**了模型 | **尊重它**，不做自动替换（现状，已是） |
| 想让 tool_call 更快 | 用别名 **netsec-qwen37**（= qwen3.7-max，实测最快档） |
| 想要问答质量最高 | 用 **auto**（问答泳道现在恒选 glm-5.3，旗舰优先，已上线） |

⚠️ 若要做「显式指定也自动降级」，**必须先做同窗 A/B**（拉丁方轮换臂顺序 + n>=12），
不能拿上面那张跨批次真实流量表当依据（AGENTS.md §2.36 纪律）。

---

## 来源
- arXiv:2210.03629（ReAct 论文摘要，2023-03-10 版）
- Wikipedia: AutoGPT / GPT-4 / LangChain 条目（extracts API）
- OpenAI 官方公告「GPT-4 function calling」（2023-06-13）
- 本地源码 /home/user/Projects/openclaw-zero-token：
  src/agents/model-selection.ts、src/agents/model-tool-support.ts、
  src/agents/pi-tools.ts、src/agents/agent-scope.ts、docs/concepts/multi-agent.md
- 本机真实流量：~/.local/share/polymas-openai/requests.jsonl（158 轮 agent 请求）
