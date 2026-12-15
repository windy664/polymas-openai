//! doubao：**没有**官方原生信封 ⇒ 不教（继续用 `<tool>`）。
//!
//! 保留这一条是为了让注册表显式覆盖它；将来官方给协议时，只改这个文件。
use super::ModelProfile;
use crate::prompt::family::ProtoFamily;

pub struct Doubao;

impl ModelProfile for Doubao {
    fn family(&self) -> ProtoFamily {
        ProtoFamily::Empty
    }
    fn matches(&self, c: &str) -> bool {
        c.contains("doubao")
    }
}
