# Anthropic / OpenAI 工具协议研究 —— 对我们的两条挂起杠杆意味着什么

日期：2026-12-04 · 只研究、未实现
来源：官方文档 Markdown 版（`platform.claude.com/docs/...md`、`platform.openai.com/docs/guides/function-calling`、`modelcontextprotocol.io/llms.txt`），2026-12-04 读取

## 一、查证到的事实

### 1.1 Anthropic 确实自己设计了一套（和 OpenAI 不一样）

| | OpenAI | Anthropic |
|---|---|---|
| 工具定义 | `{type:"function", function:{name, description, parameters}}` | 直接 `name` + `description` + **`input_schema`** |
| 模型要调工具 | `message.tool_calls[]`，`arguments` 是**字符串** | `stop_reason:"tool_use"` + 内容块 `{"type":"tool_use","id":"toolu_…","name":"…","input":{…}}`，**`input` 是对象** |
| 结果回灌 | 单独一条 `role:"tool"` | `tool_result` 内容块 |
| 强制选工具 | `tool_choice: auto/none/required/{…}` | `{"type":"auto"/"any"/"tool"}` + `disable_parallel_tool_use` |
| 额外属性 | `strict` | `strict`、`input_examples`、`defer_loading`、`allowed_callers`、`cache_control` |
| 自带工具 | 内置工具（web_search 等） | server tools：web_search / web_fetch / code_execution / **tool_search**；客户端 schema：bash / text_editor |

另有 **MCP**（Model Context Protocol，modelcontextprotocol.io）作为连接工具的开放标准；
Anthropic API 里有 `mcp_toolset`（MCP connector，server 端）。

### 1.2 「JSON 合法性」两家靠的是同一个机制：受限采样

- **Anthropic**：strict tool use = 「**grammar-constrained sampling**」，把 `input_schema` **编译成 grammar**，
  与 structured outputs 共用同一条流水线；schema 最多缓存 24 小时，prompt 与输出不留存。
  要求 `additionalProperties: false`；支持的 JSON Schema 子集有限制。
  状态：**stable**；支持模型含 claude-fable-5-2 / claude-mythos-5-2 / claude-opus-5-5 / claude-sonnet-5-5 等。
- **OpenAI**：`strict: true`「底层用 structured outputs」；硬要求两条：
  ① 每个 object 的 `additionalProperties` 必须 `false`；② `properties` 里所有字段都必须进 `required`。
  官方建议「always enabling strict mode」。
  另有 **custom tool + 上下文无关文法（CFG）**：工具输入可以是**自由文本**，用 Lark 语法约束，
  采样用 LLGuidance 约束。

### 1.3 「工具太多」两家也收敛到同一个答案：按需加载

- **Anthropic `tool_search`**（`tool_search_tool_regex_20251119` / `tool_search_tool_bm25_20251119`）：
  全部工具定义照样放进 `tools`，只给不想预加载的工具加 **`defer_loading: true`**；
  至少要留一个不 defer（通常就是 tool_search 自己）。
  初始上下文里只有 tool_search + 未 defer 的工具；模型需要时去搜，
  API 在对话里追加一个 `tool_reference` 块，**再展开成完整定义**喂给模型。
  `input_examples` 会随定义一起展开。
  约束：`defer_loading: true` 不能同时带 `cache_control`（400）；全部 defer 会 400；
  strict 的 grammar 仍按**全量**工具编译（defer 不会让它重新编译）。
- **OpenAI 也有**：`defer_loading: true` + `tool_search`（「把不常用的工具延后加载」），
  文档写明**只有 gpt-5.4 及以后**支持。

## 二、对我们的两条挂起杠杆意味着什么

### 2.1 「卡在 JSON」——换协议没用，我们缺的是受限采样

我们卡的不是「OpenAI 的 JSON 设计不好」，而是**上游没有任何原生工具通道**
（实测 4 臂 0/4，`TOOL_REQUEST`/`TOOL_RESPONSE` 全 0，`agentInstanceId` 字段不存在）。
换成 Anthropic 形状也还是「让模型吐 JSON」——`input` 一样是 JSON，一样会截断/非法转义/少括号。

⇒ **我们拿不到 grammar 约束**（那是推理引擎能力，上游是别人的平台）。
⇒ 能在网关侧做的只有「严格校验 + 明确失败」——`parse_agent_reply_safe` 不伪装成功、
  截断就拦截并回一句可执行指令，这已经是这个方向的正确做法。

### 2.2 「清单长度」——业界答案直接解掉了我上一轮的顾虑

上一轮我把清单长度杠杆挂起，理由是「**网关无权替客户端删工具**」。
但 `defer_loading` 的语义**不是删**：工具仍在列表里、模型仍可调用，
只是**完整定义不预先进上下文**，模型需要时再展开。

