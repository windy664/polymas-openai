//! 出站响应体按需转储（TS `src/log/dump.ts`，2026-12-07 补观测盲区）—— Rust 版。
//!
//! ⚠️ 三条纪律：
//!   ① **缺省关**：`POLYMAS_DUMP_RESPONSE` 未设 ⇒ 一行都不写，生产行为逐字不变
//!   ② **静默失败不许静默**：转储失败必须喊到 sink / stderr（这里喊 `[polymas] …`；
//!      TS 喊 `[polymas-ts] …` —— 品牌前缀不同是**有意**的，判据不钉这行文案）
//!   ③ **期望值不共表**：判据自己硬编码，不引用本文件的常量

use crate::log::format::{py_float_num, py_round_to};
use crate::log::paths::{Env, expanduser};
use crate::log::rotate::rotate;
use crate::log::sha256::sha256_hex16;
use crate::openai::pydump::py_dumps;
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_lower, py_strip};

pub const DUMP_ENV: &str = "POLYMAS_DUMP_RESPONSE";
pub const DUMP_PATH_ENV: &str = "POLYMAS_DUMP_FILE";
pub const DUMP_MAX_ENV: &str = "POLYMAS_DUMP_MAX_BYTES";
/// 单条正文默认最多存多少**字节**
pub const DEFAULT_MAX_BYTES: i64 = 65536;
pub const DUMP_FILE_MAX: u64 = 8 * 1024 * 1024;
pub const DUMP_KEEP: u32 = 3;

const DEFAULT_DUMP: &str = "~/.local/share/polymas-openai/responses.jsonl";

/// Python: `(os.environ.get(X) or "").strip().lower() in ("1","on","true","yes")`
pub fn dump_enabled(env: &Env) -> bool {
    let v = py_lower(py_strip(
        env.get(DUMP_ENV).map(String::as_str).unwrap_or(""),
    ));
    matches!(v.as_str(), "1" | "on" | "true" | "yes")
}

/// 空 / off / none / - ⇒ 不写；否则用给定路径；缺省走 responses.jsonl
pub fn dump_path(env: &Env) -> String {
    let raw = py_strip(env.get(DUMP_PATH_ENV).map(String::as_str).unwrap_or(""));
    if matches!(raw, "off" | "none" | "-") {
        return String::new();
    }
    if !raw.is_empty() {
        return raw.to_owned();
    }
    expanduser(DEFAULT_DUMP, env)
}

/// 单条正文上限（字节）；非法值退回缺省
pub fn dump_max_bytes(env: &Env) -> i64 {
    let raw = py_strip(env.get(DUMP_MAX_ENV).map(String::as_str).unwrap_or(""));
    if raw.is_empty() {
        return DEFAULT_MAX_BYTES;
    }
    let body = raw.strip_prefix(['+', '-']).unwrap_or(raw);
    if body.is_empty() || !body.bytes().all(|b| b.is_ascii_digit()) {
        return DEFAULT_MAX_BYTES;
    }
    match raw.parse::<i64>() {
        Ok(n) if n >= 0 => n,
        _ => DEFAULT_MAX_BYTES,
    }
}

/// 严格解码：`valid == false` 表示这段字节不是合法 UTF-8（乱码的硬信号）。
///
/// ⚠️ 非法序列按 `from_utf8_lossy` 替换成 U+FFFD。与 WHATWG 的「最大子部分」规则在
/// **极端连续坏字节**上可能有差异；判据用的是生产里真实出现过的那个形状（`41 ff 42`）。
pub fn decode_strict(body: &[u8]) -> (String, bool) {
    match std::str::from_utf8(body) {
        Ok(s) => (s.to_owned(), true),
        Err(_) => (String::from_utf8_lossy(body).into_owned(), false),
    }
}

fn count_fffd(s: &str) -> usize {
    s.chars().filter(|c| *c == '\u{fffd}').count()
}

pub struct DumpFields {
    pub model: Option<String>,
    pub course: Option<String>,
    pub stream: u8,
    pub status: i64,
    pub content_type: Option<String>,
}

pub struct DumpOpts<'a> {
    pub env: &'a Env,
    pub now: f64,
}

/// 写一条转储记录。`true` = 写了；`false` = 没开 / 没路径 / 写失败（后者已喊话）
pub fn dump_response(
    fields: &DumpFields,
    body: &[u8],
    opts: &DumpOpts<'_>,
    sink: Option<&mut dyn FnMut(&str)>,
) -> bool {
    if !dump_enabled(opts.env) {
        return false;
    }
    let path = dump_path(opts.env);
    if path.is_empty() {
        return false;
    }

    let max = dump_max_bytes(opts.env);
    let over = max > 0 && (body.len() as i64) > max;
    let (whole, valid) = decode_strict(body);
    let kept = if over {
        decode_strict(&body[..max as usize]).0
    } else {
        whole.clone()
    };

    let mut rec = PyDict::new();
    rec.set("ts", PyVal::Num(py_float_num(py_round_to(opts.now, 3))));
    rec.set("kind", PyVal::Str("response_dump".to_owned()));
    rec.set(
        "stream",
        PyVal::Num(PyNum::new(if fields.stream == 1 { "1" } else { "0" })),
    );
    rec.set("status", PyVal::Num(PyNum::new(fields.status.to_string())));
    if let Some(m) = &fields.model {
        rec.set("model", PyVal::Str(m.clone()));
    }
    if let Some(c) = &fields.course {
        rec.set("course", PyVal::Str(c.clone()));
    }
    if let Some(ct) = &fields.content_type {
        rec.set("content_type", PyVal::Str(ct.clone()));
    }
    rec.set("bytes", PyVal::Num(PyNum::new(body.len().to_string())));
    rec.set(
        "stored_chars",
        PyVal::Num(PyNum::new(kept.chars().count().to_string())),
    );
    rec.set(
        "truncated",
        PyVal::Num(PyNum::new(if over { "1" } else { "0" })),
    );
    rec.set(
        "utf8_valid",
        PyVal::Num(PyNum::new(if valid { "1" } else { "0" })),
    );
    rec.set(
        "fffd",
        PyVal::Num(PyNum::new(count_fffd(&kept).to_string())),
    );
    rec.set("sha256_16", PyVal::Str(sha256_hex16(body)));
    rec.set("body", PyVal::Str(kept));

    let written = (|| -> std::io::Result<()> {
        if let Some(parent) = std::path::Path::new(&path).parent()
            && !parent.as_os_str().is_empty()
        {
            std::fs::create_dir_all(parent)?;
        }
        rotate(&path, DUMP_FILE_MAX, DUMP_KEEP);
        let mut text = py_dumps(&PyVal::Dict(rec.clone()))
            .map_err(|e| std::io::Error::other(format!("dumps 失败：{e}")))?;
        text.push('\n');
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&path)?;
        f.write_all(text.as_bytes())
    })();

    match written {
        Ok(()) => true,
        Err(e) => {
            let line = format!("[polymas] 响应体转储失败：{e}");
            match sink {
                Some(s) => s(&line),
                None => eprintln!("{line}"),
            }
            false
        }
    }
}
