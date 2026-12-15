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

/// 家族 → 历史里工具调用的呈现方式（由 `models::profile` 决定）。
pub fn hist_call_format(family: ProtoFamily) -> HistCallFmt {
    crate::models::profile(family).hist_call_format()
}

/// 该家族的**历史**是否整段渲染成原生消息块。
pub fn has_native_history(family: ProtoFamily) -> bool {
    crate::models::profile(family).native_history()
}

/// 上游型号码 ⇒ 家族（顺序由 `models::PROFILES` 决定）。
pub fn family_of(model_code: &str) -> ProtoFamily {
    let c = py_lower(model_code);
    crate::models::match_family(&c).unwrap_or(ProtoFamily::Empty)
}

/// 按家族给出「输出格式」骨架；`None` ⇒ 家族没依据，调用方继续用 `<tool>` 骨架。
pub fn family_skeleton(
    family: ProtoFamily,
    ex_name: &str,
    where_word: &str,
    kimi_xtml_teach: bool,
) -> Option<String> {
    crate::models::profile(family).skeleton(ex_name, where_word, kimi_xtml_teach)
}
