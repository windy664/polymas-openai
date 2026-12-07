// tools/ts_calls_text_probe.mjs —— tools/test_calls_keep_text.py 的探针
//
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const allowed = ["read", "write", "shell"];
const specs = new Map([
  ["read", { props: new Map([["filePath", "string"]]), required: ["filePath"] }],
  ["write", { props: new Map([["path", "string"], ["content", "string"]]), required: ["path", "content"] }],
  ["shell", { props: new Map([["command", "string"]]), required: ["command"] }],
]);

const cases = [
  ["只有块", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>'],
  ["正文 + 块", '结论：已经搞定了。\n<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>'],
  ["正文 + 两个块", '先说结论：A 和 B。\n<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>\n<tool name="shell">\n<arg name="command">ls</arg>\n</tool>'],
  ["块 + 尾随正文", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>\n补充一句：文件已读。'],
  ["纯正文", "没有工具调用，就是回答。"],
  ["坏块（拒派）", '<tool name="read">\n<arg name="filePath">a.txt'],
  ["原生信封 + 正文", '这是结论。\n<|open|>tools<|sep|><|open|>call tool="read" index="1"<|sep|><|open|>argument key="filePath" type="string"<|sep|>a.txt<|close|>argument<|sep|><|close|>call<|sep|><|close|>tools<|sep|>'],
];

const out = cases.map(([label, text]) => {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, d, specs);
  return {
    label: label,
    kind: kind,
    n_calls: kind === "calls" ? val.length : 0,
    answer_text: d.answer_text === undefined ? null : d.answer_text,
    broken: d.proto_broken === true,
  };
});

process.stdout.write(JSON.stringify(out) + "\n");
