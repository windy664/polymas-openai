// tools/ts_native_proto_probe.mjs —— tools/test_native_proto.py 的探针
// 打印各家**原生工具调用信封**的解析结果 + 入站清洗结果；
// **期望值全部硬编码在 py 判据里**（纪律①），这里只负责喂输入、吐 JSON。
//
// 形状依据（不许凭印象改）：
//   · DSML      ← 生产实测字节（trace 2026-12-06 23:34:03，deepseek-v4.1-flash 自发吐的）
//   · Kimi XTML ← moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py
//   · GLM       ← zai-org/GLM-5.3 / 5.2 / 5.3-Flash 的 chat_template.jinja
//   · Qwen      ← Qwen/Qwen3.8-2.4T-A95B / Flash-Next / 27B 的 chat_template.jinja
import { parseAgentReplySafe, toolSpecs } from "../src/protocol/index.ts";
import { stripNativeEnvelopes } from "../src/protocol/native.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const TOOLS = [
  { type: "function", function: { name: "run_code", description: "跑代码",
    parameters: { type: "object", properties: { code: { type: "string" }, description: { type: "string" } },
      required: ["code"] } } },
  { type: "function", function: { name: "probe_tool", description: "探针",
    parameters: { type: "object", properties: { message: { type: "string" } }, required: ["message"] } } },
  { type: "function", function: { name: "count_tool", description: "计数",
    parameters: { type: "object", properties: { n: { type: "integer" } }, required: ["n"] } } },
  { type: "function", function: { name: "shell", description: "跑命令",
    parameters: { type: "object", properties: { command: { type: "string" }, timeout: { type: "integer" } },
      required: ["command"] } } },
];
const ALLOWED = ["run_code", "probe_tool", "count_tool", "shell"];

const B = "\uFF5C\uFF5C";
const DSML = "<" + B + "DSML" + B + " calls>\n"
  + "<" + B + "DSML" + B + " invoke name=\"run_code\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</" + B + "DSML" + B + " parameter>\n"
  + "<" + B + "DSML" + B + " parameter name=\"description\" string=\"true\">读取</" + B + "DSML" + B + " parameter>\n"
  + "</" + B + "DSML" + B + " invoke>\n</" + B + "DSML" + B + " calls>";
const DSML_TRUNC = "<" + B + "DSML" + B + " calls>\n<" + B + "DSML" + B + " invoke name=\"run_code\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"code\" string=\"true\">const r = 1;";
const DSML_REJECTED = "<" + B + "DSML" + B + " calls>\n<" + B + "DSML" + B + " invoke name=\"rm_rf\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"path\" string=\"true\">/</" + B + "DSML" + B + " parameter>\n"
  + "</" + B + "DSML" + B + " invoke>\n</" + B + "DSML" + B + " calls>";

const O = "<|open|>", C = "<|close|>", S = "<|sep|>";
const XTML_STR = O + "tools" + S + O + "call tool=\"probe_tool\" index=\"1\"" + S
  + O + "argument key=\"message\" type=\"string\"" + S + "hello" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
const XTML_NUM = O + "tools" + S + O + "call tool=\"count_tool\" index=\"1\"" + S
  + O + "argument key=\"n\" type=\"number\"" + S + "42" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
const XTML_JSON = O + "tools" + S + O + "call tool=\"run_code\" index=\"1\"" + S
  + O + "json type=\"object\"" + S + "{\"code\": \"const r = 1;\", \"description\": \"读取\"}" + C + "json" + S
  + C + "call" + S + C + "tools" + S;
const XTML_TRUNC = O + "tools" + S + O + "call tool=\"probe_tool\" index=\"1\"" + S
  + O + "argument key=\"message\" type=\"string\"" + S + "hel";
const XTML_REJECTED = O + "tools" + S + O + "call tool=\"rm_rf\" index=\"1\"" + S
  + O + "argument key=\"path\" type=\"string\"" + S + "/" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
// ⭐ 生产实证（kimi-k3.1-pro 2026-12-07 00:48:28）：argument 开标签的分隔符被写坏成
//    |sep|> / ||sep|>（闭标签的 <|sep|> 全对）⇒ 必须照样解出参数，不许派发空参数
const XTML_BADSEP = O + "tools" + S
  + O + "call tool=\"probe_tool\" index=\"1\"" + S
  + O + "argument key=\"message\" type=\"string\"|sep|>hello" + C + "argument" + S
  + C + "call" + S
  + O + "call tool=\"count_tool\" index=\"2\"" + S
  + O + "argument key=\"n\" type=\"number\"||sep|>42" + C + "argument" + S
  + C + "call" + S
  + C + "tools" + S;
