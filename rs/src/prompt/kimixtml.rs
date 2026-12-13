//! kimixtml —— 把**对话历史**渲染成 Kimi K3 原生 XTML 消息块（TS `src/prompt/kimixtml.ts`）。
//!
//! ⭐ 依据只来自官方源（encoding_k3.py，2026-12-07 实抓）：
//! 常量 `OPEN=<|open|>` / `CLOSE=<|close|>` / `SEP=<|sep|>` / `END_OF_MSG=<|end_of_msg|>`；
//! `_open_tag` / `_close_tag` / `_escape_attr_value` / `_append_text` 逐条对齐。
//!
//! 本文件是**第一刀**：模板常量 + 基础装配函数（不含参数解析 / 工具结果重排 / 整段历史渲染）。

use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_dumps_compact};
use crate::protocol::pystr::{py_str, py_truthy};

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

// ── 官方 _parse_arguments_object（strict=False 的 raw_decode）──────────────

pub type ArgTriple = (String, String, String);

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ArgParseError;

/// Python 的 C 扫描器是递归的；深层嵌套会 RecursionError ⇒ 按失败处理。
const MAX_DEPTH: usize = 1000;

struct Scanned {
    kind: &'static str,
    /// 只有字符串才有解码值
    decoded: Option<String>,
}

struct RawScanner<'a> {
    s: &'a str,
    chars: Vec<(usize, char)>,
    i: usize,
    depth: usize,
}

impl<'a> RawScanner<'a> {
    fn new(s: &'a str) -> Self {
        Self {
            s,
            chars: s.char_indices().collect(),
            i: 0,
            depth: 0,
        }
    }

    fn len(&self) -> usize {
        self.chars.len()
    }

    fn byte_idx(&self) -> usize {
        self.chars
            .get(self.i)
            .map(|(b, _)| *b)
            .unwrap_or(self.s.len())
    }

    fn cur(&self) -> Option<char> {
        self.chars.get(self.i).map(|(_, c)| *c)
    }

    fn fail<T>(&self) -> Result<T, ArgParseError> {
        Err(ArgParseError)
    }

    fn ws(&mut self) {
        while let Some(c) = self.cur() {
            if matches!(c, ' ' | '\t' | '\n' | '\r') {
                self.i += 1;
            } else {
                break;
            }
        }
    }

    fn next_char(&mut self) -> Option<char> {
        let c = self.cur();
        if c.is_some() {
            self.i += 1;
        }
        c
    }

    fn lit(&mut self, word: &str) -> Result<(), ArgParseError> {
        let w: Vec<char> = word.chars().collect();
        if self.chars.len() < self.i + w.len()
            || self.chars[self.i..self.i + w.len()]
                .iter()
                .map(|(_, c)| *c)
                .ne(w.iter().copied())
        {
            return self.fail();
        }
        self.i += w.len();
        Ok(())
    }

    fn value(&mut self) -> Result<Scanned, ArgParseError> {
        let Some(c) = self.cur() else {
            return self.fail();
        };
        match c {
            '"' => Ok(Scanned {
                kind: "string",
                decoded: Some(self.string()?),
            }),
            '{' => {
                self.object()?;
                Ok(Scanned {
                    kind: "object",
                    decoded: None,
                })
            }
            '[' => {
                self.array()?;
                Ok(Scanned {
                    kind: "array",
                    decoded: None,
                })
            }
            't' => {
                self.lit("true")?;
                Ok(Scanned {
                    kind: "boolean",
                    decoded: None,
                })
            }
            'f' => {
                self.lit("false")?;
                Ok(Scanned {
                    kind: "boolean",
                    decoded: None,
                })
            }
            'n' => {
                self.lit("null")?;
                Ok(Scanned {
                    kind: "null",
                    decoded: None,
                })
            }
            'N' => {
                self.lit("NaN")?;
                Ok(Scanned {
                    kind: "number",
                    decoded: None,
                })
            }
            'I' => {
                self.lit("Infinity")?;
                Ok(Scanned {
                    kind: "number",
                    decoded: None,
                })
            }
            '-' => {
                if self.s[self.byte_idx()..].starts_with("-Infinity") {
                    self.i += 9;
                    Ok(Scanned {
                        kind: "number",
                        decoded: None,
                    })
                } else {
                    self.number()
                }
            }
            '0'..='9' => self.number(),
            _ => self.fail(),
        }
    }

