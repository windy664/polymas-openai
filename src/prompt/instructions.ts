// instructions.ts —— _render_descs / tool_instructions（协议 v2：<tool> 标签 + 自由文本参数）
//
// ⚠️ 语义坑（沿用）：
//   ① `d[:MAX_DESC_CHARS]` 是码点切片
//   ② `params_s[:MAX_PARAMS_CHARS]` 同上
//   ③ `if params` 是 Python 真值（0 / "" / [] / {} / None 全 falsy）
//   ④ 各开关的组合顺序（no_tools 在 scaffold 关时整块清空）必须原样
//   ⑤ 2026-12-06 换协议：JSON / 围栏 / <function=…> 三套写法**全部退役**，
//      现在只教 <tool name="工具名"> 标签块（参数是自由文本，零转义）。
import { PyDict, type PyVal, pyDumps } from "../protocol/pyjson.ts";
import {
  MAX_TOOLS,
  descBudget,
  descCompressOn,
  descKeepTriggerOn,
  extraPrompt,
  maxDescChars,
  maxParamsChars,
  planAskHintOn,
  softProtocolOn,
  toolBlockAtHead,
  toolExampleFakeOn,
  toolNeedHintOn,
  toolOrderHead,
  toolSchemaRawOn,
  toolScaffoldOn,
  toolWordingPlain,
} from "./switches.ts";
import { compressAll, keepTrigger } from "./desc.ts";
import { compactParams, declaredToolNames, dumpParamsFallback, toolFn } from "./schema.ts";
import { pySlice } from "./pystr.ts";
import { familySkeleton, type ProtoFamily } from "./family.ts";

const BS = "\\";

export type RenderedDesc = [string, string, PyVal];

/** _render_descs ⇒ [(name, 描述文本, parameters)] */
export function renderDescs(tools: PyVal): RenderedDesc[] {
  let items: RenderedDesc[] = [];
  const src = Array.isArray(tools) ? tools.slice(0, MAX_TOOLS) : [];
  for (const t of src) {
    const f = toolFn(t);
    const name = f.get("name");
    if (typeof name !== "string" || !name) continue;
    const dv = f.get("description");
    const desc = typeof dv === "string" ? dv : "";
    items.push([name, desc, f.get("parameters")]);
  }
  if (descCompressOn()) {
    let outs: string[];
    try {
      outs = compressAll(
        items.map((it) => it[1]),
        descBudget(),
      );
    } catch (e) {
      const cap = maxDescChars();
      outs = items.map((it) => pySlice(it[1], 0, cap));
    }
    // ⭐ 触发条件保底（缺省关 ⇒ 行为与现状逐字一致）
    if (descKeepTriggerOn()) {
      outs = outs.map((o, i) => keepTrigger(items[i][1], o));
    }
    items = items.map((it, i) => [it[0], i < outs.length ? outs[i] : "", it[2]]);
  } else {
    const cap = maxDescChars();
    items = items.map((it) => [it[0], pySlice(it[1], 0, cap), it[2]]);
  }
  return items.map((it) => [it[0], it[1], it[2]]);
}

