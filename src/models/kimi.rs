//! kimi（K3）：原生 XTML（教学受开关控制；历史整段原生消息块）。
use super::{HEAD, MORE, ModelProfile, tail};
use crate::prompt::family::ProtoFamily;

pub struct Kimi;

impl ModelProfile for Kimi {
    fn family(&self) -> ProtoFamily {
        ProtoFamily::Kimi
    }
    fn matches(&self, c: &str) -> bool {
        c.starts_with("kimi-k3")
    }
    fn native_history(&self) -> bool {
        true
    }
    fn skeleton(&self, ex_name: &str, where_word: &str, kimi_xtml_teach: bool) -> Option<String> {
        if !kimi_xtml_teach {
            return None;
        }
        let mut s = String::from(HEAD);
        s.push_str(&format!(
            concat!(
                "<|open|>tools<|sep|><|open|>call tool=\"",
                "{}\" index=\"1\"<|sep|><|open|>argument key=\"number\" type=\"string\"",
                "<|sep|>5<|close|>argument<|sep|><|close|>call<|sep|><|close|>tools<|sep|>\n"
            ),
            ex_name
        ));
        s.push_str(MORE);
        s.push_str(
            " <|open|>argument key=\"参数名\" type=\"string\"<|sep|>值<|close|>argument<|sep|>；\n",
        );
        s.push_str(&tail(where_word));
        Some(s)
    }
}
