//! native —— 各家模型的**原生工具调用信封**兜底识别。
//!
//! TS `src/protocol/native.ts`（639 行）的逐条移植。只做**解析侧兜底**：
//! `<tool>` 标签协议一个字节不改，只有在没解析出任何 `<tool>` 调用时才认原生信封。
//!
//! ⛔ 加新家族前先去官方源把形状查实（用户 2026-12-07 纠正：**不许拿别的版本的模型当依据**）：
//! - ① DeepSeek DSML：生产真吐过，形状按实测字节（`｜DSML｜` 单竖线为官方，
//!   解析侧容忍 1~2 根、左右不对称、无名闭合标签、不写 `</invoke>`）
//! - ② Kimi K3 XTML：官方 `encoding_k3.py` 的渲染规则；三个结构标记**都不是 special token**
//!   ⇒ 生成侧可能写坏（少 `<` / 多 `|` / 吞引号）⇒ 解析必须容忍
//! - ③ GLM-5.x `<arg_key>/<arg_value>` 与 ④ Qwen3.8 `<function=…>/<parameter=…>`：
//!   两者都在 `<tool_call>` 块里（2026-12-07 实抓官方 chat_template.jinja）
//!
//! ⚠️ 内部区间用**字节**下标（要切片），只有对外返回的 `spans` 换成**码点**（与 tags 同口径）。

use regex::Regex;
use std::sync::OnceLock;

use super::tags::{Blocked, Call, CpIndex, Diag, ToolSpecs, coerce, trim_tag_value};
use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads, py_strip};

// ── 内部结构 ────────────────────────────────────────────────────────────

/// 文本形态的键值：[键, 原文, 是否字符串（"true"/"false"）]
type Kv = (String, String, String);

/// 一个认出来的原生调用块。
struct RawBlock {
    name: String,
    span: (usize, usize),
    /// JSON 形态的参数表（Kimi XTML 的 `<|open|>json` 块）
    args: Option<PyDict>,
    /// 文本形态的键值（DSML parameter / XTML argument）
    kv: Option<Vec<Kv>>,
    /// 认出来了但不能用（截断 / 参数坏）
    reason: &'static str,
}

#[derive(Default)]
struct Scan {
    blocks: Vec<RawBlock>,
    spans: Vec<(usize, usize)>,
    truncated: bool,
    families: Vec<&'static str>,
    /// 上游把闭合标签写成无名 `</｜DSML｜>` 的次数（2026-12-07 生产实证）
    abbrev: usize,
    /// 上游**不写 `</invoke>`**、只靠外层 `</calls>` 收口的次数（2026-12-08 生产实证）
    outer_closed: usize,
    /// 分隔符只写一侧竖线的标签数（2026-12-08 生产实证）
    one_sided: usize,
}

fn note_family(out: &mut Scan, f: &'static str) {
    if !out.families.contains(&f) {
        out.families.push(f);
    }
}

macro_rules! re {
    ($cell:ident, $pat:expr) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new($pat).expect("native: 正则写错了"))
    }};
}

fn attr_re() -> &'static Regex {
    re!(
        ATTR_RE,
        r#"([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"#
    )
}

/// 弯引号（生产实证：`name=“message”`）
fn curly_re() -> &'static Regex {
    re!(
        CURLY_RE,
        "^(?:[\u{201c}\u{201d}\u{2018}\u{2019}]+)|(?:[\u{201c}\u{201d}\u{2018}\u{2019}]+)$"
    )
}

fn has_curly(s: &str) -> bool {
    s.chars()
        .any(|c| matches!(c, '\u{201c}' | '\u{201d}' | '\u{2018}' | '\u{2019}'))
}

fn unquote(v: &str) -> String {
    if v.is_empty() || !has_curly(v) {
        return v.to_owned();
    }
    curly_re().replace_all(v, "").into_owned()
}

/// 参数名：正常是 `name="x"`；模型写坏时也可能只有 `="x"`（生产实证：
/// `</｜DSML｜ parameter="command">` / `<｜DSML｜ parameter="command">`）。
fn param_name_of(attrs: &str) -> String {
    let n = attr_of(attrs, "name");
    if !n.is_empty() {
        return n;
    }
    let Some(rest) = attrs.trim_start().strip_prefix('=') else {
        return String::new();
    };
    let rest = rest.trim_start();
    for q in ['"', '\''] {
        if let Some(r) = rest.strip_prefix(q)
            && let Some(end) = r.find(q)
        {
            return r[..end].to_owned();
        }
    }
    let end = rest
        .find(|c: char| c.is_whitespace() || c == '>')
        .unwrap_or(rest.len());
    rest[..end].to_owned()
}