// ⭐ 生产实证（kimi 2026-12-07 00:49:53 / 00:52:22）：属性值的**收尾引号被吞**
//    （type="string<|sep|> —— 少一个 "）⇒ 必须照样解出参数
const XTML_BADQUOTE = O + "tools" + S + O + "call tool=\"probe_tool\" index=\"1\"" + S
  + O + "argument key=\"message\" type=\"string" + S + "hello" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
// 两种坏法同时出现（引号被吞 + 分隔符写成 ||sep|>）⇒ 照样要解出来
const XTML_BADBOTH = O + "tools" + S + O + "call tool=\"count_tool\" index=\"1\"" + S
  + O + "argument key=\"n\" type=\"number\"||sep|>42" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
// 声明了 argument、但坏到连容忍正则都认不出（分隔符整个没了）⇒ 必须**拒绝派发**
const XTML_ARGLOST = O + "tools" + S + O + "call tool=\"probe_tool\" index=\"1\"" + S
  + O + "argument key=\"message\" type=\"string\" 坏掉的分隔符 hello" + C + "argument" + S
  + C + "call" + S + C + "tools" + S;
// 一个参数都没给，但 schema 要求必填 ⇒ 必须**拒绝派发**（客户端只会报 Missing key）
const XTML_NOARGS = O + "tools" + S + O + "call tool=\"shell\" index=\"1\"" + S
  + C + "call" + S + C + "tools" + S;
// 没有 call 的 XTML（普通回答结构）⇒ 一个字节都不许动
const XTML_PLAIN = O + "message role=\"assistant\"" + S + O + "response" + S + "你好" + C + "response" + S + "<|end_of_msg|>";

const TC = "<" + "tool_call>", TCE = "</" + "tool_call>";
const GLM = TC + "probe_tool<arg_key>message</arg_key><arg_value>hello</arg_value>" + TCE;
const GLM_TRUNC = TC + "probe_tool<arg_key>message</arg_key><arg_value>hel";
const QWEN = TC + "\n<function=probe_tool>\n<parameter=message>\nhello\n</parameter>\n</function>\n" + TCE;
const QWEN_TRUNC = TC + "\n<function=probe_tool>\n<parameter=message>\nhel";

const PROSE_TOOLCALL = "你可以写 " + TC + " 这个标签，或者直接写 " + TC + "run_code 也行。这里只是说明格式。";
const TOOL_NORMAL = "<tool name=\"probe_tool\">\n<arg name=\"message\">hello</arg>\n</tool>";
// 生产实证（kimi-k3.1-pro 00:16:39）：参数标签漂移成 <argument key=…>
const ARG_DRIFT = "<tool name=\"shell\">\n<argument key=\"command\">date\nset -u</argument>\n<argument key=\"timeout\">600000</argument>\n</tool>";

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }
const specs = toolSpecs(parsed.value);

function parse(text) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, ALLOWED, d, specs);
  return { kind: kind, val: val, diag: d };
}

function strip(text) {
  const r = stripNativeEnvelopes(text);
  return { n: r.n, out: r.out, same: r.out === text };
}

process.stdout.write(JSON.stringify({
  dsml: parse(DSML),
  dsml_trunc: parse(DSML_TRUNC),
  dsml_rejected: parse(DSML_REJECTED),
  xtml_str: parse(XTML_STR),
  xtml_num: parse(XTML_NUM),
  xtml_json: parse(XTML_JSON),
  xtml_trunc: parse(XTML_TRUNC),
  xtml_rejected: parse(XTML_REJECTED),
  xtml_badsep: parse(XTML_BADSEP),
  xtml_badquote: parse(XTML_BADQUOTE),
  xtml_badboth: parse(XTML_BADBOTH),
  xtml_arglost: parse(XTML_ARGLOST),
  xtml_noargs: parse(XTML_NOARGS),
  xtml_plain: parse(XTML_PLAIN),
  glm: parse(GLM),
  glm_trunc: parse(GLM_TRUNC),
  qwen: parse(QWEN),
  qwen_trunc: parse(QWEN_TRUNC),
  prose_toolcall: parse(PROSE_TOOLCALL),
  tool_normal: parse(TOOL_NORMAL),
  arg_drift: parse(ARG_DRIFT),
  strip_xtml: strip(XTML_STR),
  strip_plain: strip(XTML_PLAIN),
  strip_prose: strip(PROSE_TOOLCALL),
}));
