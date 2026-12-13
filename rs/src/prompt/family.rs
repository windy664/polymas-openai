//! family —— 协议「看模型下菜」：按模型家族教它自己的原生信封。
//!
//! TS `src/prompt/family.ts`（136 行）的逐条移植。
//!
//! ⭐ 依据必须来自官方源（见 TS 文件头的时间线），不许拿别的版本猜：
//! - `kimi` = K3 XTML（教学由开关控制，缺省 off；映射与解析侧不变）
//! - `glm` = arg_key；`qwen` = function；`deepseek` = DSML
//! - 没官方源的家族一律不教，继续用 `<tool name="…">`
//!
//! ⚠️ 出向（[`family_skeleton`]）与入向（[`hist_call_format`]）**都**按家族查表；
//! 新增家族 = 表里加一行，调用方一个字都不用改。

use crate::config::py_lower;

/// 上游型号码 ⇒ 家族。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ProtoFamily {
    /// 没依据（继续用 `<tool>` 骨架）
    Empty,
    Deepseek,
    Kimi,
    Glm,
    Qwen,
}

impl ProtoFamily {
    /// 与 TS 的字符串字面量逐字一致（日志 / 判据 / 期望表都用它）。
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Empty => "",
            Self::Deepseek => "deepseek",
            Self::Kimi => "kimi",
            Self::Glm => "glm",
            Self::Qwen => "qwen",
        }
    }
}

/// 历史里的**工具调用**按家族怎么呈现。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HistCallFmt {
    Prose,
    Dsml,
}

impl HistCallFmt {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Prose => "prose",
            Self::Dsml => "dsml",
        }
    }
}

/// 家族 → 历史里工具调用的呈现方式；没登记 ⇒ `Prose`（= 现状逐字不变）。
///
/// deepseek 出向教的就是官方 DSML ⇒ 历史必须同形，否则「教的」和「示范的」两套打架。
pub fn hist_call_format(family: ProtoFamily) -> HistCallFmt {
    match family {
        ProtoFamily::Deepseek => HistCallFmt::Dsml,
        _ => HistCallFmt::Prose,
    }
}

/// 该家族的**历史**是否整段渲染成原生消息块（不是只渲染调用块）。
///
/// kimi 走整套消息渲染（`renderKimiNativeHistory`）；deepseek 只换调用块，所以**不**在这里登记。
pub fn has_native_history(family: ProtoFamily) -> bool {
    family == ProtoFamily::Kimi
}

/// 上游型号码 ⇒ 家族（只认有官方依据的）。
///
/// TS：`const c = (modelCode || "").toLowerCase();` ⇒ 空串直接返回空家族；
/// 判定顺序是 deepseek（包含）→ kimi-k3 / glm-5 / qwen3.8（前缀）。
pub fn family_of(model_code: &str) -> ProtoFamily {
    let c = py_lower(model_code);
    if c.is_empty() {
        return ProtoFamily::Empty;
    }
    if c.contains("deepseek") {
        return ProtoFamily::Deepseek;
    }
    if c.starts_with("kimi-k3") {
        return ProtoFamily::Kimi;
    }
    if c.starts_with("glm-5") {
        return ProtoFamily::Glm;
    }
    if c.starts_with("qwen3.8") {
        return ProtoFamily::Qwen;
    }
    ProtoFamily::Empty
}

const COMMON_TAIL: &str = "· 参数值**照抄原文**：换行、引号、反斜杠都不用转义。\n· 不调工具 ⇒ **直接写回答正文**（不要写上面这种块）。\n";

// 信封标签按片段拼接：源码里**不出现**完整开/闭标签行，避免被任何标签扫描器误认
// （这是文本装配层，标签只是要发给上游的**普通字符串**）。
const D_CALLS_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " calls>\n");
const D_CALLS_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " calls>\n");
const D_INVOKE_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " invoke name=\"");
const D_INVOKE_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " invoke>\n");
const D_PARAM_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " parameter name=\"");
const D_PARAM_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " parameter>");
const G_CALL_OPEN: &str = concat!("<", "tool_call>");
const G_CALL_CLOSE: &str = concat!("</", "tool_call>");
const Q_FUNC_OPEN: &str = concat!("<", "function=");
const Q_FUNC_CLOSE: &str = concat!("</", "function>");
const Q_PARAM_OPEN: &str = concat!("<", "parameter=");
const Q_PARAM_CLOSE: &str = concat!("</", "parameter>");

