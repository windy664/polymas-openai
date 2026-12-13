//! gate —— 思考链闸门（流式）+ 草稿剥离 + 一次性清洗 + tool_calls 构造
//! （TS `src/reasoning/gate.ts`，186 行）。
//!
//! ⭐⭐ 索引语义：结构定位按**字节**、长度/截断按**码点**（`py_len` / `py_slice`）。
//!    标签扫描只认 ASCII 的 `<>/` ⇒ 与 TS 的 UTF-16 / Python 的码点定位等价。

use std::sync::OnceLock;

use regex::Regex;

use crate::config::js_trim;
use crate::protocol::pyjson::py_slice;
use crate::protocol::pyjson::{PyDict, PyVal, py_rstrip};
use crate::protocol::pystr::{py_int_strict, py_len};

pub const REASONING_DRAFT_MARKER: &str = "\n…（此处是上游的 JSON 草稿，已隐藏）\n";
/// ⭐ 2026-12-07 用户要求：缺省**不再截断**上游思考（0 = 不封顶）。
pub const DEFAULT_MAX_REASONING_CHARS: i64 = 0;

fn open_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("(?i)<tool\\b[^>]*>").expect("内置正则"))
}

fn close_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("(?i)</tool\\s*>").expect("内置正则"))
}

/// 思考封顶字数（码点）；0 = 不截断（缺省）。
pub fn max_reasoning_chars_from(raw: Option<&str>) -> i64 {
    let s = js_trim(raw.unwrap_or(""));
    if s.is_empty() {
        return DEFAULT_MAX_REASONING_CHARS;
    }
    match py_int_strict(s) {
        Ok(v) => v as i64,
        Err(_) => DEFAULT_MAX_REASONING_CHARS,
    }
}

/// 读进程环境（与 TS 每次调用读 env 同一条纪律）。
pub fn max_reasoning_chars() -> i64 {
    max_reasoning_chars_from(std::env::var("POLYMAS_MAX_REASONING_CHARS").ok().as_deref())
}

/// 跨块余量：最短匹配是 16 字节 ⇒ 取 32。
pub const GATE_HOLD: i64 = 32;

/// Python `strip_reasoning_drafts(text)` ⇒ `(out, n)`。
pub fn strip_reasoning_drafts(text: &str) -> (String, usize) {
    if text.is_empty() {
        return (String::new(), 0);
    }
    let mut parts: Vec<String> = Vec::new();
    let mut rest = text.to_owned();
    let mut n = 0usize;
    while let Some(m) = open_re().find(&rest) {
        let after = &rest[m.end()..];
        let Some(cm) = close_re().find(after) else {
            // ⚠️ 标签没闭合/被截断 ⇒ 保守：从起点切到文末
            parts.push(rest[..m.start()].to_owned());
            parts.push(REASONING_DRAFT_MARKER.to_owned());
            rest = String::new();
            n += 1;
            break;
        };
        parts.push(rest[..m.start()].to_owned());
        parts.push(REASONING_DRAFT_MARKER.to_owned());
        rest = after[cm.end()..].to_owned();
        n += 1;
    }
    parts.push(rest);
    (parts.join(""), n)
}

/// Python `sanitize_reasoning(text, cap=None, info=None)`（非流式路径）。
pub fn sanitize_reasoning(text: &str, cap: Option<i64>, info: Option<&mut PyDict>) -> String {
    if text.is_empty() {
        return String::new();
    }
    let limit = cap.unwrap_or_else(max_reasoning_chars);
    let (stripped, _) = strip_reasoning_drafts(text);
    let mut s = stripped;
    let cut_at_cap = limit > 0 && py_len(&s) as i64 > limit;
    if cut_at_cap {
        s = py_slice(&s, 0, Some(limit));
    }
    s = py_rstrip(&s).to_owned();
    if let Some(info) = info {
        info.set("cut", PyVal::Bool(cut_at_cap));
        info.set(
            "shown",
            PyVal::Num(crate::protocol::pyjson::PyNum::new(py_len(&s).to_string())),
        );
        info.set(
            "total",
            PyVal::Num(crate::protocol::pyjson::PyNum::new(
                py_len(text).to_string(),
            )),
        );
        info.set(
            "cap",
            PyVal::Num(crate::protocol::pyjson::PyNum::new(limit.to_string())),
        );
    }
    s
}