    fn number(&mut self) -> Result<Scanned, ArgParseError> {
        let digits = |sc: &Self, j: usize| sc.chars.get(j).map(|(_, c)| c.is_ascii_digit());
        if self.cur() == Some('-') {
            self.i += 1;
        }
        match self.cur() {
            Some('0') => self.i += 1,
            Some('1'..='9') => {
                self.i += 1;
                while digits(self, self.i) == Some(true) {
                    self.i += 1;
                }
            }
            _ => return self.fail(),
        }
        if self.cur() == Some('.') {
            self.i += 1;
            if digits(self, self.i) != Some(true) {
                return self.fail();
            }
            while digits(self, self.i) == Some(true) {
                self.i += 1;
            }
        }
        if matches!(self.cur(), Some('e' | 'E')) {
            self.i += 1;
            if matches!(self.cur(), Some('+' | '-')) {
                self.i += 1;
            }
            if digits(self, self.i) != Some(true) {
                return self.fail();
            }
            while digits(self, self.i) == Some(true) {
                self.i += 1;
            }
        }
        Ok(Scanned {
            kind: "number",
            decoded: None,
        })
    }

    fn object(&mut self) -> Result<(), ArgParseError> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return self.fail();
        }
        self.i += 1;
        self.ws();
        if self.cur() == Some('}') {
            self.i += 1;
            self.depth -= 1;
            return Ok(());
        }
        loop {
            self.ws();
            if self.cur() != Some('"') {
                return self.fail();
            }
            self.string()?;
            self.ws();
            if self.cur() != Some(':') {
                return self.fail();
            }
            self.i += 1;
            self.ws();
            self.value()?;
            self.ws();
            let c = self.cur();
            if c == Some(',') {
                self.i += 1;
                continue;
            }
            if c == Some('}') {
                self.i += 1;
                break;
            }
            return self.fail();
        }
        self.depth -= 1;
        Ok(())
    }

    fn array(&mut self) -> Result<(), ArgParseError> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return self.fail();
        }
        self.i += 1;
        self.ws();
        if self.cur() == Some(']') {
            self.i += 1;
            self.depth -= 1;
            return Ok(());
        }
        loop {
            self.ws();
            self.value()?;
            self.ws();
            let c = self.cur();
            if c == Some(',') {
                self.i += 1;
                continue;
            }
            if c == Some(']') {
                self.i += 1;
                break;
            }
            return self.fail();
        }
        self.depth -= 1;
        Ok(())
    }

    /// strict=False：字符串里的裸控制字符合法（Python json 的宽松模式）。
    fn string(&mut self) -> Result<String, ArgParseError> {
        self.i += 1;
        let mut out = String::new();
        loop {
            let Some(c) = self.cur() else {
                return self.fail();
            };
            if c == '"' {
                self.i += 1;
                return Ok(out);
            }
            if c == '\\' {
                self.i += 1;
                let Some(e) = self.cur() else {
                    return self.fail();
                };
                self.i += 1;
                match e {
                    '"' => out.push('"'),
                    '\\' => out.push('\\'),
                    '/' => out.push('/'),
                    'b' => out.push('\u{8}'),
                    'f' => out.push('\u{c}'),
                    'n' => out.push('\n'),
                    'r' => out.push('\r'),
                    't' => out.push('\t'),
                    'u' => {
                        let hex = self.hex4()?;
                        self.i += 4;
                        let cu = hex;
                        if (0xd800..=0xdbff).contains(&cu)
                            && self.cur() == Some('\\')
                            && self.chars.get(self.i + 1).map(|(_, c)| *c) == Some('u')
                        {
                            // 尝试合并代理对；看 4 位十六进制
                            let save = self.i;
                            self.i += 2;
                            if let Ok(cu2) = self.hex4()
                                && (0xdc00..=0xdfff).contains(&cu2)
                            {
                                self.i += 4;
                                let cp = 0x10000 + ((cu - 0xd800) << 10) + (cu2 - 0xdc00);
                                out.push(char::from_u32(cp).unwrap_or('\u{fffd}'));
                                continue;
                            }
                            self.i = save;
                        }
                        // ⚠️ 孤立代理项在 Rust `String` 里存不下：用 U+FFFD 占位（判据不覆盖）
                        out.push(char::from_u32(cu).unwrap_or('\u{fffd}'));
                    }
                    _ => return self.fail(),
                }
                continue;
            }
            out.push(c);
            self.i += 1;
        }
    }

    fn hex4(&self) -> Result<u32, ArgParseError> {
        if self.chars.len() < self.i + 4 {
            return Err(ArgParseError);
        }
        let mut v = 0u32;
        for k in 0..4 {
            let Some(c) = self.chars.get(self.i + k).map(|(_, c)| *c) else {
                return Err(ArgParseError);
            };
            let Some(d) = c.to_digit(16) else {
                return Err(ArgParseError);
            };
            v = v * 16 + d;
        }
        Ok(v)
    }
}

