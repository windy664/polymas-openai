//! deepseek：官方 DSML 信封（出向教学 + 历史同形）。
use super::{HEAD, MORE, ModelProfile, tail};
use crate::prompt::family::{HistCallFmt, ProtoFamily};

pub struct DeepSeek;

// 标签按片段拼接：源码里不出现完整开/闭标签行（避免被标签扫描器误认）
const D_CALLS_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " calls>\n");
const D_CALLS_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " calls>\n");
const D_INVOKE_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " invoke name=\"");
const D_INVOKE_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " invoke>\n");
const D_PARAM_OPEN: &str = concat!("<\u{ff5c}DSML\u{ff5c}", " parameter name=\"");
const D_PARAM_CLOSE: &str = concat!("</\u{ff5c}DSML\u{ff5c}", " parameter>");

fn push_param(s: &mut String, name: &str, value: &str, is_str: bool) {
    s.push_str(D_PARAM_OPEN);
    s.push_str(name);
    s.push_str("\" string=\"");
    s.push_str(if is_str { "true" } else { "false" });
    s.push_str("\">");
    s.push_str(value);
    s.push_str(D_PARAM_CLOSE);
}

impl ModelProfile for DeepSeek {
    fn family(&self) -> ProtoFamily {
        ProtoFamily::Deepseek
    }
    fn matches(&self, c: &str) -> bool {
        c.contains("deepseek")
    }
    fn hist_call_format(&self) -> HistCallFmt {
        HistCallFmt::Dsml
    }
    fn skeleton(&self, ex_name: &str, where_word: &str, _kimi_xtml_teach: bool) -> Option<String> {
        let mut s = String::from(HEAD);
        s.push_str(D_CALLS_OPEN);
        s.push_str(D_INVOKE_OPEN);
        s.push_str(ex_name);
        s.push_str("\">\n");
        push_param(&mut s, "参数名", "值", true);
        s.push('\n');
        s.push_str(D_INVOKE_CLOSE);
        s.push_str(D_CALLS_CLOSE);
        s.push_str(MORE);
        s.push(' ');
        push_param(&mut s, "参数名", "值", true);
        s.push_str("；\n");
        s.push_str(
            "· **字符串**参数：string=\"true\"，值照抄原文（换行、引号、反斜杠都不用转义）。\n",
        );
        s.push_str("· **数字/布尔/数组/对象**参数：string=\"false\"，值写成 JSON（如 5 / true / [1,2] / {\"k\":1}）。\n");
        s.push_str(&tail(where_word));
        Some(s)
    }
}