fn attr_of(s: &str, key: &str) -> String {
    for cap in attr_re().captures_iter(s) {
        if cap.get(1).map(|m| m.as_str()) == Some(key) {
            let raw = cap
                .get(2)
                .or_else(|| cap.get(3))
                .or_else(|| cap.get(4))
                .map(|m| m.as_str())
                .unwrap_or("");
            return unquote(raw);
        }
    }
    String::new()
}

// ── ① DeepSeek DSML ─────────────────────────────────────────────────────

/// 带 `｜DSML｜` 前缀的标签（两侧各容忍 0~2 根竖线，但循环里要求至少一侧有）
fn dsml_tag_re() -> &'static Regex {
    re!(
        DSML_TAG_RE,
        r"<(/?)[｜|]{0,2}\s*DSML\s*[｜|]{0,2}\s*([A-Za-z_][A-Za-z0-9_]*)?([^>]*)>"
    )
}

/// 裸标签通道（上游完全丢掉前缀）：只在文本里确实有裸 `<invoke>/<calls>` 时启用
fn bare_dsml_tag_re() -> &'static Regex {
    re!(
        BARE_DSML_TAG_RE,
        r"(?i)<(/?)\s*(calls|invoke|parameter|function_call|function_calls)(?-u:\b)([^>]*)>"
    )
}

/// 至少一侧有竖线才算 DSML 标签（否则那是正文里提到 DSML 这个词）
fn dsml_body_has_bar(matched: &str) -> (bool, bool, bool) {
    let body = matched.strip_prefix('<').unwrap_or(matched);
    let body = body.strip_prefix('/').unwrap_or(body);
    let has_left = body.starts_with('｜') || body.starts_with('|');
    let has_right = match body.find("DSML") {
        Some(i) => body[i + 4..].trim_start().starts_with(['｜', '|']),
        None => false,
    };
    (has_left, has_right, true)
}