/// Python `ReasoningGate`（流式：边收边放行，只挖掉草稿块）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReasoningGate {
    pub cap: i64,
    pub hold: i64,
    pub buf: String,
    pub sent: i64,
    pub cut: bool,
    pub drafts: usize,
    pub pending: bool,
}

impl ReasoningGate {
    pub fn new(cap: Option<i64>) -> Self {
        Self {
            cap: cap.unwrap_or_else(max_reasoning_chars),
            hold: GATE_HOLD,
            buf: String::new(),
            sent: 0,
            cut: false,
            drafts: 0,
            pending: false,
        }
    }

    /// ⇒ 该转发出去的部分（空串 = 不转发）。
    pub fn feed(&mut self, text: &str) -> String {
        if self.cut || text.is_empty() {
            return String::new();
        }
        self.buf.push_str(text);
        let mut out: Vec<String> = Vec::new();
        while let Some(m) = open_re().find(&self.buf) {
            let after = &self.buf[m.end()..];
            let Some(cm) = close_re().find(after) else {
                // ⚠️ 标签块还没收齐（跨块）⇒ 先按住，等下一块
                if m.start() > 0 {
                    let head = self.buf[..m.start()].to_owned();
                    self.sent += py_len(&head) as i64;
                    out.push(head);
                    self.buf = self.buf[m.start()..].to_owned();
                }
                self.pending = true;
                return out.join("");
            };
            out.push(self.buf[..m.start()].to_owned());
            out.push(REASONING_DRAFT_MARKER.to_owned());
            self.drafts += 1;
            let cut_at = m.end() + cm.end();
            self.buf = self.buf[cut_at..].to_owned();
            self.pending = false;
        }
        if self.cap > 0 && self.sent + py_len(&self.buf) as i64 > self.cap {
            self.cut = true;
            let keep = (self.cap - self.sent).max(0);
            out.push(py_slice(&self.buf, 0, Some(keep)));
            self.sent += keep;
            self.buf = String::new();
            return out.join("");
        }
        let n = py_len(&self.buf) as i64;
        if n > self.hold {
            out.push(py_slice(&self.buf, 0, Some(n - self.hold)));
            self.sent += n - self.hold;
            self.buf = py_slice(&self.buf, n - self.hold, None);
        }
        out.join("")
    }

    /// ⇒ 被**长度封顶**切断时的事实（只给日志，**不给客户端**）。
    pub fn cut_info(&self, total: Option<i64>) -> (bool, i64, i64) {
        (self.cut, self.sent, total.unwrap_or(self.sent))
    }

    /// 上游结束 ⇒ 把还按着的尾巴放出来（已切断 / 草稿没收齐 ⇒ 不放）。
    pub fn flush(&mut self) -> String {
        if self.cut {
            self.buf = String::new();
            return String::new();
        }
        if self.pending {
            self.buf = String::new();
            self.pending = false;
            self.drafts += 1;
            return REASONING_DRAFT_MARKER.to_owned();
        }
        let out = std::mem::take(&mut self.buf);
        self.sent += py_len(&out) as i64;
        out
    }
}

/// Python `tool_calls_of(calls, stamp)`。
pub fn tool_calls_of(calls: &[(String, String)], stamp: &str) -> Vec<PyDict> {
    let mut out: Vec<PyDict> = Vec::new();
    for (i, (name, args)) in calls.iter().enumerate() {
        let mut f = PyDict::new();
        f.set("name", PyVal::Str(name.clone()));
        f.set("arguments", PyVal::Str(args.clone()));
        let mut d = PyDict::new();
        d.set(
            "id",
            PyVal::Str(if stamp.is_empty() {
                format!("call_{i}")
            } else {
                format!("call_{i}_{stamp}")
            }),
        );
        d.set("type", PyVal::Str("function".to_owned()));
        d.set("function", PyVal::Dict(f));
        out.push(d);
    }
    out
}
