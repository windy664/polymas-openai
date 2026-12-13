//! oldproto —— 入站清洗：把 opencode 历史里的**旧协议外壳**吞掉（2026-12-06 用户要求）。
//!
//! TS `src/prompt/oldproto.ts`（214 行）的逐条移植。
//!
//! ⭐⭐ 只吞「旧协议专属载体」，绝不误伤普通 JSON：
//! ① ` ```tool_json ` 围栏 —— body 必须是协议形状（解出 dict 且含 action / tool；
//!    解不出（被截断）则必须含 `"action"`）
//! ② ` ```tool:<名字> ` 围栏 —— body 必须解出 dict 或为空
//! ③ `<function=名字>…</function>` 标签式（顺带清掉空壳 `<tool_call>` / `</tool_call>`）
//! ④ 未闭合的 ` ```tool_json `（历史被截断）—— 后面没有闭合围栏且 body 含 `"action"` 才吞到文末
//!
//! ⛔ 一律不碰：裸 JSON、` ```json ` 围栏、其它围栏、纯文本里提到 tool_json。
//! ⚠️ 闭合围栏必须**独占一行且没有 info string**。
//! ⚠️ 吞掉 = 整块删除、不留占位；调用方必须把 `n` 记进日志（`oldproto_stripped`）。

use std::sync::OnceLock;

use regex::Regex;

use crate::protocol::degeneration::collapse_stray_closers;
use crate::protocol::native::strip_native_envelopes;
use crate::protocol::pyjson::{PyDict, PyVal, py_loads, py_strip};

const ACTION_DQ: &str = "\"action\"";
const ACTION_SQ: &str = "'action'";

fn fence_tool_json_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?im)```[ \t]*tool_json[ \t]*\r?\n([\s\S]*?)^```[ \t]*\r?$").expect("内置正则")
    })
}

fn fence_tool_name_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?m)```[ \t]*tool:([A-Za-z0-9_.-]+)[ \t]*\r?\n([\s\S]*?)^```[ \t]*\r?$")
            .expect("内置正则")
    })
}

fn xml_function_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"<function=([A-Za-z0-9_-]+)>[\s\S]*?</function>").expect("内置正则")
    })
}

fn xml_tool_call_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"</?tool_call[ \t]*>").expect("内置正则"))
}

fn fence_tool_json_open_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)```[ \t]*tool_json[ \t]*\r?\n").expect("内置正则"))
}

fn close_fence_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^```[ \t]*\r?$").expect("内置正则"))
}

fn inner_fence_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?m)^[ \t]*```").expect("内置正则"))
}

/// ` ```tool_json ` 的 body 是不是旧协议形状。
fn body_is_old_proto_json(body: &str) -> bool {
    if inner_fence_re().is_match(body) {
        return false;
    }
    let s = py_strip(body);
    if s.is_empty() {
        return false;
    }
    match py_loads(s) {
        Ok(PyVal::Dict(d)) => d.has("action") || d.has("tool"),
        Ok(_) => false,
        // 解不出（被截断 / 多段）⇒ 必须见到 "action" 才认（宁漏勿误伤）
        Err(_) => s.contains(ACTION_DQ) || s.contains(ACTION_SQ),
    }
}

/// ` ```tool:<名字> ` 的 body：空或能解出 dict 才算。
fn body_is_json_dict_or_empty(body: &str) -> bool {
    if inner_fence_re().is_match(body) {
        return false;
    }
    let s = py_strip(body);
    if s.is_empty() {
        return true;
    }
    matches!(py_loads(s), Ok(PyVal::Dict(_)))
}

/// 把 `keep(body) == true` 的匹配整块删掉（返回删掉的块数）。
fn delete_blocks(
    text: &str,
    re: &Regex,
    body_idx: usize,
    del: impl Fn(&str) -> bool,
) -> (String, usize) {
    let mut out = String::new();
    let mut pos = 0usize;
    let mut n = 0usize;
    for caps in re.captures_iter(text) {
        let m = caps.get(0).expect("group 0");
        out.push_str(&text[pos..m.start()]);
        let body = caps.get(body_idx).map(|c| c.as_str()).unwrap_or("");
        if del(body) {
            n += 1;
        } else {
            out.push_str(m.as_str());
        }
        pos = m.end();
    }
    out.push_str(&text[pos..]);
    (out, n)
}

