//! badanswer —— Python `is_bad_answer` 家族（TS `src/gateway/badanswer.ts`，92 行）。
//!
//! ⚠️ 逐字照搬 `strip_html` / `is_empty_answer` / `is_error_object` / `is_refusal` /
//!    `is_echo` / `is_degenerate` / `is_persona_takeover` / `is_bad_answer`。
//!    「坏答复 ⇒ 重试」是 ask / ask_stream 的核心控制流，改错会静默吞掉好答案或死循环重试。
//!
//! ⭐ 三处 Python 语义必须记住：
//! ① `len(t)` 是**码点**数 ⇒ 用 `py_len`
//! ② `json.loads` 用 `py_loads`（Python 语义：认 NaN/Infinity；失败即 False）
//! ③ `re.fullmatch(r"[\s\W_]*", t)` 是 **Unicode** 语义（`\w` 含中文）
//!    ⇒ 用「非 `\w`」= `[^\p{L}\p{N}_]`。

use std::sync::OnceLock;

use regex::Regex;

use crate::config::js_trim;
use crate::protocol::pyjson::{PyVal, py_len, py_loads, py_strip};

fn br_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("<br\\s*/?>").expect("内置正则"))
}

fn close_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("</(p|div|li|tr)>").expect("内置正则"))
}

fn tag_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("<[^>]+>").expect("内置正则"))
}

/// Python `strip_html`：四个 `re.sub`（都是**全局**）按原顺序，再 `strip()`。
pub fn strip_html(s: &str) -> String {
    let t = br_re().replace_all(s, "\n");
    let t = close_re().replace_all(&t, "\n");
    let t = tag_re().replace_all(&t, "");
    let mut out = t
        .replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">");
    out = py_strip(&out).to_owned();
    out
}

pub fn is_empty_answer(a: &str) -> bool {
    // ⚠️ 这里是 **ECMAScript** `.trim()`（不是 Python strip）
    js_trim(&strip_html(a)).is_empty()
}

pub fn is_error_object(a: &str) -> bool {
    match py_loads(a) {
        Ok(PyVal::Dict(d)) => d.has("error"),
        _ => false,
    }
}

pub static REFUSAL_KEYS: &[&str] = &[
    "我无法回答",
    "无法提供",
    "抱歉，我不能",
    "超出我的能力范围",
    "课程范围外",
    "我不太确定这个问题",
];

pub fn is_refusal(a: &str) -> bool {
    let t = strip_html(a);
    REFUSAL_KEYS.iter().any(|k| t.contains(k))
}

pub fn is_echo(a: &str, prompt: &str) -> bool {
    let t = strip_html(a);
    let p = strip_html(prompt);
    py_len(&t) > 6 && py_len(&p) > 6 && t == p
}

/// Python: `re.fullmatch(r"[\s\W_]*", t)` —— Unicode 语义。
fn non_word_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("^(?:[^\\p{L}\\p{N}_])*$").expect("内置正则"))
}

/// Python: `re.search(r"[一-鿿A-Za-z0-9]", t)`。
fn meaning_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new("[\\u{4e00}-\\u{9fff}A-Za-z0-9]").expect("内置正则"))
}

pub fn is_degenerate(a: &str) -> bool {
    let t = strip_html(a);
    if t.is_empty() {
        return true;
    }
    non_word_re().is_match(&t) && !meaning_re().is_match(&t)
}

pub static PERSONA: &[&str] = &["我是你的", "作为你的", "作为一位", "我是您的", "作为您的"];

pub fn is_persona_takeover(a: &str) -> bool {
    let t = strip_html(a);
    if t.is_empty() {
        return false;
    }
    let hit = PERSONA.iter().any(|p| t.contains(p));
    // 有产出（正文够长）就不算接管
    hit && py_len(&t) < 120 && !t.contains('？') && !t.contains('?')
}

/// Python `is_bad_answer`：六个判据**或**起来（顺序照搬）。
pub fn is_bad_answer(answer: &str, prompt: &str) -> bool {
    is_empty_answer(answer)
        || is_error_object(answer)
        || is_refusal(answer)
        || is_echo(answer, prompt)
        || is_degenerate(answer)
        || is_persona_takeover(answer)
}
