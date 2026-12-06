// tools/ts_tag_proto_probe.mjs —— tools/test_tag_proto.py 的探针（协议 v2：<tool> 标签 + 自由文本参数）
// 打印提示词 + 固定输入的解析结果；**期望值全部硬编码在 py 判据里**（纪律①）。
import { toolInstructions } from "../src/prompt/instructions.ts";
import { parseAgentReplySafe, toolSpecs } from "../src/protocol/index.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" } }, required: ["command"] } } },
  { type: "function", function: { name: "write", description: "写文件",
    parameters: { type: "object", properties: {
      filePath: { type: "string" }, content: { type: "string" },
      lines: { type: "array", items: { type: "string" } },
      n: { type: "integer" }, ok: { type: "boolean" } },
      required: ["filePath", "content"] } } },
  // ⭐ 多参数但**只有一个必填**（opencode 的 read 就是这个形状）
  { type: "function", function: { name: "read", description: "读文件",
    parameters: { type: "object", properties: {
      path: { type: "string" }, offset: { type: "integer" }, limit: { type: "integer" } },
      required: ["path"] } } },
];
const ALLOWED = ["shell", "write", "read"];

const SINGLE = "<tool name=\"shell\">\ndate '+now'\necho \"hi\"\n</tool>";
const MULTI = "<tool name=\"write\">\n<arg name=\"filePath\">/tmp/a.txt</arg>\n"
  + "<arg name=\"content\">第一行\n含 \"引号\" 和 \\ 反斜杠</arg>\n</tool>";
const TYPED = "<tool name=\"write\">\n<arg name=\"filePath\">/a</arg>\n<arg name=\"content\">c</arg>\n"
  + "<arg name=\"lines\">[\"x\",\"y\"]</arg>\n<arg name=\"n\">42</arg>\n<arg name=\"ok\">true</arg>\n</tool>";
const UNCLOSED = "<tool name=\"shell\">\nrm -rf /tmp/x";
const REJECTED = "<tool name=\"nope\">\nls\n</tool>";
const AMBIGUOUS = "<tool name=\"write\">\n整段内容\n</tool>";
const TWO = "<tool name=\"shell\">\nls\n</tool>\n<tool name=\"shell\">\ndf\n</tool>";
const PROSE = "## 结论\n已经弄好了。";
const PROSE_MENTION = "我打算用 <tool name=\"shell\"> 来说明这件事。";
// ⭐ 2026-12-06 冒烟 A4 抓到后补的三种兜底
const ATTRS = "<tool name=\"read\" path=\"/a.txt\">\n</tool>";
const JSON_BODY = "<tool name=\"write\">\n{\"filePath\": \"/a\", \"content\": \"c\"}\n</tool>";
const SINGLE_REQ = "<tool name=\"read\">\n/a.txt\n</tool>";
const UNKNOWN_KEYS = "<tool name=\"read\">\n{\"nope\": 1}\n</tool>";
// ⭐ 2026-12-06 full 冒烟（run 47653172287）抓到的**真形状**：结束标签被写成 </argument>
const ARG_VARIANT = "<tool name=\"write\">\n<arg name=\"filePath\">/tmp/a.txt</argument>\n"
  + "<arg name=\"content\">第一行\n第二行</argument>\n</tool>";

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }
const specs = toolSpecs(parsed.value);

function parse(text) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, ALLOWED, d, specs);
  return { kind: kind, val: val, diag: d };
}

process.stdout.write(JSON.stringify({
  prompt: toolInstructions(parsed.value),
  single: parse(SINGLE),
  multi: parse(MULTI),
  typed: parse(TYPED),
  unclosed: parse(UNCLOSED),
  rejected: parse(REJECTED),
  ambiguous: parse(AMBIGUOUS),
  two: parse(TWO),
  prose: parse(PROSE),
  prose_mention: parse(PROSE_MENTION),
  attrs: parse(ATTRS),
  json_body: parse(JSON_BODY),
  single_req: parse(SINGLE_REQ),
  unknown_keys: parse(UNKNOWN_KEYS),
  arg_variant: parse(ARG_VARIANT),
}));