/// `stripOldProtocol(text)` ⇒ `(out, n)`；`n` = 被吞掉的旧协议外壳**块数**。
pub fn strip_old_protocol(text: &str) -> (String, usize) {
    if text.is_empty() {
        return (text.to_owned(), 0);
    }
    let mut out = text.to_owned();
    let mut n = 0usize;

    // ① ```tool_json 闭合围栏
    let (o, k) = delete_blocks(&out, fence_tool_json_re(), 1, body_is_old_proto_json);
    out = o;
    n += k;

    // ② ```tool:<名字> 闭合围栏
    let (o, k) = delete_blocks(&out, fence_tool_name_re(), 2, body_is_json_dict_or_empty);
    out = o;
    n += k;

    // ③ 标签式 <function=…>…</function>（顺带清掉空壳 <tool_call>）
    let xml_hits = xml_function_re().find_iter(&out).count();
    if xml_hits > 0 {
        out = xml_function_re().replace_all(&out, "").into_owned();
        out = xml_tool_call_tag_re().replace_all(&out, "").into_owned();
        n += xml_hits;
    }

    // ④ 未闭合的 ```tool_json（后面没有合法闭合围栏）
    let mut from = 0usize;
    while let Some(m) = fence_tool_json_open_re().find_at(&out, from) {
        let body_start = m.end();
        let rest = &out[body_start..];
        if close_fence_re().is_match(rest) {
            // 有闭合围栏 ⇒ ① 已经判过（没吞说明 body 不是协议形状），跳过
            from = body_start;
            continue;
        }
        if rest.contains(ACTION_DQ) || rest.contains(ACTION_SQ) {
            out.truncate(m.start());
            n += 1;
        }
        break;
    }

    (out, n)
}

fn with_content(m: &PyDict, content: PyVal) -> PyDict {
    let mut d = PyDict::new();
    for (k, v) in m.iter() {
        if k == "content" {
            d.set(k.clone(), content.clone());
        } else {
            d.set(k.clone(), v.clone());
        }
    }
    d
}

/// 多模态 content 数组：只动 text 段。
fn strip_content_array(
    items: &[PyVal],
    f: impl Fn(&str) -> (String, usize),
) -> (Vec<PyVal>, usize) {
    let mut n = 0usize;
    let mut out: Vec<PyVal> = Vec::with_capacity(items.len());
    for it in items {
        let mut replaced = it.clone();
        if let PyVal::Dict(d) = it
            && let Some(PyVal::Str(t)) = d.get("text")
        {
            let (out_t, k) = f(t);
            if k > 0 {
                n += k;
                let mut nd = PyDict::new();
                for (key, v) in d.iter() {
                    if key == "text" {
                        nd.set(key.clone(), PyVal::Str(out_t.clone()));
                    } else {
                        nd.set(key.clone(), v.clone());
                    }
                }
                replaced = PyVal::Dict(nd);
            }
        }
        out.push(replaced);
    }
    (out, n)
}

/// 单条消息：content 是字符串或多模态数组；`tool_calls` **不动**。
fn strip_message(m: &PyVal) -> (PyVal, usize, usize) {
    let PyVal::Dict(d) = m else {
        return (m.clone(), 0, 0);
    };
    let is_assistant = matches!(d.get("role"), Some(PyVal::Str(r)) if r == "assistant");
    let c = d.get("content").cloned().unwrap_or(PyVal::None);
    let mut n = 0usize;
    let mut native = 0usize;
    let mut content = c.clone();
    match &c {
        PyVal::Str(text) => {
            let (mut out, k) = strip_old_protocol(text);
            n = k;
            if is_assistant {
                let (o, nv) = strip_native_envelopes(&out);
                if nv > 0 {
                    native = nv;
                    out = o;
                }
            } else {
                // ⭐ 入站也过滤：user / tool / system 里同样可能存着退化连片。
                //   ⚠️ 只塌陷退化连片，不剥合法信封。
                let (o, cg) = collapse_stray_closers(&out);
                if cg > 0 {
                    native = cg;
                    out = o;
                }
            }
            if n > 0 || native > 0 {
                content = PyVal::Str(out);
            }
        }
        PyVal::List(items) => {
            let (items1, k) = strip_content_array(items, strip_old_protocol);
            n = k;
            let mut items = items1;
            if is_assistant {
                let (items2, nv) = strip_content_array(&items, strip_native_envelopes);
                if nv > 0 {
                    native = nv;
                    items = items2;
                }
            } else {
                let (items3, cg) = strip_content_array(&items, collapse_stray_closers);
                if cg > 0 {
                    native = cg;
                    items = items3;
                }
            }
            if n > 0 || native > 0 {
                content = PyVal::List(items);
            }
        }
        _ => {}
    }
    if n == 0 && native == 0 {
        return (m.clone(), 0, 0);
    }
    (PyVal::Dict(with_content(d, content)), n, native)
}

/// `stripOldProtocolMessages(msgs)` ⇒ `(msgs, n, native)`。
///
/// ⚠️ **不原地改**：没命中的消息原样返回（逐字不变），命中的消息复制一份、只换 content。
pub fn strip_old_protocol_messages(msgs: &[PyVal]) -> (Vec<PyVal>, usize, usize) {
    let mut total = 0usize;
    let mut native_total = 0usize;
    let mut out: Vec<PyVal> = Vec::with_capacity(msgs.len());
    for m in msgs {
        let (msg, n, native) = strip_message(m);
        total += n;
        native_total += native;
        out.push(msg);
    }
    (out, total, native_total)
}