fn scan_dsml(src: &str, out: &mut Scan, bare: bool) {
    let re = if bare {
        bare_dsml_tag_re()
    } else {
        dsml_tag_re()
    };
    let mut outer_start: Option<usize> = None;
    let mut outer_end: Option<usize> = None;
    let mut inv: Option<(String, usize, Vec<Kv>)> = None;
    let mut p_open: Option<(String, String, usize)> = None;
    let mut seen = false;

    for cap in re.captures_iter(src) {
        let whole = cap.get(0).expect("group 0");
        let matched = whole.as_str();
        if !bare {
            let (has_left, has_right, _) = dsml_body_has_bar(matched);
            if !has_left && !has_right {
                continue;
            }
            if !has_left || !has_right {
                out.one_sided += 1;
            }
        }
        seen = true;
        let closing = cap.get(1).map(|m| m.as_str()).unwrap_or("") == "/";

        let tag = cap
            .get(2)
            .map(|m| m.as_str().to_lowercase())
            .unwrap_or_default();
        let attrs = cap.get(3).map(|m| m.as_str()).unwrap_or("");
        let tag_end = whole.end();

        if tag.is_empty() {
            // ⭐ 无名标签（`</｜DSML｜>`）：按最近的未闭合块收口 —— 先 parameter，再 invoke
            if closing {
                if let (Some((k, str_flag, start)), Some(inv_cur)) = (p_open.take(), inv.as_mut()) {
                    inv_cur.2.push((
                        k,
                        trim_tag_value(&src[start..whole.start()]).to_owned(),
                        str_flag,
                    ));
                    out.abbrev += 1;
                } else if let Some(inv_cur) = inv.take() {
                    let (name, start, kv) = inv_cur;
                    out.blocks.push(RawBlock {
                        name: if name.is_empty() {
                            "?".into()
                        } else {
                            name.clone()
                        },
                        span: (start, tag_end),
                        args: None,
                        kv: Some(kv),
                        reason: if name.is_empty() {
                            "native_no_name"
                        } else {
                            ""
                        },
                    });
                    out.abbrev += 1;
                }
            }
            continue;
        }

        if tag == "calls" || tag == "function_calls" {
            if !closing {
                if outer_start.is_none() {
                    outer_start = Some(whole.start());
                }
            } else {
                outer_end = Some(tag_end);
            }
            continue;
        }

        if tag == "invoke" || tag == "function_call" {
            if !closing {
                if let Some((name, start, _)) = inv.take() {
                    out.truncated = true;
                    out.blocks.push(RawBlock {
                        name: if name.is_empty() { "?".into() } else { name },
                        span: (start, src.len()),
                        args: None,
                        kv: None,
                        reason: "native_truncated",
                    });
                }
                inv = Some((attr_of(attrs, "name"), whole.start(), Vec::new()));
                p_open = None;
            } else if let Some((name, start, kv)) = inv.take() {
                out.blocks.push(RawBlock {
                    name: if name.is_empty() {
                        "?".into()
                    } else {
                        name.clone()
                    },
                    span: (start, tag_end),
                    args: None,
                    kv: Some(kv),
                    reason: if name.is_empty() {
                        "native_no_name"
                    } else {
                        ""
                    },
                });
                p_open = None;
            }
            continue;
        }

        // ⭐ 上游吞掉 `parameter name=`（生产实证 `<｜DSML｜ command" string="true">`）
        //    ⇒ 名字后面**直接跟引号**时按参数开标签认。
        if !closing
            && tag != "parameter"
            && tag != "calls"
            && tag != "function_calls"
            && tag != "invoke"
            && tag != "function_call"
            && p_open.is_none()
            && inv.is_some()
            && attrs.trim_start().starts_with('"')
        {
            let k = tag.clone();
            let synth = format!("name=\"{k}\" {}", attrs.trim_start());
            p_open = Some((k, attr_of(&synth, "string"), tag_end));
            continue;
        }

        if tag == "parameter" {
            let k = param_name_of(attrs);
            let str_flag = attr_of(attrs, "string");
            if !closing {
                // ⭐ invoke 整行丢了 ⇒ 建隐式块，工具名留空（由唯一匹配反推）
                if inv.is_none() && !bare {
                    inv = Some((String::new(), whole.start(), Vec::new()));
                }
                if inv.is_none() {
                    continue;
                }
                p_open = Some((k, str_flag, tag_end));
            } else if p_open.is_some() {
                if let (Some((k, str_flag, start)), Some(inv_cur)) = (p_open.take(), inv.as_mut()) {
                    inv_cur.2.push((
                        k,
                        trim_tag_value(&src[start..whole.start()]).to_owned(),
                        str_flag,
                    ));
                }
            } else if !k.is_empty() {
                // ⭐ 模型把**开**标签写成闭合形状 `</｜DSML｜ parameter="command">`
                //    （多一个 `/`）⇒ 当成开标签：值从 tag_end 起，等下一个收尾。
                //    连 invoke 都丢了 ⇒ 建隐式块，工具名由「必填参数唯一匹配」反推。
                if inv.is_none() && !bare {
                    inv = Some((String::new(), whole.start(), Vec::new()));
                }
                if inv.is_none() {
                    continue;
                }
                p_open = Some((k, str_flag, tag_end));
            }
            continue;
        }
    }

    if !seen {
        return;
    }
    note_family(out, "dsml");

    if let Some((name, start, kv)) = inv {
        // ⭐ 上游根本不写 `</invoke>`，只用外层 `</calls>` 收口 ⇒ 三条件才认：
        //    外层闭合、闭合在块之后、每个 parameter 都已收尾
        let outer_closed = outer_end.is_some_and(|e| e > start) && p_open.is_none();
        if !name.is_empty() && !outer_closed {
            out.truncated = true;
            out.blocks.push(RawBlock {
                name,
                span: (start, src.len()),
                args: None,
                kv: None,
                reason: "native_truncated",
            });
        } else if !name.is_empty() {
            out.outer_closed += 1;
            out.blocks.push(RawBlock {
                name,
                span: (start, outer_end.unwrap_or(src.len())),
                args: None,
                kv: Some(kv),
                reason: "",
            });
        } else {
            out.blocks.push(RawBlock {
                name: "?".into(),
                span: (start, src.len()),
                args: None,
                kv: Some(kv),
                reason: "native_no_name",
            });
        }
    }

    if let Some(start) = outer_start {
        match outer_end {
            Some(e) if e > start => out.spans.push((start, e)),
            _ => {
                out.truncated = true;
                out.spans.push((start, src.len()));
            }
        }
    }
}

