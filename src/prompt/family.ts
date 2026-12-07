// family.ts —— 协议「看模型下菜」：**按模型家族教它自己的原生信封**（2026-12-07 用户拍板）
//
// ⭐ 依据必须来自官方源，不许拿别的版本猜、也不许问模型（它会照着你的说法编）：
//   · kimi  = K3 XTML   ← moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py
//     ⚠️ 教学由开关 POLYMAS_KIMI_XTML_TEACH 控制（缺省 off）；映射与解析侧不变。
//   · glm   = arg_key   ← zai-org/GLM-5.3 / GLM-5.2 / GLM-5.3-Flash 的 chat_template.jinja
//   · qwen  = function  ← Qwen/Qwen3.8-2.4T-A95B / Qwen3.8-Flash-Next / Qwen3.8-27B 的 chat_template.jinja
//   · deepseek = DSML   ← deepseek-ai/DeepSeek-V4.1-Flash 的 chat_template.jinja + encoding/encoding.py
//     ⛔⛔ 2026-12-07 用户纠正「怎么一直都是搞错的」：**这一行以前写的是「生产实测字节」**
//        ⇒ 那是**我们自己教出来的**形状（教它 <｜｜DSML｜｜ 双竖线，它照抄后又混着写），
//        拿它当依据 = 自证型假绿。官方原文（encoding/encoding.py）：
//          dsml_token = "｜DSML｜"            ← **单竖线**（我们以前教的是双竖线 ‖）
//          tool_calls_block_name = " calls"    ← **带前导空格**（V4 是 <｜DSML｜tool_calls> 无空格）
//          tool_call_tag_name    = " invoke"
//          tool_parameter_tag_name= " parameter"
//          参数渲染：'<｜DSML｜ parameter name="{key}" string="{is_str}">{value}</｜DSML｜ parameter>'
//          string="true" ⇒ 值是**原样文本**；string="false" ⇒ 值必须是 JSON 字面量
//   ⛔ 没官方源的一律不教，继续用 <tool name="…">：
//     · qwen3.7-*（HF 上没有官方开源仓库，只有社区衍生版）
//     · Doubao-Seed-2.x（ByteDance-Seed 只有 Seed-OSS / UI-TARS / Seed-Coder，没有豆包 2.x 权重）
//     · 其它没在下面映射里的型号
//
// ⚠️ 解析侧（src/protocol/native.ts + tags.ts）**四家原生信封 + <tool> 全都认**，
//    所以就算模型没照教的写、或者家族判错了，也不会因此丢调用。

import { kimiXtmlTeachOn } from "./switches.ts";

export type ProtoFamily = "" | "deepseek" | "kimi" | "glm" | "qwen";

/**
 * 历史里的**工具调用**按家族怎么呈现（2026-12-07 修「只做了一半」）。
 *
 * ⛔⛔ 为什么必须是查表：用户反复强调「看模型下菜」。旧实现把历史渲染写死成
 *   `family === "kimi"`（build.ts）⇒ 只给 kimi 开了特例，deepseek 明明教的是
 *   官方 DSML 信封、历史里却还是中文散文「调用工具 X，参数 {...}」
 *   ⇒ 模型同时看到两套示范，历史体量更大 ⇒ 学散文不学信封。
 * ⇒ 现在：出向（familySkeleton）与入向（本表）**都**按家族查表；
 *   新增一个家族 = 表里加一行，调用方一个字都不用改。
 * ⚠️ 只放开**有官方依据**的家族（与 familySkeleton 同一条纪律）。
 */
export type HistCallFmt = "prose" | "dsml";

/** 家族 → 历史里工具调用的呈现方式；没登记 ⇒ prose（= 现状逐字不变） */
const HIST_CALL_FMT: Record<string, HistCallFmt> = {
  // deepseek 出向教的就是官方 DSML（见 familySkeleton）⇒ 历史必须同形，
  // 否则「教的」和「示范的」两套打架。
  deepseek: "dsml",
};

export function histCallFormat(family: ProtoFamily): HistCallFmt {
  return HIST_CALL_FMT[family] ?? "prose";
}

/**
 * 该家族的**历史**是否整段渲染成原生消息块（不是只渲染调用块）。
 * ⚠️ kimi 走的是整套消息渲染（renderKimiNativeHistory：role/think/tools 全按
 *    encoding_k3.py）；deepseek 只换调用块（见 histCallFormat），所以**不**在这里登记。
 * ⛔ 同样是查表：调用方不许写 `family === "…"`（旧实现就是这么漏掉 deepseek 的）。
 */
const NATIVE_HIST: Record<string, true> = { kimi: true };

export function hasNativeHistory(family: ProtoFamily): boolean {
  return NATIVE_HIST[family] === true;
}

