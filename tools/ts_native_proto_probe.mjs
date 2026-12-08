// tools/ts_native_proto_probe.mjs —— tools/test_native_proto.py 的探针
// 打印各家**原生工具调用信封**的解析结果 + 入站清洗结果；
// **期望值全部硬编码在 py 判据里**（纪律①），这里只负责喂输入、吐 JSON。
//
// 形状依据（不许凭印象改）：
//   · DSML      ← deepseek-ai/DeepSeek-V4.1-Flash 的 chat_template.jinja + encoding/encoding.py
//                 （dsml_token="｜DSML｜" 单竖线；标签名带前导空格 " calls"/" invoke"/" parameter"）
//                 ⚠️ 以前写的是「生产实测字节」＝**我们自己教出来的双竖线** ⇒ 依据是错的，已纠正
//   · Kimi XTML ← moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py（渲染规则）+ tokenizer_config.json
//                 （<|open|>/<|close|>/<|sep|> 的 special 都是 **false** ⇒ 生成侧是普通文本，
//                  模型可能写残 ⇒ 解析必须容忍；官方仓库**没有**解析器，规则得我们自己按文法写）
//   · GLM       ← zai-org/GLM-5.3 / 5.2 / 5.3-Flash 的 chat_template.jinja
//   · Qwen      ← Qwen/Qwen3.8-2.4T-A95B / Flash-Next / 27B 的 chat_template.jinja
import { parseAgentReplySafe, toolSpecs, traceTagOf } from "../src/protocol/index.ts";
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
    parameters: { type: "object", properties: { command: { type: "string" }, workdir: { type: "string" }, timeout: { type: "integer" } },
      required: ["command"] } } },
  // ⭐ 官方文法正向样本用：故意不声明 properties/required（走 coerce 的 "any" 分支）
  { type: "function", function: { name: "types_tool", description: "类型覆盖",
    parameters: { type: "object", properties: {}, required: [] } } },
  { type: "function", function: { name: "a&b", description: "工具名带 &（测属性转义还原）",
    parameters: { type: "object", properties: {}, required: [] } } },
];
const ALLOWED = ["run_code", "probe_tool", "count_tool", "shell", "types_tool", "a&b"];

// ⭐⭐ 官方字节（deepseek-ai/DeepSeek-V4.1-Flash）：dsml_token="｜DSML｜"（**单竖线**），
//    标签名带前导空格：" calls" / " invoke" / " parameter"。
//    ⚠️ 2026-12-07 用户纠正：以前这里用的是**双竖线** ‖DSML‖ ⇒ 那是**我们自己教错的**形状
//    （拿生产反推当依据 = 自证型假绿）⇒ 现在一律按官方单竖线。
const B = "\uFF5C";
const HALF = "|";
//: 形态清单（**只按生产实证**，判据照此比对）：
//:   ① 官方全角 ｜DSML｜（官方 dsml_token 字节）        ⇒ 必须派发
//:   ② 半角 |DSML|                                     ⇒ 必须派发
//:   ③ 双全角 ｜｜DSML｜｜ ← **上游自己吐的**（16:46:55 trace 原文）⇒ 必须派发
//:   ④ 混合 ｜｜DSML｜|（左双全角、右全+半）← 上游自己吐的（16:49:25 trace 原文）⇒ 必须派发
//:   ⑤ 混合体 <tool name=…> + DSML 参数标签             ⇒ 必须派发（16:02 生产实证）
//: ⚠️ 2026-12-07 教训：曾把「双竖线」当成「我们自己教错的形状」直接拒收 ⇒
//:    上游真吐那两种时被**静默丢弃**（tool_calls=0 而 proto_broken=0 ⇒ 用户看不到任何报错）。
function dsmlOfLR(l, r) {
  return "<" + l + "DSML" + r + " calls>\n"
    + "<" + l + "DSML" + r + " invoke name=\"run_code\">\n"
    + "<" + l + "DSML" + r + " parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</" + l + "DSML" + r + " parameter>\n"
    + "<" + l + "DSML" + r + " parameter name=\"description\" string=\"true\">读取</" + l + "DSML" + r + " parameter>\n"
    + "</" + l + "DSML" + r + " invoke>\n</" + l + "DSML" + r + " calls>";
}
function dsmlOf(sep) {
  return dsmlOfLR(sep, sep);
}
const DSML_HALF = dsmlOf(HALF);
const DSML_DOUBLE_FULL = dsmlOf(B + B);
//: 上游实吐的混合分隔符（左：双全角；右：全角+半角）—— 16:49:25 trace 原文
const DSML_MIXED_BARS = dsmlOfLR(B + B, B + HALF);
const DSML_MIXED = "<tool name=\"run_code\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"description\" string=\"true\">读取</" + B + "DSML" + B + " parameter>\n"
  + "<" + B + "DSML" + B + " parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</" + B + "DSML" + B + " parameter>\n"
  + "</tool>";