// ── ② Kimi K3：XTML 段 ─────────────────────────────────────────────────

fn xtml_mark_re() -> &'static Regex {
    re!(XTML_MARK_RE, r"<?\|{1,2}(open|close)\|{1,2}>")
}

fn xtml_sep_re() -> &'static Regex {
    re!(XTML_SEP_RE, r"<?\|{1,2}sep\|{1,2}>")
}

/// 宽松取属性：引号没闭合也认（实证：`type="string<|sep|>`）
fn attr_lenient_re() -> &'static Regex {
    re!(
        ATTR_LENIENT_RE,
        r#"([A-Za-z_][A-Za-z0-9_.-]*)[ \t]*=[ \t]*(?:"([^"]*)"?|'([^']*)'?|([^\s>]+))"#
    )
}

fn attr_of_lenient(s: &str, key: &str) -> String {
    for cap in attr_lenient_re().captures_iter(s) {
        if cap.get(1).map(|m| m.as_str()) == Some(key) {
            let raw = cap
                .get(2)
                .or_else(|| cap.get(3))
                .or_else(|| cap.get(4))
                .map(|m| m.as_str())
                .unwrap_or("");
            return unquote(raw);
        }
    }
    String::new()
}

/// XTML 属性值只转义两处（`&quot;` / `&amp;`），且 `&amp;` 要**最后**还原
fn unescape_attr(v: &str) -> String {
    v.replace("&quot;", "\"").replace("&amp;", "&")
}

fn tag_head_re() -> &'static Regex {
    re!(TAG_HEAD_RE, r"^([A-Za-z_][A-Za-z0-9_]*)")
}

fn argument_key_re() -> &'static Regex {
    re!(ARGUMENT_KEY_RE, r"argument[ \t]+key=")
}

fn scan_kimi_xtml(src: &str, out: &mut Scan) {
    let mut outer_start: Option<usize> = None;
    let mut outer_end: Option<usize> = None;
    let mut seen_call = false;
    let mut cur: Option<(String, usize, Vec<Kv>, Option<String>)> = None; // name/start/kv/json
    let mut arg_open: Option<(String, String, usize)> = None; // key/type/start
    let mut json_start: Option<usize> = None;

    for m in xtml_mark_re().captures_iter(src) {
        let whole = m.get(0).expect("group 0");
        let kind = m.get(1).map(|g| g.as_str()).unwrap_or("");
        let head_start = whole.end();
        let sm = match xtml_sep_re().find(&src[head_start..]) {
            Some(s) => s,
            None => {
                // 标记后面没有分隔符 ⇒ 这个标签认不出；正在调用里 ⇒ 判截断
                if seen_call || cur.is_some() || arg_open.is_some() {
                    out.truncated = true;
                }
                break;
            }
        };
        let sep_at = head_start + sm.start();
        let head = &src[head_start..sep_at];
        let tag_end = head_start + sm.end();
        let Some(nm) = tag_head_re().captures(head) else {
            continue;
        };
        let tag = nm.get(1).map(|g| g.as_str()).unwrap_or("");
        let attrs = &head[nm.get(0).map(|g| g.end()).unwrap_or(0)..];

        if kind == "open" {
            if tag == "tools" {
                if outer_start.is_none() {
                    outer_start = Some(whole.start());
                }
            } else if tag == "call" {
                seen_call = true;
                if let Some((name, start, ..)) = cur.take() {
                    out.truncated = true;
                    out.blocks.push(RawBlock {
                        name: if name.is_empty() { "?".into() } else { name },
                        span: (start, src.len()),
                        args: None,
                        kv: None,
                        reason: "native_truncated",
                    });
                }
                cur = Some((
                    unescape_attr(&attr_of_lenient(attrs, "tool")),
                    whole.start(),
                    Vec::new(),
                    None,
                ));
                arg_open = None;
                json_start = None;
            } else if tag == "argument" {
                arg_open = Some((
                    unescape_attr(&attr_of_lenient(attrs, "key")),
                    attr_of_lenient(attrs, "type"),
                    tag_end,
                ));
            } else if tag == "json" {
                json_start = Some(tag_end);
            }
            continue;
        }

        // close
        if tag == "argument" {
            if let (Some((key, ty, start)), Some(cur_cur)) = (arg_open.take(), cur.as_mut()) {
                let raw = src[start..whole.start()].to_owned();
                let flag = if ty == "string" { "true" } else { "false" };
                cur_cur.2.push((key, raw, flag.to_owned()));
            }
        } else if tag == "json" {
            if let (Some(start), Some(cur_cur)) = (json_start.take(), cur.as_mut()) {
                cur_cur.3 = Some(src[start..whole.start()].to_owned());
            }
        } else if tag == "call" {
            if let Some((name, start, kv, json)) = cur.take() {
                let mut args: Option<PyDict> = None;
                let mut reason: &'static str = if name.is_empty() {
                    "native_no_name"
                } else {
                    ""
                };
                if let Some(j) = json {
                    match py_loads(py_strip(&j)) {
                        Ok(PyVal::Dict(d)) => args = Some(d),
                        _ => {
                            reason = if reason.is_empty() {
                                "native_bad_args"
                            } else {
                                reason
                            }
                        }
                    }
                }
                // ⛔ 段里声明了 argument 却一个都没解析出来 ⇒ 拒绝派发（派空参数只会让客户端报 Missing key）
                if reason.is_empty()
                    && args.is_none()
                    && kv.is_empty()
                    && argument_key_re().is_match(&src[start..tag_end])
                {
                    reason = "native_bad_args";
                }
                let has_args = args.is_some();
                out.blocks.push(RawBlock {
                    name: if name.is_empty() { "?".into() } else { name },
                    span: (start, tag_end),
                    args,
                    kv: if has_args { None } else { Some(kv) },
                    reason,
                });
                arg_open = None;
                json_start = None;
            }
        } else if tag == "tools" {
            outer_end = Some(tag_end);
        }
    }

    if !seen_call {
        return;
    }
    note_family(out, "kimi");
    if let Some((name, start, ..)) = cur {
        out.truncated = true;
        out.blocks.push(RawBlock {
            name: if name.is_empty() { "?".into() } else { name },
            span: (start, src.len()),
            args: None,
            kv: None,
            reason: "native_truncated",
        });
    }
    if let Some(start) = outer_start {
        match outer_end {
            Some(e) if e > start => out.spans.push((start, e)),
            _ => {
                out.truncated = true;
                out.spans.push((start, src.len()));
            }
        }
    }
}