// ⛔ 2026-12-07 用户拍板：**kimi 暂不教原生 XTML**（回滚 955e114 的 kimi 教学分支）。
//    依据全部来自生产实测，不是猜：
//    · 教学前 21 小时 / 1129 条 kimi agent 请求里，XTML 出现 **0 次** ⇒ 上游模型不会自发吐信封；
//      「原生信封会触发上游底层代码」**无证据**（SSE 事件只有 REASONING / out_complete / ERROR，
//      平台对答复只在**信封外**末尾追加 <br/><span …>（AI生成）</span>）。
//    · 教学后 45 分钟（15 条）：写残几乎每条一次（少 `<` 19 次 / 多 `|` 2 次 / 属性收尾引号被吞 5 次），
//      另有 1 条信封**没写完**（截断）⇒ 只能靠安全网拒派；同期旧 `<tool>` 协议 82% 出调用（n=1129）。
//    ⇒ 没测出收益、多了两类失败模式 ⇒ 回滚**教学**；**解析侧一律保留**（native.ts 四家全认，
//      模型万一还是吐 XTML 也不会丢调用）。映射 familyOf 不变（只影响日志/解析标记）。
//    恢复：置 POLYMAS_KIMI_XTML_TEACH=on（开关见 switches.ts）。

/** 上游型号码 ⇒ 家族（只认有官方依据的） */
export function familyOf(modelCode: string): ProtoFamily {
  const c = (modelCode || "").toLowerCase();
  if (!c) return "";
  if (c.includes("deepseek")) return "deepseek";
  if (c.startsWith("kimi-k3")) return "kimi";
  if (c.startsWith("glm-5")) return "glm";
  if (c.startsWith("qwen3.8")) return "qwen";
  return "";
}

const COMMON_TAIL =
  "· 参数值**照抄原文**：换行、引号、反斜杠都不用转义。\n" +
  "· 不调工具 ⇒ **直接写回答正文**（不要写上面这种块）。\n";

/**
 * 按家族给出「输出格式」骨架；返回 null ⇒ 家族没依据，调用方继续用 <tool> 骨架。
 * exName / where 由调用方给（示例工具名 + 「上面/下面清单」的方向词）。
 */
export function familySkeleton(family: ProtoFamily, exName: string, where: string): string | null {
  const head = "## 输出格式\n要调工具 ⇒ 只输出下面这个块（不要解释、不要加代码块、不要反问）：\n";
  const more = "· 工具的参数**不止一个**时，每个参数各写一个";
  if (family === "deepseek") {
    return head +
      "<｜DSML｜ calls>\n" +
      "<｜DSML｜ invoke name=\"" + exName + "\">\n" +
      "<｜DSML｜ parameter name=\"参数名\" string=\"true\">值</｜DSML｜ parameter>\n" +
      "</｜DSML｜ invoke>\n" +
      "</｜DSML｜ calls>\n" +
      more + " <｜DSML｜ parameter name=\"参数名\" string=\"true\">值</｜DSML｜ parameter>；\n" +
      "· **字符串**参数：string=\"true\"，值照抄原文（换行、引号、反斜杠都不用转义）。\n" +
      "· **数字/布尔/数组/对象**参数：string=\"false\"，值写成 JSON（如 5 / true / [1,2] / {\"k\":1}）。\n" +
      "· 工具名换成" + where + "清单里的真实工具名。\n" +
      COMMON_TAIL;
  }
  if (family === "kimi" && kimiXtmlTeachOn()) {
    return head +
      "<|open|>tools<|sep|><|open|>call tool=\"" + exName + "\" index=\"1\"<|sep|>" +
      "<|open|>argument key=\"number\" type=\"string\"<|sep|>5<|close|>argument<|sep|>" +
      "<|close|>call<|sep|><|close|>tools<|sep|>\n" +
      more + " <|open|>argument key=\"参数名\" type=\"string\"<|sep|>值<|close|>argument<|sep|>；\n" +
      "· 工具名换成" + where + "清单里的真实工具名。\n" +
      COMMON_TAIL;
  }
  if (family === "glm") {
    return head +
      "<" + "tool_call>" + exName + "<arg_key>number</arg_key><arg_value>5</arg_value></" + "tool_call>\n" +
      more + " <arg_key>参数名</arg_key><arg_value>值</arg_value>；\n" +
      "· 工具名换成" + where + "清单里的真实工具名。\n" +
      COMMON_TAIL;
  }
  if (family === "qwen") {
    return head +
      "<" + "tool_call>\n<function=" + exName + ">\n<parameter=number>\n5\n</parameter>\n</function>\n</" + "tool_call>\n" +
      more + " <parameter=参数名>\n值\n</parameter>；\n" +
      "· 工具名换成" + where + "清单里的真实工具名。\n" +
      COMMON_TAIL;
  }
  return null;
}
