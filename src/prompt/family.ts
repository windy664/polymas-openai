// family.ts —— 协议「看模型下菜」：**按模型家族教它自己的原生信封**（2026-12-07 用户拍板）
//
// ⭐ 依据必须来自官方源，不许拿别的版本猜、也不许问模型（它会照着你的说法编）：
//   · kimi  = K3 XTML   ← moonshotai/Kimi-K3.1-Pro 的 encoding_k3.py
//   · glm   = arg_key   ← zai-org/GLM-5.3 / GLM-5.2 / GLM-5.3-Flash 的 chat_template.jinja
//   · qwen  = function  ← Qwen/Qwen3.8-2.4T-A95B / Qwen3.8-Flash-Next / Qwen3.8-27B 的 chat_template.jinja
//   · deepseek = DSML   ← 生产实测字节（trace 2026-12-06 23:34:03，deepseek-v4.1-flash 自发吐的形状）
//   ⛔ 没官方源的一律不教，继续用 <tool name="…">：
//     · qwen3.7-*（HF 上没有官方开源仓库，只有社区衍生版）
//     · Doubao-Seed-2.x（ByteDance-Seed 只有 Seed-OSS / UI-TARS / Seed-Coder，没有豆包 2.x 权重）
//     · 其它没在下面映射里的型号
//
// ⚠️ 解析侧（src/protocol/native.ts + tags.ts）**四家原生信封 + <tool> 全都认**，
//    所以就算模型没照教的写、或者家族判错了，也不会因此丢调用。

export type ProtoFamily = "" | "deepseek" | "kimi" | "glm" | "qwen";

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
      "<｜｜DSML｜｜ calls>\n" +
      "<｜｜DSML｜｜ invoke name=\"" + exName + "\">\n" +
      "<｜｜DSML｜｜ parameter name=\"number\" string=\"true\">5</｜｜DSML｜｜ parameter>\n" +
      "</｜｜DSML｜｜ invoke>\n" +
      "</｜｜DSML｜｜ calls>\n" +
      more + " <｜｜DSML｜｜ parameter name=\"参数名\" string=\"true\">值</｜｜DSML｜｜ parameter>；\n" +
      "· 工具名换成" + where + "清单里的真实工具名。\n" +
      COMMON_TAIL;
  }
  if (family === "kimi") {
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