// ── ③ GLM-5.x 与 ④ Qwen3.8：<tool_call> 块 ──────────────────────────────

fn tc_open_re() -> &'static Regex {
    re!(TC_OPEN_RE, "<\u{200b}?tool_call\u{200b}?[ \t]*>")
}

fn tc_close_re() -> &'static Regex {
    re!(TC_CLOSE_RE, "</\u{200b}?tool_call\u{200b}?[ \t]*>")
}

fn glm_pair_re() -> &'static Regex {
    re!(
        GLM_PAIR_RE,
        r"(?s)<arg_key\s*>(.*?)</arg_key\s*>\s*<arg_value\s*>(.*?)</arg_value\s*>"
    )
}

fn qwen_fn_re() -> &'static Regex {
    re!(
        QWEN_FN_RE,
        r"(?s)<function=([A-Za-z0-9_.\-]+)\s*>(.*?)</function\s*>"
    )
}

fn qwen_param_re() -> &'static Regex {
    re!(
        QWEN_PARAM_RE,
        r"(?s)<parameter=([A-Za-z0-9_.\-]+)\s*>(.*?)</parameter\s*>"
    )
}

fn glm_name_re() -> &'static Regex {
    re!(GLM_NAME_RE, r"^([A-Za-z0-9_.\-:]+)")
}