⇒ 这条杠杆在语义上是**允许的**，顾虑不成立。

### 2.3 但收益量级存疑（实测）

量了压缩后清单（实际给上游的 **6111 字**）的构成：

| 构成 | 字数 | 占比 |
|---|---|---|
| **description** | 4366 | **71.4%** |
| parameters | 1745 | 28.6% |

逐工具（描述 / 参数 / 合计）：

| 工具 | 描述 | 参数 | 合计 | 今天被调用 |
|---|---|---|---|---|
| execute | 1037 | 37 | 1074 | 0 |
| edit | 575 | 200 | 775 | 0 |
| subagent | 573 | 200 | 773 | 0 |
| question | 380 | 200 | 580 | 0 |
| **shell** | 345 | 139 | 484 | **81** |
| read | 330 | 102 | 432 | 1 |
| todowrite | 260 | 150 | 410 | 0 |
| grep | 201 | 186 | 387 | 0 |
| skill | 217 | 76 | 293 | 0 |
| webfetch | 142 | 136 | 278 | 0 |
| write | 122 | 128 | 250 | 0 |
| glob | 85 | 134 | 219 | 0 |
| websearch | 99 | 57 | 156 | 2 |

三个关键事实：

1. **可压缩空间 71% 在 description，而 description 恰恰有语义风险**——
   aixueban 实证：Code Mode 的引导句被截断 ⇒ 照做率 **8/8 掉到 1/8**。
   `execute` 的 1037 字描述里就是这类约束（今天 0 次调用，但不能说它没用）。
2. **参数只占 28.6%**，而我们已经在压（`compact_params` 丢 schema 内 description）⇒ 剩余空间更小。
3. **量级很小**：即使把清单从 6111 压到 ~2400（降 60%），也只省 3700 字 ≈
   提问 205,000 字的 **1.8%**。

### 2.4 而「清单越长越崩」这条规律在我们这儿没有复现

aixueban 实测（同 8 个工具）：清单 1818 字 ⇒ 10/10；4178 字 ⇒ **2/10**。
我们的清单 6111 字**已经远超 4178 那档**，但今天实测 tool_call 率 **84.6%**（88/104），并没有崩。

⇒ 两种可能：上游不同；或者 `POLYMAS_TOOL_ORDER=head`（格式前置）已经对冲掉了。
⇒ 无论哪种，**清单压缩的收益都无法从现有数据判断**，只能 A/B。

## 三、结论与建议（未实现）

1. **不要换协议**。Anthropic 的协议设计确实不同，但我们的卡点是「上游没有原生工具通道」，
   换外壳不解决任何问题。
2. **JSON 合法性这条已经做到位**（网关侧严格校验 + 明确失败）；真正的解法（grammar 约束）我们拿不到。
3. **清单长度这条杠杆现在语义上可行**（defer_loading 不是删工具），
   但收益量级（prompt 的 1.8%）与风险（description 有语义、低频工具可能该用时不会用）
   **都还没被证据支持** ⇒ 建议**先不动**。
4. 如果要试，最小设计是：
   - `POLYMAS_TOOL_TIER=<名单>`：名单内工具给全量定义，其余只给「名字 + 一句话 + 详情怎么要」
   - 配一个按需展开动作（模拟 tool_search）：`{"action":"tool_call","tool":"__tool_help__","arguments":{"name":"execute"}}`，
     网关**拦截不派发**，把完整定义回灌成工具结果
   - ⚠️ 代价：多一轮往返（我们这儿上游静默 17~30 分钟，代价不小）
   - 判据必须打在用户可见结果上：**该用低频工具时有没有用**、非 JSON 率、tool_ok；
     不能用「函数被调用」当判据。
5. 顺带：`input_examples`（工具定义里带示例输入）与我们早就实测的
   「只写规则不给样例 0/3、给一条样例 3/3」方向一致——我们输出格式里已有样例。

## 四、来源

- Anthropic：tool-use/overview、tool-use/define-tools、tool-use/strict-tool-use、
  tool-use/tool-search-tool、tool-use/tool-reference、build-with-claude/structured-outputs、
  build-with-claude/prompt-caching
  （`https://platform.claude.com/docs/en/docs/...md`）
- OpenAI：`https://platform.openai.com/docs/guides/function-calling.md`
- MCP：`https://modelcontextprotocol.io/llms.txt`

## 五、没查证的部分

- 两家 strict/grammar 的**发布时间线**没查（只确认了当前状态与支持模型）。
- OpenAI 侧 `strict` 的完整支持 schema 子集没读（只读了 function-calling 页里的两条硬要求）。
- Anthropic 的 programmatic tool calling（`allowed_callers` 里的 code execution caller）
  只在 tool-reference 的表格里见到名字，**没读细节**。
