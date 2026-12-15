//! 模型特化层：**每个模型家族一个模块**，公共入口只有 `profile()`。
//!
//! 加新模型 = 新建 `models/<name>.rs` + 在 [`PROFILES`] 里加一行；调用方一个字不改。
//!
//! ⚠️ 协议教法（出向骨架）与历史呈现（入向）都在各自的 profile 里；
//!    `prompt/family.rs` 只是薄门面（保持旧 API）。

pub mod deepseek;
pub mod doubao;
pub mod glm;
pub mod kimi;
pub mod kimi_xtml;
pub mod qwen;

use crate::prompt::family::{HistCallFmt, ProtoFamily};

/// 一个模型家族的全部特化知识。
pub trait ModelProfile: Sync {
    fn family(&self) -> ProtoFamily;
    /// 型号码是否属于本家族（顺序敏感：由 [`PROFILES`] 的顺序决定优先级）。
    fn matches(&self, lower_code: &str) -> bool;
    /// 是否把**历史**渲染成原生消息块（kimi）。
    fn native_history(&self) -> bool {
        false
    }
    /// 历史里的工具调用呈现方式。
    fn hist_call_format(&self) -> HistCallFmt {
        HistCallFmt::Prose
    }
    /// 出向「输出格式」骨架；`None` ⇒ 不教原生信封（继续用 `<tool>`）。
    fn skeleton(
        &self,
        _ex_name: &str,
        _where_word: &str,
        _kimi_xtml_teach: bool,
    ) -> Option<String> {
        None
    }
}

static DEEPSEEK: deepseek::DeepSeek = deepseek::DeepSeek;
static KIMI: kimi::Kimi = kimi::Kimi;
static GLM: glm::Glm = glm::Glm;
static QWEN: qwen::Qwen = qwen::Qwen;
static DOUBAO: doubao::Doubao = doubao::Doubao;

/// ⚠️ **顺序即优先级**（deepseek 用 contains，其余用前缀）。
pub static PROFILES: &[&dyn ModelProfile] = &[&DEEPSEEK, &KIMI, &GLM, &QWEN, &DOUBAO];

pub fn match_family(lower_code: &str) -> Option<ProtoFamily> {
    if lower_code.is_empty() {
        return None;
    }
    PROFILES
        .iter()
        .find(|p| p.matches(lower_code))
        .map(|p| p.family())
}

pub fn profile(family: ProtoFamily) -> &'static dyn ModelProfile {
    PROFILES
        .iter()
        .copied()
        .find(|p| p.family() == family)
        .unwrap_or(&DOUBAO)
}

/// 各家族共用的尾注。
pub(crate) const COMMON_TAIL: &str = "· 参数值**照抄原文**：换行、引号、反斜杠都不用转义。\n· 不调工具 ⇒ **直接写回答正文**（不要写上面这种块）。\n";

pub(crate) const HEAD: &str =
    "## 输出格式\n要调工具 ⇒ 只输出下面这个块（不要解释、不要加代码块、不要反问）：\n";
pub(crate) const MORE: &str = "· 工具的参数**不止一个**时，每个参数各写一个";

pub(crate) fn tail(where_word: &str) -> String {
    format!("· 工具名换成{where_word}清单里的真实工具名。\n{COMMON_TAIL}")
}
