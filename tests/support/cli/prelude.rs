//! cli 对拍装置的**共享导入 + 通用小工具**（各域模块 `use super::prelude::*;`）。

//! cli —— 对拍入口的纯函数层（TS `src/cli.ts` 的**第一刀**，2,110 行中的纯助手）。
//!
//! 已搬：`runOne` / `requestShape` / `quoteAscii` / `dumpAscii` / `deepCopy` /
//!       `pyDictToStrMap` / `readText` + `--parse` / `--batch` / `--env-facts` /
//!       `--upstream-batch` 四个子命令的驱动函数。
//! ⚠️ 其余子命令（frames/heartbeat/tokens/http/chat/stream/speed/catalog/select/runtime）
//!    尚未搬；本文件**不打勾**。

pub use std::cell::{Cell, RefCell};
pub use std::collections::{BTreeMap, BTreeSet};
pub use std::rc::Rc;

pub use indexmap::IndexMap;

pub use polymas::catalog::speed::{
    RealSpeedFs, SpeedFs, SpeedIo, SpeedRegistry, bucket_label, bucket_of, default_path, enabled,
    pick_with,
};
pub use polymas::catalog::{
    CatalogIo, CatalogPyError, TierCache as CatTierCache, build_combined_aliases,
    build_course_aliases, build_course_index, build_model_aliases, course_items, course_stable_key,
    gb_code_str, gb_table_dump, load_tiers, model_tier, new_tier_cache, pick_flagship, pick_model,
    pinyin_initial, pinyin_initials, py_is_digit, split_by_tier, split_model_code, strip_term,
    tier_file_path,
};
pub use polymas::config::Env;
pub use polymas::envelope::index::JsonDiag;
pub use polymas::envelope::index::{ParseOutcome, parse_agent_reply_safe};
pub use polymas::gateway::runtime::{
    BreakerState, ConfigLike, GatewayCfg, Tls, TlsBox, TraceIo, TraceOpts, breaker_error_msg,
    breaker_fail, breaker_ok, breaker_open, cfg_timeout_for, forward_clean_time,
    gateway_timeout_for, long_ctx, new_breaker, new_tls_box, note_stream_event,
    reset_stream_events, set_clean_time, take_clean_time, take_stream_events, trace_max_bytes,
    trace_write,
};
pub use polymas::gateway::select::{
    SelectIo, alias_table, build_static_aliases, catalog_assemble, kg_assistant_models,
    match_model_code, resolve_target, split_model, upstream_model_codes, upstream_models,
};
pub use polymas::gateway::upstreamclient::UpstreamError;
pub use polymas::log::cap::{
    reasoning_cap, reset_reasoning_cap_provider, set_reasoning_cap_provider,
};
pub use polymas::log::format::{PyError, py_scale, py_strftime_hms};
pub use polymas::log::human::human;
pub use polymas::log::paths::{
    Env as LogEnv, content_enabled, default_path as log_default_path, full_enabled, incoming_path,
};
pub use polymas::log::rotate::rotate;
pub use polymas::log::summarize::{shape, summarize_body};
pub use polymas::log::write::{LogCtx, event, incoming, request};
pub use polymas::openai::frames::{
    STREAM_CHUNK_CHARS, chunk_by_code_points, openai_chunk, openai_done, openai_finish,
    openai_tool_call_chunk, openai_usage_chunk, to_openai_stream,
};
pub use polymas::openai::heartbeat::{HbErr, HbEvent, HbParts, Heartbeat};
pub use polymas::openai::pydump::encode_utf8_strict;
pub use polymas::openai::tokens::{estimate_tokens, estimate_tokens_of, usage_for};
pub use polymas::prompt::build::{AgentBuildOpts, build_agent_question, build_plain_question};
pub use polymas::prompt::family::ProtoFamily;
pub use polymas::prompt::history::format_env_facts;
pub use polymas::prompt::history::pick_quest;
pub use polymas::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_len, py_loads, py_num_repr, py_truthy,
};
pub use polymas::protocol::pystr::py_str;
pub use polymas::reasoning::gate::{
    ReasoningGate, sanitize_reasoning, strip_reasoning_drafts, tool_calls_of,
};
pub use polymas::server::chat::{ChatDeps, handle_chat_non_stream, stamp_with_offset};
pub use polymas::server::handler::{
    Deps, Freshness, HandlerGateway, Request, handle_get, handle_post_early,
};
pub use polymas::server::idle::IdleStore;
pub use polymas::server::stream::{StreamDeps, StreamSink, handle_chat_stream};
pub use polymas::server::{ChatGateway, StreamEvent, StreamGateway};
pub use std::collections::HashMap;

