#!/usr/bin/env node
// tools/gen_prompt_kimixtml_vectors.mjs
//
// prompt/kimixtml 层（第一刀：模板常量 + 基础装配）的期望表（**由 TS 实现产出**）。
//
// 这一层是 Kimi K3 官方 encoding_k3.py 的逐条复刻：标签/属性转义/json.dumps 口径
// 差一个字节上游就不认。直接 import 生产在跑的 src/prompt/kimixtml.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as k from "../src/prompt/kimixtml.ts";
import { toolSpecs } from "../src/protocol/tags.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_kimixtml_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};

// ── 1) deepSortValue / jsonCompact ─────────────────────────────────────
const VALUES = [
  null,
  true,
  false,
  0,
  1,
  -3,
  1.5,
  "",
  "hi",
  "必 须",
  "a&b\"c",
  [],
  [3, 1, 2],
  { b: 1, a: 2 },
  { z: { y: 2, x: 1 }, a: [{ d: 4, c: 3 }] },
  { "10": 1, "2": 2, "1": 3 },
  ["🙂", { "😀": 1, "a": 2 }],
];
const jsonCompact = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.jsonCompact(v) };
});
const deepSort = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.jsonCompact(k.deepSortValue(v)) };
});

// ── 2) renderToolDeclare ───────────────────────────────────────────────
const TOOLS = [
  [],
  null,
  "x",
  [{ type: "function", function: { name: "read", parameters: { b: { type: "string" }, a: { type: "integer" } } } }],
  [
    { type: "function", function: { name: "z", parameters: {} } },
    { type: "function", function: { name: "a", parameters: { required: [], properties: {} } } },
  ],
  [{ "必 须": "🙂", a: [3, 1] }],
];
const toolDeclare = TOOLS.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.renderToolDeclare(v) };
});

// ── 3) escapeAttrValue / openTag / closeTag ────────────────────────────
const ESC = ["", "abc", "a&b", 'a"b', "a&b\"c", "<>&\"'", "必须"];
const escape = ESC.map((s) => ({ input: s, expect: k.escapeAttrValue(s) }));

const OPEN_TAGS = [
  { tag: "message", attrs: [] },
  { tag: "message", attrs: [["role", "user"]] },
  { tag: "message", attrs: [["role", "assistant"], ["x", 'a&"b']] },
  { tag: "", attrs: [["k", "v"]] },
];
const openTags = OPEN_TAGS.map((c) => ({
  tag: c.tag,
  attrs: c.attrs,
  expect: k.openTag(c.tag, c.attrs),
}));
const closeTags = ["message", "think", "", "tools"].map((t) => ({ tag: t, expect: k.closeTag(t) }));

// ── 4) messageBlock / kimiSystemNote ───────────────────────────────────
const BLOCKS = [
  { attrs: [], body: "" },
  { attrs: [["role", "user"]], body: "hello" },
  { attrs: [["role", "system"], ["type", "tool-declare"]], body: "x" },
  { attrs: [["role", "tool"], ["tool", 'a&"b'], ["index", "2"]], body: "内容" },
];
const blocks = BLOCKS.map((c) => ({
  attrs: c.attrs,
  body: c.body,
  expect: k.messageBlock(c.attrs, c.body),
}));
const notes = ["", "省略", "[…中间省略 12 字…]"].map((s) => ({ input: s, expect: k.kimiSystemNote(s) }));

// ── 5) xtmlType / xtmlValue ────────────────────────────────────────────
const xtmlType = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.xtmlType(v) };
});
const xtmlValue = VALUES.map((o) => {
  const v = load(o);
  return { input: text(o), expect: k.xtmlValue(v) };
});

// ── 6) parseArgumentsObject ────────────────────────────────────────────
const PARSE_INPUTS = [
  "{}",
  '{ "a" : 1 , "b" : "x" }',
  '{"a":1,"b":"x","c":true,"d":null,"e":[1,2],"f":{"x":1}}',
  '{"a":1e2,"b":-0,"c":1.50,"d":-Infinity,"e":NaN}',
  '{"a": [1, 2] ,"b": {"y": 2}}',
  '{"s":"line\\nquote\\"slash\\\\tab\\t"}',
  '{"u":"\\u4e2d\\u6587"}',
  '{"emoji":"\\ud83d\\ude00"}',
  '{"dup":1,"dup":2}',
  '{"a":1} trailing ignored',
  '{"a":1,"b":2}',
  "[]",
  '"x"',
  "",
  "{",
  '{"a" 1}',
  "{a:1}",
  '{"a":1,}',
  '{"a":}',
  '{"a":01}',
  '{"a":1.}',
  '{"a":.5}',
  '{"a":"unterminated}',
  '{"a":"bad \\q escape"}',
  '{"a":"\\u12"}',
];
const parse = PARSE_INPUTS.map((s) => {
  try {
    return { input: s, ok: true, args: k.parseArgumentsObject(s).map((t) => [t[0], t[1], t[2]]) };
  } catch (e) {
    return { input: s, ok: false, args: null };
  }
});

