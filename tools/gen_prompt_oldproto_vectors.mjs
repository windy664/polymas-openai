#!/usr/bin/env node
// tools/gen_prompt_oldproto_vectors.mjs
//
// prompt/oldproto 层的期望表（**由 TS 实现产出**）。
//
// 这一层是「入站清洗」：吞掉旧协议外壳（tool_json / tool:<名字> / <function=…>），
// 但**绝不误伤普通 JSON**。边界全在「body 是不是协议形状」和「围栏是否独占一行」。
// 直接 import 生产在跑的 src/prompt/oldproto.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as op from "../src/prompt/oldproto.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_oldproto_vectors.json", import.meta.url);

// 用字符串拼接构造围栏，避免源码里出现整行 ``` 被其它扫描器误认
const T3 = "\u0060\u0060\u0060";
const F = (info, body) => T3 + info + "\n" + body + "\n" + T3;

const TEXT = [
  { label: "空串", input: "" },
  { label: "普通文本", input: "hello world" },
  { label: "裸 JSON（含 action）", input: '{"action":"final","content":"x"}' },
  { label: "json 围栏（含 action）", input: F("json", '{"action":"final"}') },
  { label: "tool_json 协议块", input: F("tool_json", '{"action":"tool_call","tool":"write","args":{}}') },
  { label: "tool_json 只有 tool", input: F("tool_json", '{"tool":"write"}') },
  { label: "tool_json 普通文本", input: F("tool_json", "just some prose") },
  { label: "tool_json 截断含 action", input: F("tool_json", '{"action":') },
  { label: "tool_json 截断无 action", input: F("tool_json", '{"foo":') },
  { label: "tool_json 后接 json 围栏", input: F("tool_json", '{"a":1}') + "\n" + F("json", '{"b":2}') },
  { label: "tool_json 内层夹 json 围栏（含 action）", input: T3 + "tool_json\n" + '{"action":"x"}' + "\n" + T3 + "json\n" + '{"b":2}' + "\n" + T3 },
  { label: "tool_json 大小写 info", input: T3 + " TOOL_JSON \n" + '{"action":"x"}' + "\n" + T3 },
  { label: "tool_json CRLF", input: T3 + "tool_json\r\n" + '{"action":"x"}' + "\r\n" + T3 + "\r\n" },
  { label: "未闭合 tool_json 含 action", input: "before\n" + T3 + "tool_json\n" + '{"action":"x"' },
  { label: "未闭合 tool_json 无 action", input: "before\n" + T3 + "tool_json\n" + '{"foo":1}' },
  { label: "未闭合 tool_json 单引号 action", input: "before\n" + T3 + "tool_json\n" + "{'action':'x'" },
  { label: "tool:名字 带 dict", input: F("tool:write", '{"path":"x"}') },
  { label: "tool:名字 空 body", input: F("tool:write", "") },
  { label: "tool:名字 非 JSON", input: F("tool:write", "not json") },
  { label: "tool:名字 数组 body", input: F("tool:write", "[]") },
  { label: "tool:名字 含内层围栏", input: F("tool:write", T3 + "json\n{}\n" + T3) },
  { label: "function 标签", input: '<function=write>{"a":1}</function>' },
  { label: "function 标签 + 空壳 tool_call", input: "<tool_call><function=read>zzz</function></tool_call>" },
  { label: "function 未闭合", input: '<function=write>{"a":1}' },
  { label: "混合三种外壳", input: F("tool_json", '{"action":"a"}') + "\n" + F("tool:write", "{}") + "\n" + '<function=read>q</function>' },
  { label: "多个 tool_json", input: F("tool_json", '{"action":"a"}') + "\n中间\n" + F("tool_json", '{"action":"b"}') },
];
const text = TEXT.map((c) => {
  const r = op.stripOldProtocol(c.input);
  return { label: c.label, input: c.input, expect: { out: r.out, n: r.n } };
});

// ── 消息 ───────────────────────────────────────────────────────────────
const load = (o) => {
  const r = pyLoads(JSON.stringify(o));
  if (!r.ok) throw new Error("bad json");
  return r.value;
};
const MSGS = [
  { label: "非 assistant 旧协议", msgs: [{ role: "user", content: F("tool_json", '{"action":"x"}') }] },
  { label: "assistant 旧协议", msgs: [{ role: "assistant", content: F("tool_json", '{"action":"x"}') }] },
  { label: "非 assistant 退化连片", msgs: [{ role: "user", content: "</DSML>\n</DSML>\n</DSML>" }] },
  { label: "assistant 退化连片（不塌陷）", msgs: [{ role: "assistant", content: "</DSML>\n</DSML>\n</DSML>" }] },
  { label: "assistant 合法原生信封", msgs: [{ role: "assistant", content: "<｜DSML｜ calls>\n<｜DSML｜ invoke name=\"read\">\n<｜DSML｜ parameter name=\"path\" string=\"true\">a</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n</｜DSML｜ calls>\n尾" }] },
  { label: "tool 文本", msgs: [{ role: "tool", content: "plain" }] },
  { label: "非 dict 消息", msgs: ["x", 5, null] },
  { label: "未命中原样", msgs: [{ role: "user", content: "hello" }] },
  {
    label: "多模态数组非 assistant",
    msgs: [{ role: "user", content: [{ type: "text", text: "</DSML>\n</DSML>\n</DSML>" }, { type: "image", url: "u" }] }],
  },
  {
    label: "多模态数组旧协议",
    msgs: [{ role: "assistant", content: [{ type: "text", text: F("tool_json", '{"action":"x"}') }, { type: "text", text: "keep" }] }],
  },
  { label: "tool_calls 不动", msgs: [{ role: "assistant", content: F("tool_json", '{"action":"x"}'), tool_calls: [{ id: "1", type: "function" }] }] },
  { label: "多条混合", msgs: [{ role: "assistant", content: F("tool_json", '{"action":"x"}') }, { role: "user", content: "hi" }, { role: "tool", content: "</DSML></DSML></DSML>" }] },
];
const messages = MSGS.map((c) => {
  const msgs = load(c.msgs);
  const r = op.stripOldProtocolMessages(msgs);
  return {
    label: c.label,
    input: JSON.stringify(c.msgs),
    expect: { msgs: r.msgs.map((m) => pyDumps(m)), n: r.n, native: r.native },
  };
});

const doc = { text: text, messages: messages };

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
    console.error("prompt_oldproto 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error("groups: text=" + text.length + " messages=" + messages.length);