pub use polymas::upstream::body::{ChatBodyInput, build_chat_body};
pub use polymas::upstream::config::UpstreamConfig;
pub use polymas::upstream::consts::{CHAT_PATH, CLOUD_API, DEFAULT_MODEL};
pub use polymas::upstream::creds::{
    CredsError, LoadOptions, cookie_value, jwt_field, load_cookie_file, load_credentials,
    uinfo_field, write_cookie_file,
};
pub use polymas::upstream::headers::{HeaderList, build_headers};
pub use polymas::upstream::http::{
    HttpResponse, PostRequest, Transport, is_auth_expired, json_or_sse, post_json,
};
pub use polymas::upstream::http::{build_post_request, build_stream_request};
pub use polymas::upstream::pytext::{py_decode_utf8_replace, py_splitlines, py_unquote};
pub use polymas::upstream::sse::{chat_once, parse_sse_chunks};

pub const CLI_DEFAULT_ALLOWED: &[&str] = &[
    "edit",
    "glob",
    "grep",
    "question",
    "read",
    "shell",
    "skill",
    "subagent",
    "todowrite",
    "webfetch",
    "websearch",
    "write",
    "execute",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CliError {
    Config(String),
    Build(String),
    Io(String),
}

impl std::fmt::Display for CliError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Config(m) | Self::Build(m) | Self::Io(m) => write!(f, "{m}"),
        }
    }
}

/// Python `dict[str, str]` ⇒ 保序 Map（非字符串值按 `str()` 落成字符串）。
pub fn py_dict_to_str_map(d: &PyDict) -> IndexMap<String, String> {
    let mut m = IndexMap::new();
    for (k, v) in d.iter() {
        m.insert(k.clone(), py_str(v));
    }
    m
}

/// Python `open(..., encoding="utf-8")` 默认 universal newlines（CRLF/CR → LF）。
pub fn read_text(raw: &str) -> String {
    if !raw.contains('\r') {
        return raw.to_owned();
    }
    raw.replace("\r\n", "\n").replace('\r', "\n")
}

/// `--batch` / `--parse` 的单条结果。
pub fn run_one(text: &str, allowed: &[String]) -> PyDict {
    let mut diag = JsonDiag::new();
    let val = match parse_agent_reply_safe(text, allowed, &mut diag, None, false) {
        ParseOutcome::Calls(calls) => {
            let mut rec = PyDict::new();
            rec.set("kind", PyVal::Str("calls".to_owned()));
            rec.set("diag", PyVal::Dict(diag_to_dict(&diag)));
            rec.set(
                "calls",
                PyVal::List(
                    calls
                        .into_iter()
                        .map(|c| PyVal::List(vec![PyVal::Str(c.name), PyVal::Str(c.args)]))
                        .collect(),
                ),
            );
            return rec;
        }
        ParseOutcome::Text(t) => t,
    };
    let mut rec = PyDict::new();
    rec.set("kind", PyVal::Str("text".to_owned()));
    rec.set("diag", PyVal::Dict(diag_to_dict(&diag)));
    rec.set("text", PyVal::Str(val));
    rec
}

pub fn diag_to_dict(d: &JsonDiag) -> PyDict {
    let mut out = PyDict::new();
    for (k, v) in d.0.iter() {
        out.set(k.clone(), v.clone());
    }
    out
}

