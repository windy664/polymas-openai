//! glm（-5 系）：`<tool_call>` + `<arg_key>/<arg_value>`。
use super::{HEAD, MORE, ModelProfile, tail};
use crate::prompt::family::ProtoFamily;

pub struct Glm;

const G_CALL_OPEN: &str = concat!("<", "tool_call>");
const G_CALL_CLOSE: &str = concat!("</", "tool_call>");

impl ModelProfile for Glm {
    fn family(&self) -> ProtoFamily {
        ProtoFamily::Glm
    }
    fn matches(&self, c: &str) -> bool {
        c.starts_with("glm-5")
    }
    fn skeleton(&self, ex_name: &str, where_word: &str, _kimi_xtml_teach: bool) -> Option<String> {
        let mut s = String::from(HEAD);
        s.push_str(G_CALL_OPEN);
        s.push_str(ex_name);
        s.push_str("<arg_key>number</arg_key><arg_value>5</arg_value>");
        s.push_str(G_CALL_CLOSE);
        s.push('\n');
        s.push_str(MORE);
        s.push_str(" <arg_key>参数名</arg_key><arg_value>值</arg_value>；\n");
        s.push_str(&tail(where_word));
        Some(s)
    }
}