const DSML = "<" + B + "DSML" + B + " calls>\n"
  + "<" + B + "DSML" + B + " invoke name=\"run_code\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</" + B + "DSML" + B + " parameter>\n"
  + "<" + B + "DSML" + B + " parameter name=\"description\" string=\"true\">读取</" + B + "DSML" + B + " parameter>\n"
  + "</" + B + "DSML" + B + " invoke>\n</" + B + "DSML" + B + " calls>";
const DSML_TRUNC = "<" + B + "DSML" + B + " calls>\n<" + B + "DSML" + B + " invoke name=\"run_code\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"code\" string=\"true\">const r = 1;";
// ⭐⭐ 2026-12-07 生产实证（trace 20:40:55 / 20:53:59）：opencode 侧报
//    `read: path Missing key. Arguments provided: {}` ⇒ 上游把参数结束标记写成
//    **无名** `</｜DSML｜>`（省掉 "parameter"），而 invoke 正常闭合。
//    旧解析器认不出无名标记 ⇒ 参数丢失、块却判「完整」⇒ 派出 arguments:{}。
// ⭐⭐ 2026-12-07 生产实证（trace 20:49:58）：上游把 `<｜DSML｜ invoke name="shell">`
//    **整行**丢了，parameter 直接挂在 calls 下 ⇒ 工具名缺失 ⇒ 旧逻辑判散文回给客户端。
//    期望：按 schema 唯一匹配反推出 shell（参数键恰好只有 shell 全接受）。
const DSML_NOINV = "<｜DSML｜ calls>\n"
  + "<｜DSML｜ parameter name=\"command\">git status --porcelain\necho ---\ngit rev-parse HEAD</｜DSML｜ parameter>\n"
  + "<｜DSML｜ parameter name=\"workdir\">/home/user/Projects/polymas-openai</｜DSML｜>\n"
  + "<｜DSML｜ parameter name=\"timeout\">60</｜DSML｜>\n"
  + "</｜DSML｜>\n</｜DSML｜ calls>";
//: 对照臂：键名不属于任何工具 ⇒ 必须**不猜**（0 候选）
const DSML_NOINV_BAD = "<｜DSML｜ calls>\n"
  + "<｜DSML｜ parameter name=\"nonexistent_key\">x</｜DSML｜>\n"
  + "</｜DSML｜>\n</｜DSML｜ calls>";
// ⭐⭐ 2026-12-08 生产实证（trace 08:58:12）：丢掉 ｜DSML｜ 前缀 + 与 <tool> 外壳混用，
//    第二个 <invoke name="websearch"> 整块被静默丢弃、残片 </parameter></invoke> 漏进正文。
const DSML_BARE = "<tool name=\"shell\">\n"
  + "<parameter name=\"command\">date</parameter>\n"
  + "<parameter name=\"workdir\">/tmp</parameter>\n"
  + "</tool>\n"
  + "<invoke name=\"probe_tool\">\n"
  + "<parameter name=\"message\">hello</parameter>\n"
  + "</invoke>";
const DSML_ABBREV = "<｜DSML｜ calls>\n"
  + "<｜DSML｜ invoke name=\"shell\">\n"
  + "<｜DSML｜ parameter name=\"command\" string=\"true\">date</｜DSML｜>\n"
  + "<｜DSML｜ parameter name=\"timeout\" string=\"true\">600000</｜DSML｜>\n"
  + "</｜DSML｜ invoke>\n</｜DSML｜ calls>";
const DSML_REJECTED = "<" + B + "DSML" + B + " calls>\n<" + B + "DSML" + B + " invoke name=\"rm_rf\">\n"
  + "<" + B + "DSML" + B + " parameter name=\"path\" string=\"true\">/</" + B + "DSML" + B + " parameter>\n"
  + "</" + B + "DSML" + B + " invoke>\n</" + B + "DSML" + B + " calls>";