/// 官方 `_parse_arguments_object`：只解一层；非字符串值保留**原始 JSON 字面量**，
/// 字符串值用解码后的文本；右花括号之后的内容忽略。
pub fn parse_arguments_object(s: &str) -> Result<Vec<ArgTriple>, ArgParseError> {
    let mut sc = RawScanner::new(s);
    sc.ws();
    if sc.next_char() != Some('{') {
        return Err(ArgParseError);
    }
    sc.ws();
    if sc.i >= sc.len() {
        return Err(ArgParseError);
    }
    if sc.cur() == Some('}') {
        return Ok(Vec::new());
    }
    let mut out: Vec<ArgTriple> = Vec::new();
    loop {
        let k = sc.value()?;
        let Some(key) = k.decoded else {
            return Err(ArgParseError);
        };
        if k.kind != "string" {
            return Err(ArgParseError);
        }
        sc.ws();
        if sc.next_char() != Some(':') {
            return Err(ArgParseError);
        }
        sc.ws();
        let v_start = sc.byte_idx();
        let v = sc.value()?;
        let v_end = sc.byte_idx();
        let text = match v.decoded {
            Some(d) => d,
            None => s[v_start..v_end].to_owned(),
        };
        out.push((key, v.kind.to_owned(), text));
        sc.ws();
        let c = sc.next_char();
        sc.ws();
        if c == Some('}') {
            break;
        }
        if c == Some(',') {
            continue;
        }
        return Err(ArgParseError);
    }
    Ok(out)
}

/// 官方 `normalize_tool_arguments` 抛 TypeError 的情形（参数既不是 dict 也不是字符串）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct XtmlArgTypeError;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NormalizedArgs {
    pub args: Vec<ArgTriple>,
    /// `Some` ⇒ 整块 `<json type="object">` 原文
    pub json_block: Option<String>,
}

pub fn normalize_tool_arguments(a: &PyVal) -> Result<NormalizedArgs, XtmlArgTypeError> {
    match a {
        PyVal::None => Ok(NormalizedArgs {
            args: Vec::new(),
            json_block: None,
        }),
        PyVal::Dict(d) => {
            let out: Vec<ArgTriple> = d
                .iter()
                .map(|(k, v)| (k.clone(), xtml_type(v).to_owned(), xtml_value(v)))
                .collect();
            Ok(NormalizedArgs {
                args: out,
                json_block: None,
            })
        }
        PyVal::Str(s) => {
            if s.is_empty() {
                return Ok(NormalizedArgs {
                    args: Vec::new(),
                    json_block: None,
                });
            }
            match parse_arguments_object(s) {
                Ok(args) => Ok(NormalizedArgs {
                    args,
                    json_block: None,
                }),
                Err(_) => Ok(NormalizedArgs {
                    args: Vec::new(),
                    json_block: Some(s.clone()),
                }),
            }
        }
        _ => Err(XtmlArgTypeError),
    }
}

// ── 工具结果重排（官方 normalize_xtml_tool_result_messages）───────────────

fn role_str(m: &PyVal) -> String {
    let PyVal::Dict(d) = m else {
        return String::new();
    };
    match d.get("role") {
        Some(v) if py_truthy(v) => py_str(v),
        _ => String::new(),
    }
}

/// 官方 `_tool_call_id_index`：id → (1-based 位置, 函数名)；重复 id 取首次。
pub fn tool_call_id_index(
    tool_calls: &PyVal,
) -> std::collections::HashMap<String, (usize, Option<String>)> {
    let mut idx = std::collections::HashMap::new();
    let PyVal::List(items) = tool_calls else {
        return idx;
    };
    let mut position = 0usize;
    for tc in items {
        position += 1; // ⚠️ 官方：每个条目都推进位置（没有 id 的也算）
        let PyVal::Dict(d) = tc else {
            continue;
        };
        let Some(id) = d.get("id") else {
            continue;
        };
        if matches!(id, PyVal::None) {
            continue;
        }
        let key = py_str(id);
        if idx.contains_key(&key) {
            continue;
        }
        let name_v = match d.get("function") {
            Some(PyVal::Dict(f)) => f.get("name"),
            _ => d.get("name"),
        };
        let name = match name_v {
            None | Some(PyVal::None) => None,
            Some(v) => Some(py_str(v)),
        };
        idx.insert(key, (position, name));
    }
    idx
}

#[derive(Debug, Clone, PartialEq)]
pub struct ReorderResult {
    pub msgs: Vec<PyVal>,
    /// 被对齐过 tool/name 的消息条数（留痕用）
    pub aligned: usize,
}

