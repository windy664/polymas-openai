//! kimixtml —— 把**对话历史**渲染成 Kimi K3 原生 XTML 消息块（TS `src/prompt/kimixtml.ts`）。
//!
//! ⭐ 依据只来自官方源（encoding_k3.py，2026-12-07 实抓）：
//! 常量 `OPEN=<|open|>` / `CLOSE=<|close|>` / `SEP=<|sep|>` / `END_OF_MSG=<|end_of_msg|>`；
//! `_open_tag` / `_close_tag` / `_escape_attr_value` / `_append_text` 逐条对齐。
//!
//! 本文件是**第一刀**：模板常量 + 基础装配函数（不含参数解析 / 工具结果重排 / 整段历史渲染）。

use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_dumps_compact};

pub const XTML_OPEN: &str = "<|open|>";
pub const XTML_CLOSE: &str = "<|close|>";
pub const XTML_SEP: &str = "<|sep|>";
pub const XTML_EOM: &str = "<|end_of_msg|>";

/// 官方 `deep_sort_dict`：递归按键排序（list 保序）。
///
/// ⚠️ Python 按**码点**排序；Rust `str` 的 Ord 是 UTF-8 字节序，对合法 UTF-8 与码点序**等价**。
pub fn deep_sort_value(v: &PyVal) -> PyVal {
    match v {
        PyVal::Dict(d) => {
            let mut keys: Vec<&String> = d.keys().collect();
            keys.sort();
            let mut out = PyDict::new();
            for k in keys {
                if let Some(v) = d.get(k) {
                    out.set(k.clone(), deep_sort_value(v));
                }
            }
            PyVal::Dict(out)
        }
        PyVal::List(items) => PyVal::List(items.iter().map(deep_sort_value).collect()),
        other => other.clone(),
    }
}

/// 官方 `_json_compact`：`json.dumps(…, ensure_ascii=False, separators=(",", ":"))`。
pub fn json_compact(v: &PyVal) -> String {
    py_dumps_compact(v).unwrap_or_default()
}

/// 官方 tool-declare 块（一条独立 message + EOM）；tools 为空 ⇒ `None`。
pub fn render_tool_declare(tools: &PyVal) -> Option<String> {
    let arr: &[PyVal] = match tools {
        PyVal::List(v) => v,
        _ => &[],
    };
    if arr.is_empty() {
        return None;
    }
    let body = format!(
        "# Tools\nHere are the available tools, described in JSONSchema.\n\n```json\n{}\n```",
        json_compact(&deep_sort_value(tools))
    );
    Some(message_block(
        &[("role", "system"), ("type", "tool-declare")],
        &append_text(&body),
    ))
}

/// 官方 `_escape_attr_value`：只有 `&` 与 `"` 两处转义（顺序不能反）。
pub fn escape_attr_value(v: &str) -> String {
    v.replace('&', "&amp;").replace('"', "&quot;")
}

/// 官方 `_open_tag`。
pub fn open_tag(tag: &str, attrs: &[(&str, &str)]) -> String {
    let mut s = format!("{XTML_OPEN}{tag}");
    for (k, v) in attrs {
        s.push(' ');
        s.push_str(k);
        s.push_str("=\"");
        s.push_str(&escape_attr_value(v));
        s.push('"');
    }
    s.push_str(XTML_SEP);
    s
}

/// 官方 `_close_tag`。
pub fn close_tag(tag: &str) -> String {
    format!("{XTML_CLOSE}{tag}{XTML_SEP}")
}

/// 官方 `_append_text`：空串不产段。
fn append_text(s: &str) -> String {
    if s.is_empty() {
        String::new()
    } else {
        s.to_owned()
    }
}

/// 一整条 message 块（含 `<|end_of_msg|>`）。
pub fn message_block(attrs: &[(&str, &str)], body: &str) -> String {
    format!(
        "{}{}{}{}",
        open_tag("message", attrs),
        body,
        close_tag("message"),
        XTML_EOM
    )
}

/// 裁剪时的省略提示：官方允许的 system 消息形状（不带 type 属性，避免自造 type）。
pub fn kimi_system_note(text: &str) -> String {
    message_block(&[("role", "system")], text)
}

/// 官方 `_xtml_type`。
pub fn xtml_type(v: &PyVal) -> &'static str {
    match v {
        PyVal::Bool(_) => "boolean",
        PyVal::None => "null",
        PyVal::Num(_) => "number",
        PyVal::Str(_) => "string",
        PyVal::Dict(_) => "object",
        PyVal::List(_) => "array",
    }
}

/// 官方 `_xtml_value`：字符串原样，其它 `json.dumps(ensure_ascii=False)`。
pub fn xtml_value(v: &PyVal) -> String {
    match v {
        PyVal::Str(s) => s.clone(),
        other => py_dumps(other).unwrap_or_default(),
    }
}
