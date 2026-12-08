// tools/ts_repair_probe.mjs —— tools/test_proto_repair.py 的探针
//
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe } from "../src/protocol/index.ts";
import { normalizeProtoTokens, repairTrailingBlock } from "../src/protocol/repair.ts";
import { protoRepairModeOf } from "../src/prompt/switches.ts";

const allowed = ["read", "write", "shell", "todowrite"];
const specs = new Map([
  ["read", { props: new Map([["filePath", "string"]]), required: ["filePath"] }],
  ["write", { props: new Map([["path", "string"], ["content", "string"]]), required: ["path", "content"] }],
  ["shell", { props: new Map([["command", "string"]]), required: ["command"] }],
  ["todowrite", { props: new Map([["todos", "array"]]), required: ["todos"] }],
]);

const out = {};

// ── A 类：全角官方 token 归一化（纯函数）──
out.normalize = [
  ["正文全角不动", "这是正文里的全角｜符号，不该动"],
  ["<｜ 还原", "<｜close｜>argument"],
  ["｜> 还原", "<|open|>x｜>"],
  ["孤立全角不动", "a｜b"],
].map(([label, text]) => {
  const r = normalizeProtoTokens(text);
  return { label: label, n: r.n, text: r.text };
});

// ── B 类：repairTrailingBlock（纯函数）──
out.trailing = [
  ["B1 只缺块收尾", '<tool name="read">\n<arg name="filePath">a.txt</arg>'],
  ["B2 末尾参数值是完整 JSON", '<tool name="todowrite">\n<arg name="todos">[{"content":"x","status":"pending"}]'],
  ["B2 值不是 JSON", '<tool name="shell">\n<arg name="command">date +%F'],
  ["B3 开标签缺 >", '<tool name="todowrite">\n<argument key="todos" type="array"[{"content":"x","status":"pending"}]'],
  ["中间参数没收尾", '<tool name="write">\n<arg name="path">a.txt\n<arg name="content">hi</arg>'],
  ["中间参数值是 JSON 但后面还有参数", '<tool name="write">\n<arg name="path">{"a":1}\n<arg name="content">hi</arg>'],
  ["收尾后还有正文", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n后面还有正文'],
  ["块已收尾", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>'],
  ["没有块", "就是普通正文"],
  ["没有参数", '<tool name="read">'],
].map(([label, text]) => {
  const r = repairTrailingBlock(text);
  return {
    label: label,
    fixedTags: r.fixedTags,
    closedArgs: r.closedArgs,
    closedBlocks: r.closedBlocks,
    changed: r.text !== text,
  };
});

// ── 真解析器：开关 off / on ──
function parseRow(label, text) {
  const row = { label: label };
  for (const repair of [false, true]) {
    const d = {};
    const [kind, val] = parseAgentReplySafe(text, allowed, d, specs, repair);
    const key = repair ? "on" : "off";
    row[key] = {
      kind: kind,
      n: kind === "calls" ? val.length : 0,
      names: kind === "calls" ? val.map((x) => x[0]) : [],
      broken: d.proto_broken === true,
      shape: d.proto_shape === undefined ? null : d.proto_shape,
      normalized: d.proto_normalized === undefined ? null : d.proto_normalized,
      repaired: d.proto_repaired === undefined ? null : d.proto_repaired,
    };
  }
  return row;
}

out.parsed = [
  ["B1 只缺块收尾", '<tool name="read">\n<arg name="filePath">a.txt</arg>'],
  ["B2 末尾参数值是完整 JSON", '<tool name="todowrite">\n<arg name="todos">[{"content":"x","status":"pending"}]'],
  ["B2 值不是 JSON", '<tool name="shell">\n<arg name="command">date +%F'],
  ["B3 开标签缺 >", '<tool name="todowrite">\n<argument key="todos" type="array"[{"content":"x","status":"pending"}]'],
  ["中间参数没收尾", '<tool name="write">\n<arg name="path">a.txt\n<arg name="content">hi</arg>'],
  ["中间参数值是 JSON 但后面还有参数", '<tool name="write">\n<arg name="path">{"a":1}\n<arg name="content">hi</arg>'],
  ["收尾后还有正文", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n后面还有正文'],
  ["正常调用", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>'],
].map(([label, text]) => parseRow(label, text));

// ── 真实生产答复（fixture）──
const fx = (name) => readFileSync(new URL("../tools/fixtures/proto_repair/" + name, import.meta.url), "utf8");
out.real = [
  ["真实 kimi 全角收尾", fx("real_kimi_fullwidth_close.txt")],
  ["真实 todowrite 缺 >", fx("real_todowrite_missing_gt.txt")],
].map(([label, text]) => parseRow(label, text));

// ⭐ 开关 POLYMAS_PROTO_REPAIR 的三态解析（对照臂）
out.modes = {
  "": protoRepairModeOf({}),
  "on": protoRepairModeOf({ POLYMAS_PROTO_REPAIR: "on" }),
  "ab": protoRepairModeOf({ POLYMAS_PROTO_REPAIR: "ab" }),
  "1": protoRepairModeOf({ POLYMAS_PROTO_REPAIR: "1" }),
  "junk": protoRepairModeOf({ POLYMAS_PROTO_REPAIR: "junk" }),
};

process.stdout.write(JSON.stringify(out) + "\n");
