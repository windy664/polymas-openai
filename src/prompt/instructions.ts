// instructions.ts —— _render_descs / _fence_hint / tool_instructions
//
// ⚠️ 这段是**逐字文案**，一个标点都不能动（生产 8402 正在用它）。
// ⚠️ 语义坑：
//   ① `d[:MAX_DESC_CHARS]` 是码点切片
//   ② `params_s[:MAX_PARAMS_CHARS]` 同上
//   ③ `if params` 是 Python 真值（0 / "" / [] / {} / None 全 falsy）
//   ④ _KEEP_DESC_FULL 那行 Python 两侧分支**都是 d**（历史遗留 no-op）⇒ 照搬
//   ⑤ 各开关的组合顺序（no_tools 在 scaffold 关时整块清空）必须原样
import { PyDict, type PyVal, pyDumps } from "../protocol/pyjson.ts";
import {
  MAX_TOOLS,
  PROTOCOL_REQUIREMENT,
  PROTOCOL_REQUIREMENT_PLAN,
  descBudget,
  descCompressOn,
  descKeepTriggerOn,
  extraPrompt,
  maxDescChars,
  maxParamsChars,
  plainFinalOn,
  planAskHintOn,
  softProtocolOn,
  protoFenceOn,
  toolBlockAtHead,
  toolExampleFakeOn,
  toolFenceOn,
  toolNeedHintOn,
  toolOrderHead,
  toolScaffoldOn,
  toolWordingPlain,
} from "./switches.ts";
import { compressAll, keepTrigger } from "./desc.ts";
import { compactParams, declaredToolNames, dumpParamsFallback, toolFn } from "./schema.ts";
import { pySlice } from "./pystr.ts";

const TICK = "`".repeat(3);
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
  // ⭐ 按需不截断（Python 两侧分支都是 d ⇒ no-op，照搬）
  return items.map((it) => [it[0], it[1], it[2]]);
}

/** _fence_hint（开关开时追加） */
export function fenceHint(tools: PyVal): string {
  const names = declaredToolNames(tools);
  if (!names.length) return "";
  const ex = names.includes("shell") ? "shell" : names[0];
  let args = "{}";
  if (ex === "shell") {
    const d = new PyDict();
    d.set("command", "date");
    args = pyDumps(d);
  }
  const NL = BS + "n";
  return (
    NL + "⭐ 也可以这样调工具（与上面的 JSON **等价**，更省事）：" + NL +
    "把参数 JSON 放进 " + TICK + "tool:<工具名> 围栏里，例如：" + NL +
    TICK + "tool:" + ex + NL + args + NL + TICK + NL +
    "（围栏名必须是清单里的工具名；普通 " + TICK + "bash 代码块**不算**调用。）" + NL
  );
}