// ⭐⭐ 官方字节**显式再写一份**（不靠拼接，避免改 B 时连正例一起变 ⇒ 判据自己会红）
const OFFICIAL_DSML = "<｜DSML｜ calls>\n"
  + "<｜DSML｜ invoke name=\"run_code\">\n"
  + "<｜DSML｜ parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</｜DSML｜ parameter>\n"
  + "<｜DSML｜ parameter name=\"description\" string=\"true\">读取</｜DSML｜ parameter>\n"
  + "</｜DSML｜ invoke>\n</｜DSML｜ calls>";
// ⚠️ 上游**自己**吐的双全角分隔符（16:46:55 trace 原文）⇒ 现在**必须派发**
//    （曾被当成「我们教错的形状」拒收 ⇒ 生产静默丢调用）
const DOUBLE_DSML = "<｜｜DSML｜｜ calls>\n"
  + "<｜｜DSML｜｜ invoke name=\"run_code\">\n"
  + "<｜｜DSML｜｜ parameter name=\"code\" string=\"true\">x</｜｜DSML｜｜ parameter>\n"
  + "</｜｜DSML｜｜ invoke>\n</｜｜DSML｜｜ calls>";
// ⭐⭐ 生产实证（deepseek-v4.1-flash 2026-12-07 16:02 那批）：模型把 <tool name=…> 外壳
//    与 DSML 参数标签**混着写** ⇒ 两边都认不出 ⇒ arg_ambiguous 拒派 ⇒ 用户看到「说一半停住了」
// ⭐⭐ 2026-12-07 协议转换冒烟（真上游 deepseek-v4.1-flash）实证：
//    上游把 DSML 参数的引号写成了**弯引号** —— name=“message” string=“true”
//    ⇒ 旧解析把 “message” 整串当参数名 ⇒ 参数不合 schema（冒烟 args='{"“message”": "hello"}'）。
//    ⇒ 解析侧必须剥掉首尾弯引号；本用例钉住它。
const CURLY_DSML = "<｜DSML｜ calls>\n"
  + "<｜DSML｜ invoke name=\"probe_tool\">\n"
  + "<｜DSML｜ parameter name=“message” string=“true”>hello</｜DSML｜ parameter>\n"
  + "</｜DSML｜ invoke>\n</｜DSML｜ calls>";
const MIXED_DSML = "<tool name=\"run_code\">\n"
  + "<｜DSML｜ parameter name=\"description\" string=\"true\">读取</｜DSML｜ parameter>\n"
  + "<｜DSML｜ parameter name=\"code\" string=\"true\">const r = 1;\nreturn r;</｜DSML｜ parameter>\n"
  + "</tool>";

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
// ⭐ 生产实证（kimi-k3.1-pro 2026-12-07 00:48:28）：模型把 argument 开标签的分隔符写坏成
//    |sep|> / ||sep|>（闭标签的 <|sep|> 全对；这三个标记在 tokenizer 里 special=false，
//    生成侧就是普通文本，所以模型会写残）⇒ 必须照样解出参数，不许派发空参数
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