/// 官方 `normalize_xtml_tool_result_messages`（无副作用：不改入参对象）。
pub fn normalize_tool_result_messages(messages: &[PyVal]) -> ReorderResult {
    let mut out: Vec<PyVal> = Vec::new();
    let mut current: std::collections::HashMap<String, (usize, Option<String>)> =
        std::collections::HashMap::new();
    let mut aligned = 0usize;
    let mut i = 0usize;
    let n = messages.len();
    while i < n {
        let m = &messages[i];
        let role = role_str(m);
        if let PyVal::Dict(d) = m
            && role == "assistant"
        {
            let tcs = d.get("tool_calls");
            current = match tcs {
                Some(v) if py_truthy(v) => tool_call_id_index(v),
                _ => std::collections::HashMap::new(),
            };
            out.push(m.clone());
            i += 1;
            continue;
        }
        if !matches!(m, PyVal::Dict(_)) || role != "tool" {
            out.push(m.clone());
            i += 1;
            continue;
        }
        let mut run: Vec<(Option<usize>, usize, PyVal, Option<String>)> = Vec::new();
        let mut unresolved = false;
        let mut off = 0usize;
        while i < n && matches!(&messages[i], PyVal::Dict(_)) && role_str(&messages[i]) == "tool" {
            let tm = &messages[i];
            let PyVal::Dict(td) = tm else {
                break;
            };
            // 官方：message.get("tool_call_id", message.get("id")) ⇒ 键存在但为 None 也算取不到
            let cid: Option<&PyVal> = if td.has("tool_call_id") {
                td.get("tool_call_id")
            } else {
                td.get("id")
            };
            let matched = match cid {
                None | Some(PyVal::None) => None,
                Some(v) => current.get(&py_str(v)).cloned(),
            };
            match matched {
                None => {
                    unresolved = true;
                    run.push((None, off, tm.clone(), None));
                }
                Some((pos, name)) => run.push((Some(pos), off, tm.clone(), name)),
            }
            off += 1;
            i += 1;
        }
        if unresolved {
            // 官方：整段匹配不全 ⇒ 原样不动
            for (_, _, msg, _) in run {
                out.push(msg);
            }
            continue;
        }
        run.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
        for (_, _, msg, name) in run {
            let Some(name) = name else {
                out.push(msg);
                continue;
            };
            let PyVal::Dict(md) = &msg else {
                out.push(msg);
                continue;
            };
            let mut d = PyDict::new();
            for (k, v) in md.iter() {
                d.set(k.clone(), v.clone());
            }
            d.set("tool", PyVal::Str(name.clone()));
            if d.has("name") {
                d.set("name", PyVal::Str(name));
            }
            out.push(PyVal::Dict(d));
            aligned += 1;
        }
    }
    ReorderResult { msgs: out, aligned }
}

// ── 正文 / 内容块 ────────────────────────────────────────────────────────

#[allow(dead_code)] // 第三刀 renderKimiNativeHistory 会用
fn has_reasoning(m: &PyDict) -> bool {
    for k in ["reasoning_content", "reasoning"] {
        if let Some(PyVal::Str(s)) = m.get(k)
            && !s.is_empty()
        {
            return true;
        }
    }
    false
}