fn scan_tool_call_blocks(src: &str, out: &mut Scan) {
    for m in tc_open_re().captures_iter(src) {
        let whole = m.get(0).expect("group 0");
        let open_start = whole.start();
        let open_end = whole.end();
        let rest = &src[open_end..];
        let cm = tc_close_re().find(rest);
        let body = match cm {
            Some(c) => &rest[..c.start()],
            None => rest,
        };
        let block_end = match cm {
            Some(c) => open_end + c.end(),
            None => src.len(),
        };

        // ④ Qwen 方言：<function=名字> … </function>
        if body.contains("<function=") {
            let mut any = false;
            for fm in qwen_fn_re().captures_iter(body) {
                any = true;
                let fwhole = fm.get(0).expect("group 0");
                let name = py_strip(fm.get(1).map(|g| g.as_str()).unwrap_or("")).to_owned();
                let mut kv: Vec<Kv> = Vec::new();
                for pm in qwen_param_re().captures_iter(fm.get(2).map(|g| g.as_str()).unwrap_or(""))
                {
                    let key = py_strip(pm.get(1).map(|g| g.as_str()).unwrap_or("")).to_owned();
                    let raw =
                        trim_tag_value(pm.get(2).map(|g| g.as_str()).unwrap_or("")).to_owned();
                    kv.push((key, raw, "true".into()));
                }
                out.blocks.push(RawBlock {
                    name: if name.is_empty() {
                        "?".into()
                    } else {
                        name.clone()
                    },
                    span: (open_end + fwhole.start(), open_end + fwhole.end()),
                    args: None,
                    kv: Some(kv),
                    reason: if name.is_empty() {
                        "native_no_name"
                    } else {
                        ""
                    },
                });
            }
            note_family(out, "qwen");
            if !any {
                // 有 <function= 却没有闭合 ⇒ 截断（半截命令不许执行）
                out.truncated = true;
                out.blocks.push(RawBlock {
                    name: "?".into(),
                    span: (open_start, src.len()),
                    args: None,
                    kv: None,
                    reason: "native_truncated",
                });
                break;
            }
            if cm.is_none() {
                out.truncated = true;
            }
            out.spans.push((open_start, block_end));
            continue;
        }

        // ③ GLM 方言：函数名 + <arg_key>/<arg_value> 对
        let mut pairs: Vec<Kv> = Vec::new();
        for pm in glm_pair_re().captures_iter(body) {
            let key = py_strip(pm.get(1).map(|g| g.as_str()).unwrap_or("")).to_owned();
            let raw = trim_tag_value(pm.get(2).map(|g| g.as_str()).unwrap_or("")).to_owned();
            pairs.push((key, raw, "true".into()));
        }
        // ⛔ 完全没有 <arg_key 就不认（正文里提到 <tool_call> 不许误伤）；
        //    有 <arg_key 就算一对都没闭合也**要认** —— 否则截断的残片漏给客户端
        if pairs.is_empty() && !body.contains("<arg_key") {
            continue;
        }
        let stripped = py_strip(body);
        let name = glm_name_re()
            .captures(stripped)
            .and_then(|c| c.get(1))
            .map(|g| g.as_str().to_owned())
            .unwrap_or_default();
        note_family(out, "glm");
        if cm.is_none() {
            out.truncated = true;
            out.blocks.push(RawBlock {
                name: if name.is_empty() { "?".into() } else { name },
                span: (open_start, src.len()),
                args: None,
                kv: None,
                reason: "native_truncated",
            });
            break;
        }
        let reason = if name.is_empty() {
            "native_no_name"
        } else if pairs.is_empty() {
            "native_bad_args"
        } else {
            ""
        };
        out.blocks.push(RawBlock {
            name: if name.is_empty() { "?".into() } else { name },
            span: (open_start, block_end),
            args: None,
            kv: Some(pairs),
            reason,
        });
    }
}

// ── 汇总扫描 ────────────────────────────────────────────────────────────

fn bare_tag_guard_re() -> &'static Regex {
    re!(
        BARE_GUARD_RE,
        r"(?i)</?(invoke|calls|function_call|function_calls)(?-u:\b)[^>]*>"
    )
}

fn xtml_guard_re() -> &'static Regex {
    re!(XTML_GUARD_RE, r"<?\|{1,2}open\|{1,2}>")
}

fn scan_all(src: &str) -> Scan {
    let mut out = Scan::default();
    if src.is_empty() {
        return out;
    }
    if src.contains("DSML") {
        scan_dsml(src, &mut out, false);
    } else if bare_tag_guard_re().is_match(src) {
        // 没有 ｜DSML｜ 前缀，但有裸 <invoke>/<calls> ⇒ 容忍（不许静默丢）
        scan_dsml(src, &mut out, true);
    }
    if xtml_guard_re().is_match(src) {
        scan_kimi_xtml(src, &mut out);
    }
    if src.contains("tool_call") {
        scan_tool_call_blocks(src, &mut out);
    }
    out
}

// ── 对外入口 ────────────────────────────────────────────────────────────

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct NativeParse {
    pub calls: Vec<Call>,
    pub blocked: Vec<Blocked>,
    pub truncated: bool,
    /// **码点**下标（与 tags 同口径）
    pub spans: Vec<(usize, usize)>,
    pub families: Vec<String>,
}