// ── 7) normalizeToolArguments ──────────────────────────────────────────
const NORM_INPUTS = [
  null,
  {},
  { a: 1, b: "x", c: true, d: null, e: [1, 2], f: { x: 1 } },
  "",
  "not json",
  "[1]",
  '{"a":1,"b":"x"}',
  '{"a":1} trailing',
  5,
  [1],
  true,
];
const norm = NORM_INPUTS.map((o) => {
  const v = load(o);
  try {
    const r = k.normalizeToolArguments(v);
    return { input: text(o), ok: true, args: r.args.map((t) => [t[0], t[1], t[2]]), jsonBlock: r.jsonBlock };
  } catch (e) {
    return { input: text(o), ok: false, args: null, jsonBlock: null };
  }
});

// ── 8) toolCallIdIndex / normalizeToolResultMessages ───────────────────
const IDX_INPUTS = [
  null,
  [],
  "x",
  [null, 5, "s"],
  [{ id: "a" }],
  [{ id: "a" }, { id: "b" }],
  [{ id: "a" }, { id: "a" }],
  [{ id: null }, { id: "a" }],
  [{}, { id: "a" }],
  [{ id: "a", function: { name: "read" } }],
  [{ id: "a", name: "flat" }],
  [{ id: "a", function: {} }],
];
const idIndex = IDX_INPUTS.map((o) => {
  const v = load(o);
  const m = k.toolCallIdIndex(v);
  const entries = Array.from(m.entries()).map(([k, v]) => [k, [v[0], v[1]]]);
  return { input: text(o), expect: entries };
});

const msgs = (...xs) => xs;
const REORDER = [
  { label: "空", input: [] },
  { label: "普通消息", input: [{ role: "user", content: "hi" }] },
  { label: "非 dict", input: ["x", 5, null] },
  {
    label: "顺序正确",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }, { id: "b", function: { name: "write" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "tool", tool_call_id: "b", content: "2" },
    ),
  },
  {
    label: "乱序重排",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }, { id: "b", function: { name: "write" } }] },
      { role: "tool", tool_call_id: "b", content: "2" },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "匹配不全整段不动",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "tool", tool_call_id: "zzz", content: "2" },
    ),
  },
  {
    label: "id 回退 + name 对齐",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", id: "a", content: "1", name: "old" },
      { role: "tool", id: "a", content: "2" },
    ),
  },
  {
    label: "tool_call_id 存在但为 null",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "read" } }] },
      { role: "tool", tool_call_id: null, id: "a", content: "1" },
    ),
  },
  {
    label: "重复 id 取首次",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "first" } }, { id: "a", function: { name: "second" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "assistant 重设索引",
    input: msgs(
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "one" } }] },
      { role: "assistant", tool_calls: [{ id: "a", function: { name: "two" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
    ),
  },
  {
    label: "无 tool_calls 的 assistant",
    input: msgs({ role: "assistant", tool_calls: [] }, { role: "tool", tool_call_id: "a", content: "1" }),
  },
];
const reorder = REORDER.map((c) => {
  const v = load(c.input);
  const r = k.normalizeToolResultMessages(v);
  return { label: c.label, input: text(c.input), expect: { msgs: r.msgs.map((m) => pyDumps(m)), aligned: r.aligned } };
});

// ── 9) renderToolsBlock ────────────────────────────────────────────────
const RENDER_CALLS = [
  [],
  [{ name: "read", args: { path: "/tmp/x" } }],
  [{ name: "write", args: '{"path":"x","content":"y"}' }],
  [{ name: "a", args: null }, { name: "b", args: "" }],
  [{ name: "bad", args: "not json" }],
  [{ name: "n", args: { n: 1.5, b: true, z: null, l: [1, 2] } }],
];
const toolsBlock = RENDER_CALLS.map((calls) => {
  const pyval = (x) => (typeof x === "string" ? x : load(x));
  try {
    const expect = k.renderToolsBlock(calls.map((c) => ({ name: c.name, args: pyval(c.args) })));
    return { calls: text(calls), ok: true, expect };
  } catch (e) {
    return { calls: text(calls), ok: false, expect: null };
  }
});


// ── 10) renderKimiNativeHistory（整段历史）──────────────────────────────
const HIST_TOOLS = [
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
  { type: "function", function: { name: "anytool", description: "任意参数",
    parameters: { type: "object", properties: {}, required: [] } } },
];
const HIST_ALLOWED = ["shell", "write", "probe_tool", "anytool"];
const HIST_SPECS = toolSpecs(load(HIST_TOOLS));
const DECL = [{
  type: "function",
  function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } },
      required: ["command"] } },
}];

