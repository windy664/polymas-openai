// tools/ts_outer_close_probe.mjs —— tools/test_outer_close.py 的探针
//
// 背景（2026-12-08 生产 50113 实证）：上游 deepseek-v4.1-flash **不写 </｜DSML｜ invoke>**，
// 只用外层 </｜DSML｜ calls> 收口。旧解析只认 </invoke> ⇒ 参数齐全的块被判 native_truncated
// ⇒ 网关 502「truncated; not executed」⇒ 客户端 50113，整轮对话废掉。
//
// trace 实测：216 条 DSML 答复里只有 25 条写了 </invoke>、57 条写了 </calls>。
// ⚠️ 期望值全部硬编码在 tools/test_outer_close.py（纪律①），本文件只喂输入、吐 JSON。
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const B = "\uFF5C";
const O = (tag, attrs) => "<" + B + "DSML" + B + (tag ? " " + tag : "") + (attrs ? " " + attrs : "") + ">";
const C = (tag) => "</" + B + "DSML" + B + (tag ? " " + tag : "") + ">";
const P_ = (name, val, strFlag = "true") => O("parameter", 'name="' + name + '" string="' + strFlag + '"') + val + C("parameter");

const CASES = [
  // ① 生产 50113 的真实形状：外层 </calls> 收口，没有 </invoke>
  ["缺 </invoke> 的完整块", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "echo hi") + "\n</" + B + "DSML" + B + " calls>"],
  // ② 对照：写了 </invoke>（旧逻辑唯一认的形状）—— 行为必须不变
  ["写了 </invoke> 的完整块", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "echo hi") + "\n" + C("invoke") + "\n</" + B + "DSML" + B + " calls>"],
  // ③ 真截断：外层也没闭合
  ["外层没闭合（真截断）", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "echo hi")],
  // ④ 外层闭合了，但最后一个 parameter 没写 </parameter> ⇒ 值可能被切在半路，不许当完整
  ["外层闭合但参数未收尾", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + O("parameter", 'name="command" string="true"') + "echo hi" + "\n</" + B + "DSML" + B + " calls>"],
  // ⑤ 两块：第 1 块闭合，第 2 块只有 invoke 没闭 ⇒ 不许用第 1 块的 </calls> 给第 2 块背书
  ["前一块闭合、本块未闭合", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "echo one") + "\n" + C("invoke") + "\n</" + B + "DSML" + B + " calls>"
    + "\n" + O("calls") + "\n" + O("invoke", 'name="read"') + "\n" + P_("filePath", "a.txt")],
  // ⑥ 块前有正文（用户可见结论）—— 正文与调用并存，正文不许被吞
  ["块前有正文", "我先看一眼。\n\n" + O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "ls") + "\n</" + B + "DSML" + B + " calls>"],
  // ⑦ 半角分隔符同样适用（上游偶尔写半角）
  ["半角分隔符缺 </invoke>", "<|DSML| calls>\n<|DSML| invoke name=\"bash\">\n<|DSML| parameter name=\"command\" string=\"true\">ls</|DSML| parameter>\n</|DSML| calls>"],
  // ⑧ 2026-12-08 生产实证（217 条里 5 条）：收尾**漏写一侧竖线**
  ["收尾缺左竖线", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "ls") + "\n</DSML｜ calls>"],
  ["收尾缺右竖线", O("calls") + "\n" + O("invoke", 'name="bash"') + "\n" + P_("command", "ls") + "\n</｜DSML calls>"],
  // ⑨ 两侧都没竖线 ⇒ 不是 DSML 标签（正文里提到 DSML 这个词也算这种），不许派发
  ["两侧都没竖线", "<DSML calls>\n<DSML invoke name=\"bash\">\n<DSML parameter name=\"command\">ls</DSML parameter>\n</DSML calls>"],
  // ⑩ 丢了 <invoke> 行：按参数键集合唯一匹配反推工具名（多一个 description ⇒ 只可能是 bash）
  ["无 invoke 行唯一匹配", O("calls") + "\n" + P_("command", "ls") + "\n" + P_("description", "看目录") + "\n" + C("calls")],
  // ⑪ 丢了 <invoke> 行且键集合同时符合 bash/shell ⇒ 不许猜
  ["无 invoke 行多候选", O("calls") + "\n" + P_("command", "ls") + "\n" + P_("timeout_ms", "60", "false") + "\n" + C("calls")],
];

// ⚠️ toolSpecs() 只认 PyDict（生产里传的是解析后的请求体）；探针里是普通 JS 对象，
//    直接用它只会得到**空表**（静默失效）⇒ 这里显式写死 specs，和上面的工具清单逐字对齐。
const SPECS = new Map([
  ["bash", { props: new Map([["command", "string"], ["description", "string"], ["timeout_ms", "integer"]]), required: ["command"] }],
  ["shell", { props: new Map([["command", "string"], ["timeout_ms", "integer"]]), required: ["command"] }],
  ["read", { props: new Map([["filePath", "string"]]), required: ["filePath"] }],
]);
const ALLOWED = ["bash", "shell", "read"];

const out = [];
for (const [label, text] of CASES) {
  for (const repair of [false, true]) {
    const diag = {};
    const [kind, val] = parseAgentReplySafe(text, ALLOWED, diag, SPECS, repair);
    out.push({
      label: label,
      repair: repair,
      kind: kind,
      n: kind === "calls" ? val.length : 0,
      names: kind === "calls" ? val.map((p) => p[0]) : [],
      args: kind === "calls" ? val.map((p) => JSON.parse(p[1])) : [],
      broken: diag.proto_broken ? 1 : 0,
      truncated: diag.truncated ? 1 : 0,
      shape: diag.proto_shape ?? null,
      outer_closed: diag.native_outer_closed ?? null,
      tail_truncated: diag.native_tail_truncated ?? null,
      onesided: diag.native_tag_onesided ?? null,
      inferred: diag.native_name_inferred ?? null,
      ambiguous: diag.native_name_ambiguous ?? null,
      answer_text: typeof val === "string" ? val : (diag.answer_text ?? null),
    });
  }
}
console.log(JSON.stringify(out));
