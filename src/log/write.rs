//! Python `_append()` / `event()` / `request()` / `incoming()`
//! （`polymas_log.py` 第 147~314 行 / TS `src/log/write.ts`）—— Rust 版。
//!
//! ⚠️ 四条照搬的语义：
//!   ① 写文件一律 `py_dumps(rec) + "\n"`；Python 侧「编码失败（孤立代理对）⇒ 静默不写」
//!      在 Rust 的 `String` 上不可能发生（装不下孤立代理），已在 `pydump` 文档记为已知差异
//!   ② `event()` 里 `human(rec)` 在 try **之外** ⇒ 它失败就失败（所以本函数返回 `Result`）
//!   ③ `incoming()` 整体容错 ⇒ 留痕失败绝不能影响正常服务（返回 `()`，内部吞掉）
//!   ④ **时间由调用方给**（`now` + `hms`）：本层不读时钟、不碰时区，判据才能逐字节对拍

use crate::log::cap::reasoning_cap;
use crate::log::format::{PyError, py_float_num, py_round_to};
use crate::log::human::human;
use crate::log::paths::{Env, default_path, expanduser, full_enabled, incoming_path};
use crate::log::rotate::{archive_if_old_now, rotate_default};
use crate::log::summarize::summarize_body;
use crate::openai::pydump::py_dumps;
use crate::protocol::pyjson::{PyDict, PyVal};

/// 一次调用需要的「环境 + 时间」。`hms` 是给人看的时间戳（由调用方按时区算好）。
pub struct LogCtx<'a> {
    pub env: &'a Env,
    pub now: f64,
    pub hms: &'a str,
}

/// Python `_append(path, rec)` —— 失败静默（`except Exception: pass`）
pub fn append(path: &str, rec: &PyDict) {
    let Ok(mut text) = py_dumps(&PyVal::Dict(rec.clone())) else {
        return; // dumps 失败 ⇒ 不写（Python 是 encode 失败 ⇒ 不写）
    };

    text.push('\n');

    if let Some(parent) = std::path::Path::new(path).parent()
        && !parent.as_os_str().is_empty()
    {
        let _ = std::fs::create_dir_all(parent);
    }
    // ⭐ 2026-12-18：按天归档（不是今天的文件 ⇒ 改名 + 后台 gzip），再按大小轮转。
    archive_if_old_now(path);
    rotate_default(path);

    use std::io::Write;
    if let Ok(mut f) = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
    {
        let _ = f.write_all(text.as_bytes());
    }
}

/// Python `event(name, **fields)`
///
/// ⚠️ `human()` 的失败**不被吞**（Python 里它在 try 之外）⇒ 这里原样上抛。
pub fn event(
    ctx: &LogCtx<'_>,
    name: &str,
    fields: Option<&PyDict>,
    sink: Option<&mut dyn FnMut(&str)>,
) -> Result<(), PyError> {
    let mut rec = PyDict::new();
    rec.set("ts", PyVal::Num(py_float_num(py_round_to(ctx.now, 3))));
    rec.set("event", PyVal::Str(name.to_owned()));
    if let Some(f) = fields {
        for (k, v) in f.iter() {
            // ⚠️ Python: if v is not None（值为 None 的键**整条不写**，不是写 null）
            if matches!(v, PyVal::None) {
                continue;
            }
            rec.set(k.clone(), v.clone()); // 已存在的键保持原位置（dict.update 语义）
        }
    }

    let mut cap = || reasoning_cap();
    let line = human(&rec, ctx.hms, &mut cap)?;
    if let Some(sink) = sink {
        sink(&line);
    }

    let path = default_path(ctx.env);
    if path.is_empty() {
        return Ok(());
    }
    append(&path, &rec);
    Ok(())
}

/// Python `request(**fields)`
pub fn request(
    ctx: &LogCtx<'_>,
    fields: Option<&PyDict>,
    sink: Option<&mut dyn FnMut(&str)>,
) -> Result<(), PyError> {
    event(ctx, "request", fields, sink)
}

/// Python `incoming(body, **extra)` —— 留痕失败绝不能影响正常服务
pub fn incoming(ctx: &LogCtx<'_>, body: Option<&PyVal>, extra: Option<&PyDict>) {
    let mut rec = PyDict::new();
    rec.set("ts", PyVal::Num(py_float_num(py_round_to(ctx.now, 3))));
    rec.set("event", PyVal::Str("incoming".to_owned()));

    static NONE: PyVal = PyVal::None;
    let summary = summarize_body(body.unwrap_or(&NONE), ctx.env);
    for (k, v) in summary.iter() {
        rec.set(k.clone(), v.clone());
    }
    if let Some(ex) = extra {
        for (k, v) in ex.iter() {
            if matches!(v, PyVal::None) {
                continue;
            }
            rec.set(k.clone(), v.clone());
        }
    }

    let path = incoming_path(ctx.env);
    if !path.is_empty() {
        append(&path, &rec);
    }

    if full_enabled(ctx.env) {
        let base = if path.is_empty() {
            expanduser("~/.local/share/polymas-openai", ctx.env)
        } else {
            match std::path::Path::new(&path).parent() {
                Some(p) if !p.as_os_str().is_empty() => p.to_string_lossy().into_owned(),
                _ => ".".to_owned(),
            }
        };

        let mut full = PyDict::new();
        full.set("ts", rec.get("ts").cloned().unwrap_or(PyVal::None));
        full.set("event", PyVal::Str("incoming_full".to_owned()));
        full.set("body", body.cloned().unwrap_or(PyVal::None));

        let target = std::path::Path::new(&base).join("requests_full.jsonl");
        append(&target.to_string_lossy(), &full);
    }
}