/** tool_instructions：工具清单 + 输出格式协议 */
export function toolInstructions(tools: PyVal): string {
  const names = declaredToolNames(tools);
  if (!names.length) return "";
  const lines: string[] = [];
  // ⚠️ 语义锚点只在「压缩路径」给
  const withSem = descCompressOn();
  for (const [name, descOut, params] of renderDescs(tools)) {
    let paramsS = compactParams(params, withSem);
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
      "   你只管输出" + fmt + "格式的 JSON，调用方会执行它并把结果回给你。\n";
  } else if (softProtocolOn()) {
    noTools =
      "ℹ️ 你**没有**任何工具：不要自己去执行" + above + "那些工具。\n" +
      "   工具由**调用方**执行 —— 你只管输出" + fmt + "格式的 JSON，" +
      "调用方会执行它并把结果回给你。\n";
  } else {
    noTools =
      "⚠️ 你**没有**任何工具，不要自己执行" + above + "工具，" +
      "也不要因为「工具没有返回」而放弃或改为直接作答。\n" +
      "   工具由**调用方**执行：你只管输出" + fmt + "格式的 JSON，" +
      "调用方会执行它并把结果回给你。\n";
  }
  if (plainFinalOn()) {
    noTools = noTools + "   （不调工具时直接写回答正文。）\n";
  }
  if (!toolScaffoldOn()) noTools = "";

  let skeleton: string;
  if (plainFinalOn()) {
    const noAsk = planAskHintOn() ? "" : "、不要反问";
    const where = headMode ? "下面" : "上面";
    if (protoFenceOn()) {
      // ⭐ ```tool_json 围栏（openclaw-zero-token 风格）：带标签的围栏比裸 JSON 好认、也好正则；
      //    解析侧 extractToolJsonFenceCalls 认这个标签，并会给被 SSE 冲掉的结尾 `}` 补回来。
      const exName = toolExampleFakeOn() ? "plus_one" : names[0];
      const exNote = toolExampleFakeOn()
        ? "示例（plus_one 只是例子，**不是**真实工具）：要给数字 5 加 1，就只输出下面这个围栏：\n"
        : "要调工具 ⇒ 只输出下面这个围栏：\n";
      skeleton =
        "## 输出格式\n" +
        exNote +
        TICK + "tool_json\n" +
        '{"action": "tool_call", "tool": "' + exName + '", "arguments": {...}}\n' +
        TICK + "\n" +
        "要调工具 ⇒ 只输出同样形状的围栏（工具名换成" + where + "清单里的真实工具名）。\n" +
        "不调工具 ⇒ **直接写回答正文**（不要写围栏）。\n";
    } else if (toolExampleFakeOn()) {
      // ⭐ 教学示例用**假工具**（arXiv:2407.04997 / openclaw-zero-token）：
      //    拿真实工具名举例，模型会把示例当成「真能调的工具」而混淆。
      skeleton =
        "## 输出格式\n" +
        "示例（plus_one 只是例子，**不是**真实工具）：要给数字 5 加 1，就只输出这一条 JSON：\n" +
        '{"action": "tool_call", "tool": "plus_one", "arguments": {"number": "5"}}\n' +
        "要调工具 ⇒ 只输出同样形状的一条 JSON（工具名换成" + where + "清单里的真实工具名）。\n" +
        "不调工具 ⇒ **直接写回答正文**。\n";
    } else {
      skeleton =
        "## 输出格式\n" +
        "要调工具 ⇒ 只输出这一条 JSON（不要解释、不要加代码块" + noAsk + "）：\n" +
        '{"action": "tool_call", "tool": "' + names[0] + '", "arguments": {...}}\n' +
        "不调工具 ⇒ **直接写回答正文**。\n";
    }
  } else {
    skeleton =
      "## 输出格式\n" +
      '{"action": "tool_call", "tool": "' + names[0] + '", "arguments": {...}}\n' +
      '{"action": "final", "content": "最终回答"}\n' +
      (planAskHintOn() ? PROTOCOL_REQUIREMENT_PLAN : PROTOCOL_REQUIREMENT);
  }

  let hint = "";
  if (toolNeedHintOn() && toolScaffoldOn()) {
    const hintStrict =
      "⛔ **什么时候必须调工具**：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py）；\n" +
      "   · 或者答案必须**查看/打开/读取**某个东西才能知道。\n" +
      "   ⇒ 这两种情况**一律先输出 action=tool_call 去读它**，" +
      "**不许**直接输出 action=final。\n" +
      "   ⇒ 尤其**不许**用「无法判断 / 信息不足 / 需要进一步查看 / 请提供文件内容」" +
      "这类文案收尾 —— 那说明你**该去调工具**，而不是该放弃。\n";
    const hintSoft =
      "ℹ️ **要不要调工具**（两种都合法，**按需选一个**，不用反复权衡）：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py），" +
      "或答案必须**查看/打开/读取**某个东西才知道\n" +
      "     ⇒ 发出 action=tool_call 去读它；\n" +
      "   · 不需要看任何东西 ⇒ **直接给答案**（action=final 即可）。\n";
    const hintStrictPlain =
      "⛔ **什么时候必须调工具**：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py）；\n" +
      "   · 或者答案必须**查看/打开/读取**某个东西才能知道。\n" +
      "   ⇒ 这两种情况**一律先输出 action=tool_call 去读它**，" +
      "**不许**直接写回答收尾。\n" +
      "   ⇒ 尤其**不许**用「无法判断 / 信息不足 / 需要进一步查看 / 请提供文件内容」" +
      "这类文案收尾 —— 那说明你**该去调工具**，而不是该放弃。\n";
    const hintSoftPlain =
      "ℹ️ **要不要调工具**（两种都合法，**按需选一个**，不用反复权衡）：\n" +
      "   · 任务里出现了**路径、目录、文件名**（例如 /home/… 或 xxx.py），" +
      "或答案必须**查看/打开/读取**某个东西才知道\n" +
      "     ⇒ 发出 action=tool_call 去读它；\n" +
      "   · 不需要看任何东西 ⇒ **直接写回答正文**。\n";
    if (plainFinalOn()) {
      hint = softProtocolOn() ? hintSoftPlain : hintStrictPlain;
    } else {
      hint = softProtocolOn() ? hintSoft : hintStrict;
    }
  }

  if (planAskHintOn()) {
    // ⚠️ 清单里既没有 todowrite 也没有 question ⇒ 这段提示整段不出现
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
    // ⚠️ 放在「## 输出格式」之前 ⇒ 格式规格仍然在最后
    hint = hint ? hint + "\n" + extra + "\n" : extra + "\n";
  }

  // ⚠️ 开了 ```tool_json 协议就别再教第二套围栏（两种围栏并列只会让模型挑花眼）
  const fence = toolFenceOn() && !protoFenceOn() ? fenceHint(tools) : "";
  if (headMode) {
    return skeleton + "\n" + noTools + "\n" + hint + fence + "\n可用工具：\n" + listing;
  }
  return "可用工具：\n" + listing + "\n" + noTools + "\n" + hint + "\n" + skeleton + fence;
}

export { toolBlockAtHead };
