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
        // ⭐ 形状逐字对齐官方 `encoding_k3.py`（moonshotai/Kimi-K3.1-Pro）：
        //    call 的属性顺序 = tool,index；argument = key,type；index 从 1 起；
        //    `type` ∈ string/number/boolean/object/array/null；**非 string 的值是 JSON 字面量**。
        let mut s = String::from(HEAD);
        s.push_str(&format!(
            concat!(
                "<|open|>tools<|sep|><|open|>call tool=\"",
                "{}\" index=\"1\"<|sep|>",
                "<|open|>argument key=\"n\" type=\"number\"<|sep|>5<|close|>argument<|sep|>",
                "<|open|>argument key=\"s\" type=\"string\"<|sep|>文本<|close|>argument<|sep|>",
                "<|close|>call<|sep|><|close|>tools<|sep|>\n"
            ),
            ex_name
        ));
        s.push_str(MORE);
        s.push_str(
            " <|open|>argument key=\"参数名\" type=\"类型\"<|sep|>值<|close|>argument<|sep|>；\n",
        );
        s.push_str(
            "· `type` 必须照实写：string / number / boolean / object / array / null；**非 string 的值写 JSON 字面量**（5 / true / [1,2] / {\"k\":1} / null）。\n",
        );
        s.push_str("· 多个调用时 `index` 从 1 递增。\n");
        s.push_str(&tail(where_word));
        Some(s)
    }
}