/// 官方 `_render_content_segments`（图片我们不支持 ⇒ 退回 legacy）。
#[allow(dead_code)] // 第三刀 renderKimiNativeHistory 会用
fn content_text(m: &PyDict) -> Result<String, &'static str> {
    match m.get("content") {
        Some(PyVal::Str(s)) => Ok(s.clone()),
        None | Some(PyVal::None) => Ok(String::new()),
        Some(PyVal::List(parts)) => {
            for p in parts {
                if !matches!(p, PyVal::Dict(_)) {
                    return Err("content_part_not_dict");
                }
            }
            let all_text = parts.iter().all(|p| match p {
                PyVal::Dict(pd) => matches!(pd.get("type"), Some(PyVal::Str(t)) if t == "text"),
                _ => false,
            });
            if !has_reasoning(m) && all_text {
                // 官方：全是 text 段时**直接拼接**（允许跨段 BPE 合并），不是换行连接
                let mut s = String::new();
                for p in parts {
                    if let PyVal::Dict(pd) = p {
                        s.push_str(&py_str(pd.get("text").unwrap_or(&PyVal::None)));
                    }
                }
                return Ok(s);
            }
            let mut s = String::new();
            for p in parts {
                let PyVal::Dict(pd) = p else {
                    continue;
                };
                if let Some(PyVal::Str(t)) = pd.get("type")
                    && (t == "image" || t == "image_url")
                {
                    return Err("image_content");
                }
                let Some(PyVal::Str(txt)) = pd.get("text") else {
                    return Err("content_part_without_text");
                };
                s.push_str(txt);
            }
            Ok(s)
        }
        Some(_) => Err("content_not_text"),
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct ConvertResult {
    pub text: String,
    pub calls: Vec<crate::protocol::tags::Call>,
    /// 认出了协议块但派发不了 ⇒ **原样保留**（用户要求：不吞并）
    pub broken: bool,
}

/// 历史 assistant 正文里的协议块 → 原生调用块。
/// ⚠️ 只有**全部块都能派发**时才转换；只要有拒派/截断的块，就整段原样保留并记 broken。
pub fn convert_content_blocks(
    text: &str,
    allowed: &[String],
    specs: &crate::protocol::tags::ToolSpecs,
) -> ConvertResult {
    use crate::protocol::native::extract_native_calls;
    use crate::protocol::tags::{Diag, extract_tag_calls, strip_spans};
    let mut d = Diag::new();
    let r = extract_tag_calls(text, allowed, specs, &mut d);
    if !r.calls.is_empty() && r.blocked.is_empty() && !r.truncated {
        return ConvertResult {
            text: strip_spans(text, &r.spans),
            calls: r.calls,
            broken: false,
        };
    }
    if !r.calls.is_empty() || !r.blocked.is_empty() || r.truncated {
        return ConvertResult {
            text: text.to_owned(),
            calls: Vec::new(),
            broken: true,
        };
    }
    let nv = extract_native_calls(text, allowed, specs, &mut d);
    if !nv.calls.is_empty() && nv.blocked.is_empty() && !nv.truncated {
        return ConvertResult {
            text: strip_spans(text, &nv.spans),
            calls: nv.calls,
            broken: false,
        };
    }
    if !nv.calls.is_empty() || !nv.blocked.is_empty() || nv.truncated {
        return ConvertResult {
            text: text.to_owned(),
            calls: Vec::new(),
            broken: true,
        };
    }
    ConvertResult {
        text: text.to_owned(),
        calls: Vec::new(),
        broken: false,
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct RenderCall {
    pub name: String,
    pub args: PyVal,
}

/// 官方 tools 块。
pub fn render_tools_block(calls: &[RenderCall]) -> Result<String, XtmlArgTypeError> {
    if calls.is_empty() {
        return Ok(String::new());
    }
    let mut s = open_tag("tools", &[]);
    let mut index = 0usize;
    for c in calls {
        index += 1;
        s.push_str(&open_tag(
            "call",
            &[("tool", &c.name), ("index", &index.to_string())],
        ));
        match normalize_tool_arguments(&c.args)? {
            NormalizedArgs {
                json_block: Some(j),
                ..
            } => {
                s.push_str(&open_tag("json", &[("type", "object")]));
                s.push_str(&append_text(&j));
                s.push_str(&close_tag("json"));
            }
            NormalizedArgs { args, .. } => {
                for (k, t, txt) in args {
                    s.push_str(&open_tag("argument", &[("key", &k), ("type", &t)]));
                    s.push_str(&append_text(&txt));
                    s.push_str(&close_tag("argument"));
                }
            }
        }
        s.push_str(&close_tag("call"));
    }
    s.push_str(&close_tag("tools"));
    Ok(s)
}

pub fn structured_calls(m: &PyDict) -> Result<Vec<RenderCall>, &'static str> {
    let Some(tcs) = m.get("tool_calls") else {
        return Ok(Vec::new());
    };
    if !py_truthy(tcs) {
        return Ok(Vec::new());
    }
    let PyVal::List(items) = tcs else {
        return Err("tool_calls_not_list");
    };
    let mut out: Vec<RenderCall> = Vec::new();
    for tc in items {
        let PyVal::Dict(td) = tc else {
            return Err("tool_call_not_dict");
        };
        // 官方：tool_call.get("function", tool_call)
        let fnv: Option<&PyVal> = if td.has("function") {
            td.get("function")
        } else {
            Some(tc)
        };
        let Some(PyVal::Dict(fd)) = fnv else {
            return Err("tool_call_function_not_dict");
        };
        let Some(PyVal::Str(name)) = fd.get("name") else {
            return Err("tool_call_without_name");
        };
        if name.is_empty() {
            return Err("tool_call_without_name");
        }
        out.push(RenderCall {
            name: name.clone(),
            args: fd.get("arguments").cloned().unwrap_or(PyVal::None),
        });
    }
    Ok(out)
}
