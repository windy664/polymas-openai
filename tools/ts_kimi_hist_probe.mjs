// tools/ts_kimi_hist_probe.mjs —— tools/test_kimi_native_hist.py 的探针
//
// 把一组**合成**历史消息喂给 renderKimiNativeHistory / buildAgentQuestion，
// 把 blocks / diag / round-trip（解析器读回）/ 开关臂 吐成 JSON。
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法（node 不做类型剥离）。
import { pyLoads } from "../src/protocol/pyjson.ts";
import { toolSpecs, extractTagCalls, stripSpans } from "../src/protocol/tags.ts";
import { extractNativeCalls } from "../src/protocol/native.ts";
import { renderKimiNativeHistory } from "../src/prompt/kimixtml.ts";
import { buildAgentQuestion } from "../src/prompt/build.ts";
import { kimiNativeHistoryArm, kimiNativeHistoryModeOf } from "../src/prompt/switches.ts";

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: {
      command: { type: "string" }, timeout: { type: "number" },
      background: { type: "boolean" } }, required: ["command"] } } },
  { type: "function", function: { name: "write", description: "写文件",
    parameters: { type: "object", properties: {
      path: { type: "string" }, content: { type: "string" } },
      required: ["path", "content"] } } },
  { type: "function", function: { name: "probe_tool", description: "探针",
    parameters: { type: "object", properties: { message: { type: "string" } },
      required: ["message"] } } },
  // ⭐ 无必填参数的工具：专门给「六种参数类型」用例做 round-trip（否则解析器的
  //    必填安全网会拒派，round-trip 就验不到参数是否被读回来）
  { type: "function", function: { name: "anytool", description: "任意参数",
    parameters: { type: "object", properties: {}, required: [] } } },
];

const ALLOWED = ["shell", "write", "probe_tool", "anytool"];

function load(obj) {
  const r = pyLoads(JSON.stringify(obj));
  if (!r.ok) { process.stderr.write("探针输入 JSON 解析失败\n"); process.exit(3); }
  return r.value;
}
const toolsV = load(TOOLS);
const specs = toolSpecs(toolsV);

function call(name, messages, lastUser, forwardSystem) {
  const msgs = load(messages);
  const diag = {};
  let blocks = null;
  let err = "";
  try {
    blocks = renderKimiNativeHistory(msgs, lastUser, forwardSystem, ALLOWED, specs, diag);
  } catch (e) {
    err = String(e && e.message ? e.message : e);
  }
  const joined = blocks === null ? "" : blocks.join("");
  const rt = extractNativeCalls(joined, ALLOWED, specs, {});
  return {
    blocks: blocks,
    diag: diag,
    err: err,
    joined: joined,
    roundtrip: { calls: rt.calls, blocked: rt.blocked, families: rt.families },
  };
}