fn push_dsml_param(s: &mut String, name: &str, value: &str, is_str: bool) {
    s.push_str(D_PARAM_OPEN);
    s.push_str(name);
    s.push_str("\" string=\"");
    s.push_str(if is_str { "true" } else { "false" });
    s.push_str("\">");
    s.push_str(value);
    s.push_str(D_PARAM_CLOSE);
}

fn push_qwen_param(s: &mut String, name: &str, value: &str) {
    s.push_str(Q_PARAM_OPEN);
    s.push_str(name);
    s.push_str(">\n");
    s.push_str(value);
    s.push('\n');
    s.push_str(Q_PARAM_CLOSE);
}

/// 按家族给出「输出格式」骨架；`None` ⇒ 家族没依据，调用方继续用 `<tool>` 骨架。
///
/// `ex_name` / `where_word` 由调用方给（示例工具名 + 「上面/下面清单」的方向词）。
/// `kimi_xtml_teach` 通常传 `switches::kimi_xtml_teach_on(env)` —— 拆成参数是为了
/// 这一层保持纯函数（期望表能同时覆盖开与关两臂）。
pub fn family_skeleton(
    family: ProtoFamily,
    ex_name: &str,
    where_word: &str,
    kimi_xtml_teach: bool,
) -> Option<String> {
    let head = "## 输出格式\n要调工具 ⇒ 只输出下面这个块（不要解释、不要加代码块、不要反问）：\n";
    let more = "· 工具的参数**不止一个**时，每个参数各写一个";
    let tail = format!("· 工具名换成{where_word}清单里的真实工具名。\n{COMMON_TAIL}");
    let mut s = String::new();
    s.push_str(head);
    match family {
        ProtoFamily::Deepseek => {
            s.push_str(D_CALLS_OPEN);
            s.push_str(D_INVOKE_OPEN);
            s.push_str(ex_name);
            s.push_str("\">\n");
            push_dsml_param(&mut s, "参数名", "值", true);
            s.push('\n');
            s.push_str(D_INVOKE_CLOSE);
            s.push_str(D_CALLS_CLOSE);
            s.push_str(more);
            s.push(' ');
            push_dsml_param(&mut s, "参数名", "值", true);
            s.push_str("；\n");
            s.push_str(
                "· **字符串**参数：string=\"true\"，值照抄原文（换行、引号、反斜杠都不用转义）。\n",
            );
            s.push_str(
                "· **数字/布尔/数组/对象**参数：string=\"false\"，值写成 JSON（如 5 / true / [1,2] / {\"k\":1}）。\n",
            );
            s.push_str(&tail);
            Some(s)
        }
        ProtoFamily::Kimi if kimi_xtml_teach => {
            s.push_str(&format!(
                concat!(
                    "<|open|>tools<|sep|><|open|>call tool=\"",
                    "{}\" index=\"1\"<|sep|><|open|>argument key=\"number\" type=\"string\"",
                    "<|sep|>5<|close|>argument<|sep|><|close|>call<|sep|><|close|>tools<|sep|>\n"
                ),
                ex_name
            ));
            s.push_str(more);
            s.push_str(
                " <|open|>argument key=\"参数名\" type=\"string\"<|sep|>值<|close|>argument<|sep|>；\n",
            );
            s.push_str(&tail);
            Some(s)
        }
        ProtoFamily::Glm => {
            s.push_str(G_CALL_OPEN);
            s.push_str(ex_name);
            s.push_str("<arg_key>number</arg_key><arg_value>5</arg_value>");
            s.push_str(G_CALL_CLOSE);
            s.push('\n');
            s.push_str(more);
            s.push_str(" <arg_key>参数名</arg_key><arg_value>值</arg_value>；\n");
            s.push_str(&tail);
            Some(s)
        }
        ProtoFamily::Qwen => {
            s.push_str(G_CALL_OPEN);
            s.push('\n');
            s.push_str(Q_FUNC_OPEN);
            s.push_str(ex_name);
            s.push_str(">\n");
            push_qwen_param(&mut s, "number", "5");
            s.push('\n');
            s.push_str(Q_FUNC_CLOSE);
            s.push('\n');
            s.push_str(G_CALL_CLOSE);
            s.push('\n');
            s.push_str(more);
            s.push(' ');
            push_qwen_param(&mut s, "参数名", "值");
            s.push_str("；\n");
            s.push_str(&tail);
            Some(s)
        }
        _ => None,
    }
}