/** tool_instructions：工具清单 + 输出格式协议（v2 标签协议） */
export function toolInstructions(tools: PyVal, family: ProtoFamily = ""): string {
  const names = declaredToolNames(tools);
  if (!names.length) return "";
  const lines: string[] = [];
  const withSem = descCompressOn();
  for (const [name, descOut, params] of renderDescs(tools)) {
    // ⭐ 2026-12-08：不压缩模式下列出**原始 JSON Schema**（compactParams 只留「类型|描述」，
    //    enum / 嵌套结构 / 属性级 description 全丢 —— 用户指出这严重干扰上游注意力）。
    let paramsS: string;
    if (toolSchemaRawOn() && params instanceof PyDict) {
      paramsS = pyDumps(params);
    } else {
      paramsS = compactParams(params, withSem);
    }
    if (!paramsS) paramsS = dumpParamsFallback(params);
    lines.push("- " + name + ": " + descOut + " 参数=" + pySlice(paramsS, 0, maxParamsChars()) + "\n");
  }
  const listing = lines.join("");

  // ⚠️ 措辞随协议位置变（head 时清单在下面）
  const headMode = toolOrderHead();
  const above = headMode ? "下面清单里的" : "上面的";
  const fmt = headMode ? "上面" : "下面";
  let noTools: string;
  if (toolWordingPlain()) {
    noTools =
      "ℹ️ " + above + "工具由**调用方**执行，你不要自己去执行它们。\n" +
      "   你只管输出" + fmt + "格式的标签块，调用方会执行它并把结果回给你。\n";
  } else if (softProtocolOn()) {
    noTools =
      "ℹ️ 你**没有**任何工具：不要自己去执行" + above + "那些工具。\n" +
      "   工具由**调用方**执行 —— 你只管输出" + fmt + "格式的标签块，" +
      "调用方会执行它并把结果回给你。\n";
  } else {
    noTools =
      "⚠️ 你**没有**任何工具，不要自己执行" + above + "工具，" +
      "也不要因为「工具没有返回」而放弃或改为直接作答。\n" +
      "   工具由**调用方**执行：你只管输出" + fmt + "格式的标签块，" +
      "调用方会执行它并把结果回给你。\n";
  }
  noTools = noTools + "   （不调工具时直接写回答正文。）\n";
  if (!toolScaffoldOn()) noTools = "";

  // ⭐⭐ 协议 v2 骨架：标签信封 + 自由文本参数（零转义）
  const exName = toolExampleFakeOn() ? "plus_one" : names[0];
  const where = headMode ? "下面" : "上面";
  const exNote = toolExampleFakeOn()
    ? "示例（plus_one 只是例子，**不是**真实工具）：要给数字 5 加 1，就只输出下面这个标签块：\n"
    : "要调工具 ⇒ 只输出下面这个标签块（不要解释、不要加代码块、不要反问）：\n";
  // ⭐ 2026-12-07 协议「看模型下菜」：有官方依据的家族教它**自己的原生信封**（见 family.ts）；
  //    没依据的（qwen3.7 / Doubao / 未知型号）继续教 <tool name="…">。解析侧两边都认。
  const famSkel = familySkeleton(family, exName, where);
  const skeleton = famSkel !== null ? famSkel : (
    "## 输出格式\n" +
    exNote +
    "<tool name=\"" + exName + "\">\n" +
    "<arg name=\"number\">5</arg>\n" +
    "</tool>\n" +
    "· 工具的参数**不止一个**时，每个参数各写一个 <arg name=\"参数名\">值</arg>；\n" +
    "· 工具**只有一个参数**时，可以**直接写内容**、不用 <arg>：\n" +
    "<tool name=\"" + exName + "\">\n" +
    "5\n" +
    "</tool>\n" +
    "· 参数值**照抄原文**：换行、引号、反斜杠都不用转义。\n" +
    "· 要调工具 ⇒ 只输出同样形状的标签块（工具名换成" + where + "清单里的真实工具名）。\n" +
    "· 不调工具 ⇒ **直接写回答正文**（不要写标签）。\n");

  let hint = "";
  if (toolNeedHintOn() && toolScaffoldOn()) {
    const hintStrict =
      "⛔ **什么时候必须调工具**：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py）；\n" +
      "   · 或者答案必须**查看/打开/读取**某个东西才能知道。\n" +
      "   ⇒ 这两种情况**一律先输出工具调用去读它**，**不许**直接写回答收尾。\n" +
      "   ⇒ 尤其**不许**用「无法判断 / 信息不足 / 需要进一步查看 / 请提供文件内容」" +
      "这类文案收尾 —— 那说明你**该去调工具**，而不是该放弃。\n";
    const hintSoft =
      "ℹ️ **要不要调工具**（两种都合法，**按需选一个**，不用反复权衡）：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py），" +
      "或答案必须**查看/打开/读取**某个东西才知道\n" +
      "     ⇒ 发出工具调用去读它；\n" +
      "   · 不需要看任何东西 ⇒ **直接给答案**。\n";
    hint = softProtocolOn() ? hintSoft : hintStrict;
  }

  if (planAskHintOn()) {
    const low = names.map((n) => n.toLowerCase());
    const hasTodo = low.includes("todowrite");
    const hasAsk = low.includes("question");
    if (hasTodo || hasAsk) {
      const pa: string[] = ["ℹ️ **先规划、该问就问**（与上面的「要不要调工具」并列）：\n"];
      if (hasTodo) {
        pa.push(
          "   · 任务有 **3 步以上**、或用户一次给了好几件事 ⇒ " +
            "**先用 todowrite 把计划列出来**再动手；\n",
        );
      }
      if (hasAsk) {
        pa.push(
          "   · 信息缺了必须问用户、或要用户在几个方案里拍板 ⇒ " +
            "**用 question 工具发问卷**，不要在正文里反问、也不要替用户猜；\n",
        );
      }
      pa.push("   · 单步小事、纯闲聊 ⇒ 两者都不用。\n");
      const blk = pa.join("");
      hint = hint ? hint + blk : blk;
    }
  }

  const extra = extraPrompt();
  if (extra) {
    hint = hint ? hint + "\n" + extra + "\n" : extra + "\n";
  }

  if (headMode) {
    return skeleton + "\n" + noTools + "\n" + hint + "\n可用工具：\n" + listing;
  }
  return "可用工具：\n" + listing + "\n" + noTools + "\n" + hint + "\n" + skeleton;
}

export { toolBlockAtHead };