const HIST_CASES = [
  {
    label: "最基础 user→assistant(tool_calls)→tool→quest",
    messages: [
      { role: "user", content: "第一句" },
      { role: "assistant", content: "好的", tool_calls: [
        { id: "c1", type: "function", function: { name: "shell",
          arguments: '{"command":"ls -l","timeout":30}' } }] },
      { role: "tool", tool_call_id: "c1", content: "total 0" },
      { role: "user", content: "继续" },
    ],
    lastUser: 3, forwardSystem: false,
  },
  {
    label: "六种参数类型 + 原始 JSON 字面量",
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "c1", type: "function", function: { name: "anytool",
          arguments: '{"s":"x","i":1,"f":1.50,"b":true,"n":null,"l":[1, 2],"o":{"y":2}}' } }] },
      { role: "tool", tool_call_id: "c1", content: "ok" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "工具结果乱序重排",
    messages: [
      { role: "assistant", tool_calls: [
        { id: "a", function: { name: "shell" } },
        { id: "b", function: { name: "write" } }] },
      { role: "tool", tool_call_id: "b", content: "2" },
      { role: "tool", tool_call_id: "a", content: "1" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "think 通道 reasoning_content",
    messages: [
      { role: "assistant", content: "答", reasoning_content: "想一想" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "think 通道回退 reasoning",
    messages: [{ role: "assistant", content: "答", reasoning: "另一个" }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "think 两键都有取第一个",
    messages: [
      { role: "assistant", content: "答", reasoning_content: "第一", reasoning: "第二" },
      { role: "assistant", content: "答2", reasoning_content: "", reasoning: "第二" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "system 不转发时跳过",
    messages: [
      { role: "system", content: "系统" },
      { role: "user", content: "问" },
    ],
    lastUser: 1, forwardSystem: false,
  },
  {
    label: "system 转发时渲染 + name 属性",
    messages: [
      { role: "system", content: "系统", name: "sys" },
      { role: "user", content: "问", name: "u" },
    ],
    lastUser: 1, forwardSystem: true,
  },
  {
    label: "developer 转发 ⇒ 未知角色回落",
    messages: [{ role: "developer", content: "x" }],
    lastUser: -1, forwardSystem: true,
  },
  {
    label: "system 带 tools ⇒ 回落",
    messages: [{ role: "system", content: "x", tools: [1] }],
    lastUser: -1, forwardSystem: true,
  },
  {
    label: "未知角色回落",
    messages: [{ role: "function", content: "x" }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "非 dict 消息回落",
    messages: ["x"],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "纯文本多段直接拼接",
    messages: [{ role: "user", content: [
      { type: "text", text: "甲" }, { type: "text", text: "乙" }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "有 reasoning 时不走拼接快路",
    messages: [{ role: "assistant", content: [
      { type: "text", text: "甲" }, { type: "text", text: "乙" }], reasoning: "r" }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "图片内容回落",
    messages: [{ role: "user", content: [
      { type: "text", text: "x" }, { type: "image_url", image_url: { url: "u" } }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "内容段缺 text 回落",
    messages: [{ role: "user", content: [{ type: "input_audio" }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "内容不是文本回落",
    messages: [{ role: "user", content: 5 }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "内容段不是 dict 回落",
    messages: [{ role: "user", content: ["x"] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "正文协议块可派发 ⇒ 转成调用",
    messages: [
      { role: "assistant",
        content: '先看\n<tool name="shell">\nls\n</tool>\n完毕' },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "正文协议块派发不了 ⇒ 原样保留 + broken",
    messages: [
      { role: "assistant",
        content: '看\n<tool name="rm_rf">\nx\n</tool>\n完毕' },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "tool 名字取不到 ⇒ 回落",
    messages: [{ role: "tool", tool_call_id: "zzz", content: "x" }],
    lastUser: -1, forwardSystem: false,
  },
  {
    // ⚠️ 必须让整段 tool 结果「匹配不全」⇒ normalize 原样不动 ⇒ tool 上没有 tool 属性
    //    ⇒ 才走得到 last_tool_calls 回退（否则重排会先把 tool/name 补上）
    label: "tool 名字从 last_tool_calls 回退",
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "a", function: { name: "write" } },
        { id: "b", function: { name: "shell" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "tool", tool_call_id: "zzz", content: "2" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    // ⚠️ 同样：无 assistant 可对齐 ⇒ 原消息里的 tool/name 都保留 ⇒ 才能分辨优先级
    label: "tool 显式 tool 属性优先",
    messages: [
      { role: "tool", tool_call_id: "zzz", tool: "shell", name: "old", content: "1" },
    ],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "tool_calls 不是数组 ⇒ 回落",
    messages: [{ role: "assistant", content: "", tool_calls: { a: 1 } }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "tool_call 不是 dict ⇒ 回落",
    messages: [{ role: "assistant", content: "", tool_calls: [5] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "tool_call.function 不是 dict ⇒ 回落",
    messages: [{ role: "assistant", content: "", tool_calls: [
      { id: "a", function: 5 }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "tool_call 没有名字 ⇒ 回落",
    messages: [{ role: "assistant", content: "", tool_calls: [
      { id: "a", function: { arguments: "{}" } }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "工具调用参数是数字 ⇒ 抛异常",
    messages: [{ role: "assistant", content: "", tool_calls: [
      { id: "a", function: { name: "anytool", arguments: 5 } }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "扁平工具调用（无 function 包层）",
    messages: [{ role: "assistant", content: "", tool_calls: [
      { id: "a", name: "anytool", arguments: '{"x":1}' }] }],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "空历史 + 工具声明",
    messages: [],
    lastUser: -1, forwardSystem: false, tools: DECL,
  },
  {
    label: "空历史无工具声明 ⇒ 空数组",
    messages: [],
    lastUser: -1, forwardSystem: false,
  },
  {
    label: "声明块排在所有消息之前",
    messages: [
      { role: "user", content: "问" },
      { role: "assistant", content: "答", tool_calls: [
        { id: "a", function: { name: "anytool", arguments: "{}" } }] },
      { role: "tool", tool_call_id: "a", content: "r" },
    ],
    lastUser: 0, forwardSystem: false, tools: DECL,
  },
  {
    label: "每个 assistant 重置 tool 序号",
    messages: [
      { role: "assistant", content: "", tool_calls: [
        { id: "a", function: { name: "anytool" } }] },
      { role: "tool", tool_call_id: "a", content: "1" },
      { role: "assistant", content: "", tool_calls: [
        { id: "b", function: { name: "anytool" } }] },
      { role: "tool", tool_call_id: "b", content: "2" },
    ],
    lastUser: -1, forwardSystem: false,
  },
];
const history = HIST_CASES.map((c) => {
  const d = {};
  let blocks = null;
  let err = null;
  try {
    blocks = k.renderKimiNativeHistory(
      load(c.messages), c.lastUser, c.forwardSystem, HIST_ALLOWED, HIST_SPECS, d,
      c.tools === undefined ? null : load(c.tools));
  } catch (e) {
    err = String(e && e.message ? e.message : e);
  }
  return {
    label: c.label,
    messages: text(c.messages),
    lastUser: c.lastUser,
    forwardSystem: c.forwardSystem,
    tools: c.tools === undefined ? null : text(c.tools),
    blocks: blocks,
    diag: JSON.stringify(d),
    err: err,
  };
});

const doc = {
  consts: {
    XTML_OPEN: k.XTML_OPEN,
    XTML_CLOSE: k.XTML_CLOSE,
    XTML_SEP: k.XTML_SEP,
    XTML_EOM: k.XTML_EOM,
  },
  jsonCompact: jsonCompact,
  deepSort: deepSort,
  toolDeclare: toolDeclare,
  escape: escape,
  openTags: openTags,
  closeTags: closeTags,
  blocks: blocks,
  notes: notes,
  xtmlType: xtmlType,
  xtmlValue: xtmlValue,
  parse: parse,
  norm: norm,
  idIndex: idIndex,
  reorder: reorder,
  toolsBlock: toolsBlock,
  history: history,
  histTools: text(HIST_TOOLS),
};

const body = JSON.stringify(doc, null, 2) + "\n";

if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("prompt_kimixtml 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: jsonCompact=" + jsonCompact.length + " deepSort=" + deepSort.length +
  " toolDeclare=" + toolDeclare.length + " escape=" + escape.length +
  " openTags=" + openTags.length + " closeTags=" + closeTags.length +
  " blocks=" + blocks.length + " notes=" + notes.length +
  " xtmlType=" + xtmlType.length + " xtmlValue=" + xtmlValue.length +
  " history=" + history.length,
);