/// Python `json.dumps(s, ensure_ascii=True)` 的字符串转义
/// （0x20..0x7e 原样、其余 \uXXXX 小写；孤立代理项逐个转义）。
pub fn quote_ascii(s: &str) -> String {
    let mut out = String::from("\"");
    for u in s.encode_utf16() {
        match u {
            0x22 => out.push_str("\\\""),
            0x5c => out.push_str("\\\\"),
            0x08 => out.push_str("\\b"),
            0x0c => out.push_str("\\f"),
            0x0a => out.push_str("\\n"),
            0x0d => out.push_str("\\r"),
            0x09 => out.push_str("\\t"),
            0x20..=0x7e => out.push(char::from_u32(u as u32).unwrap()),
            _ => out.push_str(&format!("\\u{u:04x}")),
        }
    }
    out.push('"');
    out
}

/// Python `json.dumps(v, ensure_ascii=True)`（数字复用 `pyDump`）。
pub fn dump_ascii(v: &PyVal) -> String {
    match v {
        PyVal::None => "null".to_owned(),
        PyVal::Bool(b) => b.to_string(),
        PyVal::Str(s) => quote_ascii(s),
        PyVal::Num(n) => py_num_repr(n).unwrap_or_else(|_| n.raw.clone()),
        PyVal::Dict(d) => {
            let parts: Vec<String> = d
                .iter()
                .map(|(k, v)| format!("{}: {}", quote_ascii(k), dump_ascii(v)))
                .collect();
            format!("{{{}}}", parts.join(", "))
        }
        PyVal::List(items) => {
            let parts: Vec<String> = items.iter().map(dump_ascii).collect();
            format!("[{}]", parts.join(", "))
        }
    }
}

/// Python `copy.deepcopy`（PyVal 层面）。
pub fn deep_copy(v: &PyVal) -> PyVal {
    match v {
        PyVal::Dict(d) => {
            let mut out = PyDict::new();
            for (k, v) in d.iter() {
                out.set(k.clone(), deep_copy(v));
            }
            PyVal::Dict(out)
        }
        PyVal::List(items) => PyVal::List(items.iter().map(deep_copy).collect()),
        PyVal::Num(n) => PyVal::Num(PyNum::new(n.raw.clone())),
        other => other.clone(),
    }
}

/// Python `str(uuid.uuid4().int)[:10]`：BigInt 十进制后取前 10 位（去前导零）。
pub fn rand_from_full(rand_full: &str) -> String {
    let digits: String = rand_full.chars().filter(|c| c.is_ascii_digit()).collect();
    let trimmed = digits.trim_start_matches('0');
    let s = if trimmed.is_empty() { "0" } else { trimmed };
    s.chars().take(10).collect()
}

/// 与 Python `capture_chat_request()` 逐字段对齐的请求形态。
#[allow(clippy::too_many_arguments)]
pub fn request_shape(
    env: &dyn Env,
    app_code: &str,
    question: &str,
    model: &str,
    clean_time: &str,
    now: i64,
    rand_full: &str,
    timeout: Option<i64>,
    path: &str,
) -> Result<PyDict, CliError> {
    let cfg = UpstreamConfig::from_env(env).map_err(|e| CliError::Config(format!("{e:?}")))?;
    let rand = rand_from_full(rand_full);
    let built = build_chat_body(
        &ChatBodyInput {
            app_code: app_code.to_owned(),
            question: question.to_owned(),
            model: model.to_owned(),
            user_nid: cfg.user_nid.clone(),
            clean_time: Some(clean_time.to_owned()),
            now,
            rand,
            file_ids: Vec::new(),
        },
        env,
    );
    let sse_headers = build_headers(&cfg, true);
    let stream_req = build_stream_request(
        &format!("{CLOUD_API}{CHAT_PATH}"),
        &built.body,
        &sse_headers,
        timeout.filter(|t| *t != 0).unwrap_or(cfg.timeout),
    );
    let post_req = build_post_request(
        &format!("{CLOUD_API}{path}"),
        Some(&built.body),
        &build_headers(&cfg, false),
        cfg.timeout,
    );
    let stream_timeout = stream_req.timeout;
    let stream_url = stream_req.url.clone();
    let mut d = PyDict::new();
    d.set("body", PyVal::Str(built.json));
    d.set("stream_url", PyVal::Str(stream_url));
    d.set("stream_headers", headers_to_py(&sse_headers));
    d.set(
        "stream_timeout",
        PyVal::Num(PyNum::new(stream_timeout.to_string())),
    );
    d.set("post_url", PyVal::Str(post_req.url));
    d.set("post_method", PyVal::Str("POST".to_owned()));
    d.set(
        "post_data",
        match &post_req.body {
            Some(b) => PyVal::Str(String::from_utf8_lossy(b).into_owned()),
            None => PyVal::None,
        },
    );
    d.set("post_headers", headers_to_py(&post_req.headers));
    d.set(
        "post_timeout",
        PyVal::Num(PyNum::new(post_req.timeout.to_string())),
    );
    Ok(d)
}