// ── ⭐⭐ 官方文法**正向生成**（判据基准）──────────────────────────────
// 逐条照 moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py（2026-12-07 读全 742 行）：
//   _open_tag  = <|open|> + 标签名 + 每个属性 ` key="转义后的值"` + <|sep|>
//   _close_tag = <|close|> + 标签名 + <|sep|>
//   _escape_attr_value：& → &amp;，" → &quot;
//   _xtml_type：bool→boolean / None→null / int|float→number / str→string / dict→object / 其它→array
//   _xtml_value：str 原样；其它 json.dumps(ensure_ascii=False)
//   工具调用：<|open|>tools … 每个 call（index 从 1 枚举）… <|close|>tools
// ⛔ 判据纪律①：这里只**生成输入**；期望值全部硬编码在 tools/test_native_proto.py。
function escAttr(v) { return String(v).replace(/&/g, "&amp;").replace(/"/g, "&quot;"); }
function openTag(tag, attrs) {
  let s = O + tag;
  for (const [k, v] of attrs || []) s += " " + k + '="' + escAttr(v) + '"';
  return s + S;
}
function closeTag(tag) { return C + tag + S; }
function xtmlType(v) {
  if (typeof v === "boolean") return "boolean";
  if (v === null) return "null";
  if (typeof v === "number") return "number";
  if (typeof v === "string") return "string";
  if (v && typeof v === "object" && !Array.isArray(v)) return "object";
  return "array";
}
function xtmlValue(v) { return typeof v === "string" ? v : JSON.stringify(v); }
function renderTools(calls) {
  let s = openTag("tools");
  calls.forEach((c, i) => {
    s += openTag("call", [["tool", c.name], ["index", i + 1]]);
    if (c.jsonBlock !== undefined) {
      s += openTag("json", [["type", "object"]]) + c.jsonBlock + closeTag("json");
    } else {
      for (const [k, v] of c.args) {
        s += openTag("argument", [["key", k], ["type", xtmlType(v)]]) + xtmlValue(v) + closeTag("argument");
      }
    }
    s += closeTag("call");
  });
  return s + closeTag("tools");
}

// [13] 六种 type 全覆盖（string 的值是**原样文本**，官方不转义）
const OFFICIAL_TYPES = renderTools([{ name: "types_tool", args: [
  ["s", 'hello <world> & "quoted"'],
  ["n", 42],
  ["b", true],
  ["nil", null],
  ["o", { a: 1 }],
  ["arr", [1, 2]],
] }]);
// [14] 属性值转义（& → &amp;，" → &quot;）：工具名与参数名都必须还原
const OFFICIAL_ESCAPE = renderTools([{ name: "a&b", args: [['k&1"x', "v"]] }]);
// [14.3] 同上但**工具名正常**（否则工具名没还原时整条调用被拒，参数名那条永远跑不到）
const OFFICIAL_ESCAPE_KEY = renderTools([{ name: "types_tool", args: [['k&1"x', "v"]] }]);
// [15] 整块 <json type="object">（官方：参数不是合法 JSON 对象时走 raw json 块）
const OFFICIAL_JSON = renderTools([
  { name: "run_code", jsonBlock: '{"code": "const r = 1;", "description": "读取"}' },
]);
// [16] 多个调用：index 从 1 枚举，顺序必须保持
const OFFICIAL_MULTI = renderTools([
  { name: "probe_tool", args: [["message", "first"]] },
  { name: "count_tool", args: [["n", 7]] },
]);

const parsed = pyLoads(JSON.stringify(TOOLS));
if (!parsed.ok) { process.stderr.write("tools JSON 解析失败\n"); process.exit(3); }
const specs = toolSpecs(parsed.value);

function parse(text) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, ALLOWED, d, specs);
  const calls = kind === "calls" && Array.isArray(val) ? val : [];
  return {
    kind: kind,
    val: val,
    diag: d,
    n_calls: calls.length,
    name: calls.length ? String(calls[0][0]) : null,
    args: calls.length ? String(calls[0][1]) : null,
  };
}

function strip(text) {
  const r = stripNativeEnvelopes(text);
  return { n: r.n, out: r.out, same: r.out === text };
}


process.stdout.write(JSON.stringify({
  dsml: parse(DSML),
  dsml_official: parse(OFFICIAL_DSML),
  dsml_half: parse(DSML_HALF),
  dsml_double: parse(DOUBLE_DSML),
  dsml_double_full: parse(DSML_DOUBLE_FULL),
  dsml_mixed_bars: parse(DSML_MIXED_BARS),
  dsml_mixed: parse(MIXED_DSML),
  dsml_curly: parse(CURLY_DSML),
  dsml_trunc: parse(DSML_TRUNC),
  dsml_rejected: parse(DSML_REJECTED),
  dsml_abbrev: parse(DSML_ABBREV),
  dsml_bare: parse(DSML_BARE),
  dsml_noinv: parse(DSML_NOINV),
  dsml_noinv_bad: parse(DSML_NOINV_BAD),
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
  official_types: parse(OFFICIAL_TYPES),
  official_escape: parse(OFFICIAL_ESCAPE),
  official_escape_key: parse(OFFICIAL_ESCAPE_KEY),
  official_json: parse(OFFICIAL_JSON),
  official_multi: parse(OFFICIAL_MULTI),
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
  trace: (() => {
    const NO_GT = '<tool name="run_code">' + String.fromCharCode(10)
      + '<argument key="description" type="string"' + String.fromCharCode(32)
      + 'type="string"'.repeat(3);
    return {
      no_gt: traceTagOf(NO_GT),
      no_gt_with_watermark: traceTagOf(NO_GT + '<br/><span style="color: #C9CDD4;">(AI)</span>'),
      plain_prose: traceTagOf('这里只是提到 <parameter name=…> 这个标签'),
      closed_normal: traceTagOf('<arg name="path">/tmp/a</arg>'),
    };
  })(),
}));