/// `string="false"` 的值必须是合法 JSON：解析不了就**不许**原样当字符串派发
/// （客户端按 schema 校验 ⇒ `Failed to parse arguments`，用户只看到乱码）。
/// 返回 None ⇒ 该块不可派发（交给 blocked + retry）。
fn typed_value(raw: &str, ty: &str) -> Option<PyVal> {
    match py_loads(py_strip(raw)) {
        Ok(v) => Some(v),
        Err(_) => {
            let t = ty.to_ascii_lowercase();
            if matches!(
                t.as_str(),
                "integer" | "number" | "boolean" | "object" | "array"
            ) {
                None
            } else {
                Some(PyVal::Str(raw.to_owned()))
            }
        }
    }
}

/// 把认出来的原生信封变成可派发的调用。
/// 认出来却派发不了 ⇒ `blocked`（调用方必须记 proto_broken，不许静默当正文）。
pub fn extract_native_calls(
    text: &str,
    allowed: &[String],
    specs: &ToolSpecs,
    diag: &mut Diag,
) -> NativeParse {
    let sc = scan_all(text);
    let idx = CpIndex::new(text);
    let mut out = NativeParse {
        spans: sc
            .spans
            .iter()
            .map(|(s, e)| (idx.of(*s), idx.of(*e)))
            .collect(),
        families: sc.families.iter().map(|f| (*f).to_owned()).collect(),
        ..Default::default()
    };
    out.truncated = sc.truncated;

    let empty_spec = super::tags::ToolSpec::default();

    for b in &sc.blocks {
        out.spans.push((idx.of(b.span.0), idx.of(b.span.1)));
        if !b.reason.is_empty() {
            // ⭐ 唯一能救的残缺：工具名缺失、参数齐全（上游丢了 invoke 行）。
            //   纪律：不许猜 —— 只有「按参数名恰好唯一匹配一个工具」时才派，并留痕。
            let mut rescued = false;
            if b.reason == "native_no_name"
                && let Some(kv) = &b.kv
                && !kv.is_empty()
            {
                let keys: Vec<&str> = kv.iter().map(|(k, _, _)| k.as_str()).collect();
                let mut cands: Vec<&String> = Vec::new();
                for nm in allowed {
                    let Some(sp) = specs.get(nm) else { continue };
                    if sp.required.iter().all(|r| keys.contains(&r.as_str()))
                        && keys.iter().all(|k| sp.prop_type(k).is_some())
                    {
                        cands.push(nm);
                    }
                }
                if cands.len() == 1 {
                    let nm = cands[0];
                    let sp = &specs[nm];
                    let mut args = PyDict::new();
                    let mut bad = false;
                    for (k, raw, flag) in kv {
                        if k.is_empty() {
                            bad = true;
                            break;
                        }
                        if flag == "false" {
                            let ty = sp.prop_type(k).unwrap_or("any");
                            match typed_value(raw, ty) {
                                Some(v) => args.set(k.clone(), v),
                                None => {
                                    bad = true;
                                    break;
                                }
                            }
                        } else {
                            let ty = sp.prop_type(k).unwrap_or("any").to_owned();
                            let where_ = format!("{nm}.{k}");
                            args.set(k.clone(), coerce(raw, &ty, diag, &where_));
                        }
                    }
                    if !bad {
                        let miss: Vec<&String> =
                            sp.required.iter().filter(|k| !args.has(k)).collect();
                        if !miss.is_empty() {
                            let joined = miss
                                .iter()
                                .map(|s| s.as_str())
                                .collect::<Vec<_>>()
                                .join(",");
                            diag.note("native_missing_required", &format!("{nm}:{joined}"));
                        }
                        diag.note("native_name_inferred", &format!("implicit:{nm}"));
                        out.calls.push(Call {
                            name: nm.clone(),
                            args: py_dumps(&PyVal::Dict(args)).expect("dumps 不会失败"),
                        });
                        rescued = true;
                    }
                } else {
                    diag.note(
                        "native_name_ambiguous",
                        &format!(
                            "{}=>{}",
                            keys.join(","),
                            if cands.is_empty() {
                                "-".to_owned()
                            } else {
                                cands
                                    .iter()
                                    .map(|s| s.as_str())
                                    .collect::<Vec<_>>()
                                    .join("|")
                            }
                        ),
                    );
                }
            }
            if !rescued {
                out.blocked.push(Blocked {
                    name: b.name.clone(),
                    reason: b.reason.to_owned(),
                });
            }
            continue;
        }

        if !allowed.contains(&b.name) {
            out.blocked.push(Blocked {
                name: b.name.clone(),
                reason: "name_rejected".into(),
            });
            continue;
        }

        let spec = specs.get(&b.name).unwrap_or(&empty_spec);
        let mut bad_typed = false;
        let mut args = PyDict::new();
        if let Some(a) = &b.args {
            args = a.clone();
        } else {
            for (k, raw, flag) in b.kv.clone().unwrap_or_default() {
                if k.is_empty() {
                    out.blocked.push(Blocked {
                        name: b.name.clone(),
                        reason: "native_no_arg_name".into(),
                    });
                    args = PyDict::new();
                    break;
                }
                if flag == "false" {
                    let ty = spec.prop_type(&k).unwrap_or("any");
                    match typed_value(&raw, ty) {
                        Some(v) => args.set(k, v),
                        None => {
                            // ⛔ 不派发半坏参数：客户端会报「Failed to parse arguments」，
                            //    用户只看到乱码 ⇒ 交给 blocked + retry 让上游重发。
                            out.blocked.push(Blocked {
                                name: b.name.clone(),
                                reason: "native_bad_typed_value".into(),
                            });
                            args = PyDict::new();
                            bad_typed = true;
                            break;
                        }
                    }
                } else {
                    let ty = spec.prop_type(&k).unwrap_or("any").to_owned();
                    let where_ = format!("{}.{k}", b.name);
                    args.set(k.clone(), coerce(&raw, &ty, diag, &where_));
                }
            }
        }

        if bad_typed {
            continue;
        }

        // ⭐⭐ 生产事故 50113：块是完整的，只缺 description 这类展示用必填参数
        //    ⇒ 不注入空默认值（那等于替上游编造参数），也不 blocked（形状完整）
        //    ⇒ 只留痕，交给 usable + retry 收口（原样重发一次）
        let miss: Vec<&String> = spec.required.iter().filter(|k| !args.has(k)).collect();
        if !miss.is_empty() {
            let joined = miss
                .iter()
                .map(|s| s.as_str())
                .collect::<Vec<_>>()
                .join(",");
            diag.note("native_missing_required", &format!("{}:{joined}", b.name));
        }
        out.calls.push(Call {
            name: b.name.clone(),
            args: py_dumps(&PyVal::Dict(args)).expect("dumps 不会失败"),
        });
    }

    // 纪律③：容忍了残缺就要留痕（别让「上游写残、我们猜对了」这件事消失）
    if sc.abbrev > 0 {
        diag.note("native_abbrev_close", &sc.abbrev.to_string());
    }
    if sc.outer_closed > 0 {
        diag.note("native_outer_closed", &sc.outer_closed.to_string());
    }
    if sc.one_sided > 0 {
        diag.note("native_tag_onesided", &sc.one_sided.to_string());
    }
    out
}