// ── 用例 ────────────────────────────────────────────────────────────────
const CASES = {
  // ① 最基础：user → assistant(正文+tool_calls) → tool → quest
  basic: {
    messages: [
      { role: "user", content: "第一句" },
      { role: "assistant", content: "好的", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell",
          arguments: '{"command":"ls -l","timeout":30}' } } ] },
      { role: "tool", tool_call_id: "c1", content: "total 0" },
      { role: "user", content: "继续" },
    ],
    lastUser: 3, forwardSystem: false,
  },
  // ② 六种参数类型 + **原始 JSON 字面量**保留
  arg_types: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "anytool",
          arguments: '{"s":"hi","n":1e2,"b":true,"z":null,"o":{"a":1},"arr":[1,2]}' } } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ③ 参数不是合法 JSON 对象 ⇒ 整块 <json type="object">
  json_block: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell", arguments: "不是 JSON" } } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ④ 空参数 / 缺参数 ⇒ 没有 argument 也没有 json 块
  empty_args: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell", arguments: "" } },
        { id: "c2", type: "function", function: { name: "probe_tool" } } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑤ 工具结果乱序 ⇒ 按 tool_call_id 匹配的位置重排 + 名字对齐
  reorder: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell", arguments: '{"command":"a"}' } },
        { id: "c2", type: "function", function: { name: "write", arguments: '{"path":"p","content":"c"}' } } ] },
      { role: "tool", tool_call_id: "c2", content: "写好了" },
      { role: "tool", tool_call_id: "c1", content: "跑完了" },
      { role: "user", content: "继续" },
    ],
    lastUser: 3, forwardSystem: false,
  },
  // ⑯ 工具结果自带**过期**的 name ⇒ 匹配到的调用是权威（官方：名字必须对齐成匹配到的函数名）
  stale_name_aligned: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell", arguments: '{"command":"a"}' } },
        { id: "c2", type: "function", function: { name: "write", arguments: '{"path":"p","content":"c"}' } } ] },
      { role: "tool", tool_call_id: "c1", name: "write", content: "跑完了" },
      { role: "tool", tool_call_id: "c2", name: "shell", content: "写好了" },
      { role: "user", content: "继续" },
    ],
    lastUser: 3, forwardSystem: false,
  },
  // ⑥ 一段匹配不全 ⇒ **整段原样不动**（名字用消息自带的 name）
  unresolved_run: {
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell", arguments: '{"command":"a"}' } } ] },
      { role: "tool", tool_call_id: "zzz", name: "write", content: "A" },
      { role: "tool", tool_call_id: "c1", name: "shell", content: "B" },
      { role: "user", content: "继续" },
    ],
    lastUser: 3, forwardSystem: false,
  },
  // ⑦ 工具名解析不出来 ⇒ 官方抛 ⇒ 退回 legacy
  tool_name_unresolvable: {
    messages: [
      { role: "tool", tool_call_id: "x", content: "孤儿工具结果" },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑧ 属性值转义（只有 & 与 "）
  attr_escape: {
    messages: [
      { role: "user", name: 'a&b"c', content: "带名字的用户" },
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: 'we&ird"tool', arguments: "{}" } } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 2, forwardSystem: false,
  },
  // ⑨ think 通道：有 reasoning_content 就填，没有就空
  think: {
    messages: [
      { role: "assistant", content: "答", reasoning_content: "想一下" },
      { role: "assistant", content: "答2", reasoning: "" },
      { role: "user", content: "继续" },
    ],
    lastUser: 2, forwardSystem: false,
  },
  // ⑩ 未知 role（官方抛）⇒ 退回 legacy；不转发 system 时直接跳过
  unknown_role_forward: {
    messages: [
      { role: "developer", content: "开发者设定" },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: true,
  },
  unknown_role_skipped: {
    messages: [
      { role: "developer", content: "开发者设定" },
      { role: "system", content: "系统设定" },
      { role: "user", content: "继续" },
    ],
    lastUser: 2, forwardSystem: false,
  },
  // ⑪ 图片内容 ⇒ 我们不支持 ⇒ 退回 legacy
  image_content: {
    messages: [
      { role: "user", content: [ { type: "image_url", image_url: { url: "http://x/y.png" } } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑫ 纯文本多段 content ⇒ 官方是**直接拼接**（不是换行）
  text_parts: {
    messages: [
      { role: "user", content: [ { type: "text", text: "甲" }, { type: "text", text: "乙" } ] },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑬ 历史正文里的 <tool> 块 ⇒ 转成原生调用块
  content_convert: {
    messages: [
      { role: "assistant", content: "我先看看\n<tool name=\"shell\">\n<arg name=\"command\">ls</arg>\n</tool>" },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑭ 历史正文里的**坏块** ⇒ 原样保留（不吞并）
  content_broken_kept: {
    messages: [
      { role: "assistant", content: "我先看看\n<tool name=\"shell\">\n<arg name=\"command\">ls" },
      { role: "user", content: "继续" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  // ⑮ 裁剪：消息边界原子 + 省略提示用 system 消息块
  clip: {
    messages: [
      { role: "user", content: "头".repeat(80) },
      { role: "user", content: "中".repeat(80) },
      { role: "user", content: "中2".repeat(80) },
      { role: "user", content: "尾".repeat(80) },
      { role: "user", content: "继续" },
    ],
    lastUser: 4, forwardSystem: false,
  },
};

const out = { cases: {}, builds: {}, arms: {}, modes: {} };
for (const name of Object.keys(CASES)) {
  const c = CASES[name];
  out.cases[name] = call(name, c.messages, c.lastUser, c.forwardSystem);
}

// ── buildAgentQuestion 集成 ──────────────────────────────────────────────
const basicMsgs = load(CASES.basic.messages);
out.builds.legacy_off = buildAgentQuestion(basicMsgs, toolsV, "继续", false, "", "kimi", {});
out.builds.native_on = buildAgentQuestion(basicMsgs, toolsV, "继续", false, "", "kimi", {
  kimiNativeHistory: true, allowed: ALLOWED, specs: specs, diag: {},
});
out.builds.native_wrong_family = buildAgentQuestion(basicMsgs, toolsV, "继续", false, "", "deepseek", {
  kimiNativeHistory: true, allowed: ALLOWED, specs: specs, diag: {},
});
// 末条是 tool ⇒ 原生模式不再重复「上一步的工具返回」正文
const tailMsgs = load([
  { role: "user", content: "第一句" },
  { role: "assistant", content: "", tool_calls: [
    { id: "c1", type: "function", function: { name: "shell", arguments: '{"command":"ls"}' } } ] },
  { role: "tool", tool_call_id: "c1", content: "total 0" },
]);
out.builds.tooltail_native = buildAgentQuestion(tailMsgs, toolsV, "第一句", false, "", "kimi", {
  kimiNativeHistory: true, allowed: ALLOWED, specs: specs, diag: {},
});
out.builds.tooltail_legacy = buildAgentQuestion(tailMsgs, toolsV, "第一句", false, "", "kimi", {});

// 裁剪走 build（POLYMAS_MAX_CONTEXT_CHARS 生效）
process.env["POLYMAS_MAX_CONTEXT_CHARS"] = "400";
const clipMsgs = load(CASES.clip.messages);
out.builds.clip_native = buildAgentQuestion(clipMsgs, toolsV, "继续", false, "", "kimi", {
  kimiNativeHistory: true, allowed: ALLOWED, specs: specs, diag: {},
});
delete process.env["POLYMAS_MAX_CONTEXT_CHARS"];

// ── 开关 ────────────────────────────────────────────────────────────────
function arms(envVal, n) {
  const env = envVal === null ? {} : { POLYMAS_KIMI_NATIVE_HISTORY: envVal };
  const seq = [];
  for (let i = 0; i < n; i++) seq.push(kimiNativeHistoryArm(env));
  return seq;
}
out.arms.off = arms(null, 3);
out.arms.on = arms("on", 3);
out.arms.ON = arms("ON", 2);
out.arms.junk = arms("junk", 2);
out.arms.ab = arms("ab", 4);
out.modes = {
  empty: kimiNativeHistoryModeOf({}),
  on: kimiNativeHistoryModeOf({ POLYMAS_KIMI_NATIVE_HISTORY: "on" }),
  one: kimiNativeHistoryModeOf({ POLYMAS_KIMI_NATIVE_HISTORY: "1" }),
  ab: kimiNativeHistoryModeOf({ POLYMAS_KIMI_NATIVE_HISTORY: "ab" }),
  junk: kimiNativeHistoryModeOf({ POLYMAS_KIMI_NATIVE_HISTORY: "junk" }),
};

// ⭐ 2026-12-07 官方 tool-declare（encoding_k3.py 的 _render_tool_declare）：
//    tools 先 deep_sort_dict，再在**所有消息之前**输出一条
//    <|open|>message role="system" type="tool-declare"<|sep|># Tools … <|close|>message<|sep|><|end_of_msg|>
const DECL_TOOLS = load([{
  type: "function",
  function: {
    name: "shell",
    description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } }, required: ["command"] },
  },
}]);
{
  const msgs = load([{ role: "user", content: "第一句" }]);
  const diag = {};
  const blocks = renderKimiNativeHistory(msgs, -1, true, ALLOWED, specs, diag, DECL_TOOLS);
  out.declare = { blocks: blocks, diag: diag };
  // 没有历史也要给声明块（官方在渲染消息之前就输出它）
  const d2 = {};
  const b2 = renderKimiNativeHistory(load([]), -1, true, ALLOWED, specs, d2, DECL_TOOLS);
  out.declare_only = { blocks: b2, diag: d2 };
}
process.stdout.write(JSON.stringify(out));
