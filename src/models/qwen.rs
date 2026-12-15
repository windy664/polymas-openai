//! qwen（3.8）：`<tool_call><function=…><parameter=…>`。
use super::{HEAD, MORE, ModelProfile, tail};
use crate::prompt::family::ProtoFamily;

pub struct Qwen;

const G_CALL_OPEN: &str = concat!("<", "tool_call>");
const G_CALL_CLOSE: &str = concat!("</", "tool_call>");
const Q_FUNC_OPEN: &str = concat!("<", "function=");
const Q_FUNC_CLOSE: &str = concat!("</", "function>");
const Q_PARAM_OPEN: &str = concat!("<", "parameter=");
const Q_PARAM_CLOSE: &str = concat!("</", "parameter>");

fn push_param(s: &mut String, name: &str, value: &str) {
    s.push_str(Q_PARAM_OPEN);
    s.push_str(name);
    s.push_str(">\n");
    s.push_str(value);
    s.push('\n');
    s.push_str(Q_PARAM_CLOSE);
}

impl ModelProfile for Qwen {
    fn family(&self) -> ProtoFamily {
        ProtoFamily::Qwen
    }
    fn matches(&self, c: &str) -> bool {
        c.starts_with("qwen3.8")
    }
    fn skeleton(&self, ex_name: &str, where_word: &str, _kimi_xtml_teach: bool) -> Option<String> {
        let mut s = String::from(HEAD);
        s.push_str(G_CALL_OPEN);
        s.push('\n');
        s.push_str(Q_FUNC_OPEN);
        s.push_str(ex_name);
        s.push_str(">\n");
        push_param(&mut s, "number", "5");
        s.push('\n');
        s.push_str(Q_FUNC_CLOSE);
        s.push('\n');
        s.push_str(G_CALL_CLOSE);
        s.push('\n');
        s.push_str(MORE);
        s.push(' ');
        push_param(&mut s, "参数名", "值");
        s.push_str("；\n");
        s.push_str(&tail(where_word));
        Some(s)
    }
}