/// 只剥不派发（入站历史清洗用）。返回 (清理后的正文, 剥掉的区间数)。
/// ⛔ 纪律③：吞掉必须留痕 ⇒ 调用方把 n 记进请求日志（native_stripped）。
pub fn strip_native_envelopes(text: &str) -> (String, usize) {
    if text.is_empty() {
        return (text.to_owned(), 0);
    }
    // ⭐⭐ 2026-12-13 生产事故：退化输出 = 成片无名闭合标签，旧逻辑一个 span 都不产生。
    //   ⇒ 先塌陷成片孤立闭合标签，再走原有扫描；塌陷个数并入 n。
    let (cg_out, cg_n) = super::degeneration::collapse_stray_closers(text);
    let src: &str = if cg_n > 0 { &cg_out } else { text };
    let sc = scan_all(src);
    if sc.spans.is_empty() && sc.blocks.is_empty() {
        return if cg_n > 0 {
            (cg_out, cg_n)
        } else {
            (text.to_owned(), 0)
        };
    }
    let mut spans: Vec<(usize, usize)> = sc.spans.clone();
    spans.extend(sc.blocks.iter().map(|b| b.span));
    spans.sort_by_key(|(s, _)| *s);
    let mut out = String::new();
    let mut pos = 0usize;
    for (s, e) in &spans {
        if *s < pos {
            continue;
        }
        out.push_str(&src[pos..*s]);
        pos = *e;
    }
    out.push_str(&src[pos..]);
    (out, spans.len() + cg_n)
}