pub fn headers_to_py(h: &HeaderList) -> PyVal {
    PyVal::List(
        h.iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(v.clone())]))
            .collect(),
    )
}

// ── --frames-cases ────────────────────────────────────────────────────

/// 用例级错误：名字 + 文案（对应 TS 的 `PyError` / `Error` 与 `fmtErr`）。
#[derive(Debug)]
pub struct CaseError {
    name: String,
    msg: String,
}

impl CaseError {
    pub fn new(name: &str, msg: &str) -> Self {
        Self {
            name: name.to_owned(),
            msg: msg.to_owned(),
        }
    }
}

impl std::fmt::Display for CaseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.name, self.msg)
    }
}

impl std::error::Error for CaseError {}

/// 用例错误 → (pyName, message)
pub type CaseFail = (String, String);

pub fn fail(name: &str, msg: impl Into<String>) -> CaseFail {
    (name.to_owned(), msg.into())
}

pub fn fail_str(e: CaseFail) -> String {
    format!("{}: {}", e.0, e.1)
}

pub fn num_f64(v: &PyVal) -> Option<f64> {
    match v {
        PyVal::Num(n) => n.raw.parse::<f64>().ok(),
        _ => None,
    }
}

pub fn get_str(d: &PyDict, k: &str) -> Option<String> {
    match d.get(k) {
        Some(PyVal::Str(s)) => Some(s.clone()),
        _ => None,
    }
}

pub fn hex_of(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
}

pub fn str_list(items: Vec<String>) -> PyVal {
    PyVal::List(items.into_iter().map(PyVal::Str).collect())
}

pub fn must_load(v: Option<&PyVal>) -> Result<PyVal, CaseFail> {
    let Some(PyVal::Str(raw)) = v else {
        return Err(fail("ValueError", "bad_json"));
    };
    py_loads(raw).map_err(|_| fail("ValueError", "bad_json"))
}

pub fn gen_text(g: &PyVal) -> Result<String, CaseFail> {
    let PyVal::Dict(gd) = g else {
        return Err(fail("Error", "未知 gen: undefined"));
    };
    let kind = get_str(gd, "kind").unwrap_or_default();
    let count = gd.get("count").and_then(num_f64).unwrap_or(0.0) as usize;
    match kind.as_str() {
        "repeat" => {
            let unit = get_str(gd, "unit").unwrap_or_default();
            Ok(unit.repeat(count))
        }
        "lines" => {
            let line = get_str(gd, "line").unwrap_or_default();
            let nl = get_str(gd, "newline").unwrap_or_default();
            Ok(format!("{line}{nl}").repeat(count))
        }
        _ => Err(fail("Error", format!("未知 gen: {kind}"))),
    }
}

/// TS `resolveText`：`answer` 是字符串就优先；否则 `gen`；再否则空串。
pub fn resolve_text(d: &PyDict) -> Result<String, CaseFail> {
    if let Some(PyVal::Str(s)) = d.get("answer") {
        return Ok(s.clone());
    }
    match d.get("gen") {
        Some(g) => gen_text(g),
        None => Ok(String::new()),
    }
}
