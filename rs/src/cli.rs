//! cli —— 对拍入口的纯函数层（TS `src/cli.ts` 的**第一刀**，2,110 行中的纯助手）。
//!
//! 已搬：`runOne` / `requestShape` / `quoteAscii` / `dumpAscii` / `deepCopy` /
//!       `pyDictToStrMap` / `readText` + `--parse` / `--batch` / `--env-facts` /
//!       `--upstream-batch` 四个子命令的驱动函数。
//! ⚠️ 其余子命令（frames/heartbeat/tokens/http/chat/stream/speed/catalog/select/runtime）
//!    尚未搬；本文件**不打勾**。

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, BTreeSet};
use std::rc::Rc;

use indexmap::IndexMap;

use crate::catalog::speed::{
    RealSpeedFs, SpeedFs, SpeedIo, SpeedRegistry, bucket_label, bucket_of, default_path, enabled,
    pick_with,
};
use crate::catalog::{
    CatalogIo, CatalogPyError, TierCache as CatTierCache, build_combined_aliases,
    build_course_aliases, build_course_index, build_model_aliases, course_items, course_stable_key,
    gb_code_str, gb_table_dump, load_tiers, model_tier, new_tier_cache, pick_flagship, pick_model,
    pinyin_initial, pinyin_initials, py_is_digit, split_by_tier, split_model_code, strip_term,
    tier_file_path,
};
use crate::config::Env;
use crate::gateway::runtime::{
    BreakerState, ConfigLike, GatewayCfg, Tls, TlsBox, TraceIo, TraceOpts, breaker_error_msg,
    breaker_fail, breaker_ok, breaker_open, cfg_timeout_for, forward_clean_time,
    gateway_timeout_for, long_ctx, new_breaker, new_tls_box, note_stream_event,
    reset_stream_events, set_clean_time, take_clean_time, take_stream_events, trace_max_bytes,
    trace_write,
};
use crate::gateway::select::{
    SelectIo, alias_table, build_static_aliases, catalog_assemble, kg_assistant_models,
    match_model_code, resolve_target, split_model, upstream_model_codes, upstream_models,
};
use crate::gateway::upstreamclient::UpstreamError;
use crate::log::cap::{reasoning_cap, reset_reasoning_cap_provider, set_reasoning_cap_provider};
use crate::log::format::{PyError, py_scale, py_strftime_hms};
use crate::log::human::human;
use crate::log::paths::{
    Env as LogEnv, content_enabled, default_path as log_default_path, full_enabled, incoming_path,
};
use crate::log::rotate::rotate;
use crate::log::summarize::{shape, summarize_body};
use crate::log::write::{LogCtx, event, incoming, request};
use crate::openai::frames::{
    STREAM_CHUNK_CHARS, chunk_by_code_points, openai_chunk, openai_done, openai_finish,
    openai_tool_call_chunk, openai_usage_chunk, to_openai_stream,
};
use crate::openai::heartbeat::{HbErr, HbEvent, HbParts, Heartbeat};
use crate::openai::pydump::encode_utf8_strict;
use crate::openai::tokens::{estimate_tokens, estimate_tokens_of, usage_for};
use crate::prompt::build::{AgentBuildOpts, build_agent_question, build_plain_question};
use crate::prompt::family::ProtoFamily;
use crate::prompt::history::format_env_facts;
use crate::prompt::history::pick_quest;
use crate::protocol::index::JsonDiag;
use crate::protocol::index::{ParseOutcome, parse_agent_reply_safe};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_len, py_loads, py_num_repr, py_truthy,
};
use crate::protocol::pystr::py_str;
use crate::reasoning::gate::{
    ReasoningGate, sanitize_reasoning, strip_reasoning_drafts, tool_calls_of,
};
use crate::server::chat::{ChatDeps, handle_chat_non_stream, stamp_with_offset};
use crate::server::handler::{
    Deps, Freshness, HandlerGateway, Request, handle_get, handle_post_early,
};
use crate::server::idle::IdleStore;
use crate::server::stream::{StreamDeps, StreamSink, handle_chat_stream};
use crate::server::{ChatGateway, StreamEvent, StreamGateway};
use std::collections::HashMap;

use crate::upstream::body::{ChatBodyInput, build_chat_body};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::{CHAT_PATH, CLOUD_API, DEFAULT_MODEL};
use crate::upstream::creds::{
    CredsError, LoadOptions, cookie_value, jwt_field, load_cookie_file, load_credentials,
    uinfo_field, write_cookie_file,
};
use crate::upstream::headers::{HeaderList, build_headers};
use crate::upstream::http::{
    HttpResponse, PostRequest, Transport, is_auth_expired, json_or_sse, post_json,
};
use crate::upstream::http::{build_post_request, build_stream_request};
use crate::upstream::pytext::{py_decode_utf8_replace, py_splitlines, py_unquote};
use crate::upstream::sse::{chat_once, parse_sse_chunks};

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

fn diag_to_dict(d: &JsonDiag) -> PyDict {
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

fn headers_to_py(h: &HeaderList) -> PyVal {
    PyVal::List(
        h.iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(v.clone())]))
            .collect(),
    )
}

// ── --frames-cases ────────────────────────────────────────────────────

/// 用例级错误：名字 + 文案（对应 TS 的 `PyError` / `Error` 与 `fmtErr`）。
#[derive(Debug)]
struct CaseError {
    name: String,
    msg: String,
}

impl CaseError {
    fn new(name: &str, msg: &str) -> Self {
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
type CaseFail = (String, String);

fn fail(name: &str, msg: impl Into<String>) -> CaseFail {
    (name.to_owned(), msg.into())
}

fn fail_str(e: CaseFail) -> String {
    format!("{}: {}", e.0, e.1)
}

fn num_f64(v: &PyVal) -> Option<f64> {
    match v {
        PyVal::Num(n) => n.raw.parse::<f64>().ok(),
        _ => None,
    }
}

fn get_str(d: &PyDict, k: &str) -> Option<String> {
    match d.get(k) {
        Some(PyVal::Str(s)) => Some(s.clone()),
        _ => None,
    }
}

fn hex_of(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push_str(&format!("{b:02x}"));
    }
    out
}

fn str_list(items: Vec<String>) -> PyVal {
    PyVal::List(items.into_iter().map(PyVal::Str).collect())
}

fn must_load(v: Option<&PyVal>) -> Result<PyVal, CaseFail> {
    let Some(PyVal::Str(raw)) = v else {
        return Err(fail("ValueError", "bad_json"));
    };
    py_loads(raw).map_err(|_| fail("ValueError", "bad_json"))
}

fn gen_text(g: &PyVal) -> Result<String, CaseFail> {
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
fn resolve_text(d: &PyDict) -> Result<String, CaseFail> {
    if let Some(PyVal::Str(s)) = d.get("answer") {
        return Ok(s.clone());
    }
    match d.get("gen") {
        Some(g) => gen_text(g),
        None => Ok(String::new()),
    }
}

/// `runHeartbeatCase` 的同步版（队列与时钟都注入 ⇒ 不 sleep）。
fn heartbeat_case(d: &PyDict) -> Result<PyDict, CaseFail> {
    let items: Vec<String> = match d.get("items") {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
    };
    let raise_at = d.get("raise_at").and_then(num_f64).map(|x| x as usize);
    let raise_msg = get_str(d, "raise_msg").unwrap_or_else(|| "boom".to_owned());
    let interval = d.get("interval").and_then(num_f64).unwrap_or(0.0);
    let empties: Vec<i64> = match d.get("empties_before") {
        Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0) as i64).collect(),
        _ => Vec::new(),
    };
    let poll = d.get("poll").and_then(num_f64).unwrap_or(0.5);
    let hb_on = !matches!(d.get("on_heartbeat"), Some(PyVal::Bool(false)));
    let clock = Rc::new(Cell::new(d.get("t0").and_then(num_f64).unwrap_or(1000.0)));
    let trace = Rc::new(RefCell::new(Vec::<String>::new()));
    let yielded = Rc::new(RefCell::new(Vec::<String>::new()));
    let hb_count = Rc::new(Cell::new(0i64));

    // interval > 0：先把生产者结果全部塞进队列（等价于 Python 的 worker 线程）
    let puts: Rc<RefCell<Vec<Option<HbEvent<String>>>>> = Rc::new(RefCell::new(Vec::new()));
    if interval > 0.0 {
        let mut p = puts.borrow_mut();
        for (i, it) in items.iter().enumerate() {
            if Some(i) == raise_at {
                p.push(Some(HbEvent::Err(Box::new(CaseError::new(
                    "ValueError",
                    &raise_msg,
                )))));
            } else {
                p.push(Some(HbEvent::Item(it.clone())));
            }
        }
        p.push(Some(HbEvent::Eof));
    }

    // 直通分支（interval <= 0）
    let direct = {
        let items = items.clone();
        let raise_msg = raise_msg.clone();
        let idx = Cell::new(0usize);
        Box::new(move || -> Result<Option<String>, HbErr> {
            let i = idx.get();
            if i >= items.len() {
                return Ok(None);
            }
            idx.set(i + 1);
            if Some(i) == raise_at {
                return Err(Box::new(CaseError::new("ValueError", &raise_msg)));
            }
            Ok(Some(items[i].clone()))
        }) as Box<dyn FnMut() -> Result<Option<String>, HbErr>>
    };

    // 队列分支（interval > 0）：空转 poll 秒 ⇒ 返回 None（等价 queue.Empty）
    let queue = {
        let puts = puts.clone();
        let clock = clock.clone();
        let empties = empties.clone();
        let st = Rc::new(RefCell::new((0usize, None::<i64>)));
        Box::new(move |_timeout: f64| -> Option<HbEvent<String>> {
            let mut s = st.borrow_mut();
            let len = puts.borrow().len();
            if s.0 >= len {
                clock.set(clock.get() + poll);
                return None;
            }
            if s.1.is_none() {
                s.1 = Some(*empties.get(s.0).unwrap_or(&0));
            }
            if s.1.unwrap_or(0) > 0 {
                s.1 = Some(s.1.unwrap_or(0) - 1);
                clock.set(clock.get() + poll);
                return None;
            }
            s.1 = None;
            let ev = puts.borrow_mut()[s.0].take();
            s.0 += 1;
            ev
        }) as Box<dyn FnMut(f64) -> Option<HbEvent<String>>>
    };

    let on_hb: Option<Box<dyn FnMut()>> = if hb_on {
        let hb_count = hb_count.clone();
        let trace = trace.clone();
        Some(Box::new(move || {
            hb_count.set(hb_count.get() + 1);
            trace.borrow_mut().push("hb".to_owned());
        }))
    } else {
        None
    };
    let now = {
        let clock = clock.clone();
        Box::new(move || clock.get()) as Box<dyn Fn() -> f64>
    };

    let mut hb = Heartbeat::new(HbParts { direct, queue }, on_hb, interval, now).with_poll(poll);
    loop {
        match hb.next_item() {
            Ok(Some(v)) => {
                trace.borrow_mut().push(format!("i:{v}"));
                yielded.borrow_mut().push(v);
            }
            Ok(None) => break,
            Err(e) => {
                trace.borrow_mut().push(format!("e:{e}"));
                break;
            }
        }
    }

    let mut rec = PyDict::new();
    rec.set("trace", str_list(trace.borrow().clone()));
    rec.set("yielded", str_list(yielded.borrow().clone()));
    rec.set(
        "heartbeats",
        PyVal::Num(PyNum::new(hb_count.get().to_string())),
    );
    Ok(rec)
}

fn run_frames_case(d: &PyDict, now: f64) -> Result<PyDict, CaseFail> {
    let kind = get_str(d, "kind").unwrap_or_default();
    let mut rec = PyDict::new();
    match kind.as_str() {
        "chunk" => {
            let piece = get_str(d, "piece").unwrap_or_default();
            let reasoning = matches!(d.get("reasoning"), Some(PyVal::Bool(true)));
            rec.set(
                "hex",
                PyVal::Str(hex_of(&openai_chunk(&piece, reasoning, now))),
            );
        }
        "done" => {
            rec.set("hex", PyVal::Str(hex_of(&openai_done(now))));
        }
        "finish" => {
            let reason = get_str(d, "reason").unwrap_or_default();
            rec.set("hex", PyVal::Str(hex_of(&openai_finish(&reason, now))));
        }
        "usage" => {
            let usage = must_load(d.get("value_json"))?;
            rec.set("hex", PyVal::Str(hex_of(&openai_usage_chunk(&usage, now))));
        }
        "tool_call" => {
            let index = d.get("index").and_then(num_f64).unwrap_or(0.0) as i64;
            let call_id = get_str(d, "call_id").unwrap_or_default();
            let name = get_str(d, "name").unwrap_or_default();
            let args = get_str(d, "arguments").unwrap_or_default();
            rec.set(
                "hex",
                PyVal::Str(hex_of(&openai_tool_call_chunk(
                    index, &call_id, &name, &args, now,
                ))),
            );
        }
        "stream" => {
            let answer = resolve_text(d)?;
            let frames = to_openai_stream(&answer, now);
            let found = chunk_by_code_points(&answer, STREAM_CHUNK_CHARS);
            let used = if found.is_empty() {
                vec![answer.clone()]
            } else {
                found
            };
            rec.set(
                "frames_hex",
                str_list(frames.iter().map(|f| hex_of(f)).collect()),
            );
            rec.set(
                "piece_count",
                PyVal::Num(PyNum::new(used.len().to_string())),
            );
            rec.set(
                "piece_lens",
                PyVal::List(
                    used.iter()
                        .map(|x| PyVal::Num(PyNum::new(py_len(x).to_string())))
                        .collect(),
                ),
            );
            rec.set(
                "input_len",
                PyVal::Num(PyNum::new(py_len(&answer).to_string())),
            );
        }
        "dump" => {
            let v = must_load(d.get("value_json"))?;
            let dumped = py_dumps(&v).map_err(|e| fail("ValueError", format!("{e:?}")))?;
            rec.set("dumped", PyVal::Str(dumped));
        }
        "encode" => {
            let text = get_str(d, "text").unwrap_or_default();
            rec.set("bytes_hex", PyVal::Str(hex_of(&encode_utf8_strict(&text))));
        }
        "heartbeat" => return heartbeat_case(d),
        _ => return Err(fail("Error", format!("未知用例 kind: {kind}"))),
    }
    Ok(rec)
}

/// `--frames-cases`：`{now?, cases:[{id,kind,...}]}` ⇒ `{id:{hex|frames_hex|…|error}}`。
pub fn frames_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let now = root.get("now").and_then(num_f64).unwrap_or(1_700_000_000.0);
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let rec = match run_frames_case(d, now) {
                Ok(r) => r,
                Err((name, msg)) => {
                    let mut r = PyDict::new();
                    r.set("error", PyVal::Str(format!("{name}: {msg}")));
                    r
                }
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --http-cases ──────────────────────────────────────────────────────

struct HttpGw {
    api_key: String,
    models: Vec<PyVal>,
    throw_models: Option<String>,
}

impl HandlerGateway for HttpGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn upstream_models(&mut self, _course: &str) -> Result<Vec<PyVal>, String> {
        if let Some(m) = &self.throw_models {
            return Err(m.clone());
        }
        Ok(self.models.clone())
    }
}

struct HttpDeps {
    env: BTreeMap<String, String>,
    fresh: Freshness,
    env_report: PyVal,
    throw_env: Option<String>,
}

impl Deps for HttpDeps {
    fn freshness(&self) -> Freshness {
        self.fresh.clone()
    }
    fn env_report(&self) -> Result<PyVal, String> {
        if let Some(m) = &self.throw_env {
            return Err(m.clone());
        }
        Ok(self.env_report.clone())
    }
    fn env_map(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

fn str_map(v: Option<&PyVal>) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Some(PyVal::Dict(d)) = v {
        for (k, val) in d.iter() {
            out.insert(k.clone(), py_str(val));
        }
    }
    out
}

fn freshness_of(v: Option<&PyVal>) -> Freshness {
    let Some(PyVal::Dict(d)) = v else {
        return Freshness::default();
    };
    Freshness {
        fresh: match d.get("fresh") {
            Some(PyVal::Bool(b)) => Some(*b),
            _ => None,
        },
        started_at_iso: get_str(d, "started_at_iso").unwrap_or_default(),
        source_newest_iso: get_str(d, "source_newest_iso").unwrap_or_default(),
        stale_files: match d.get("stale_files") {
            Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
            _ => Vec::new(),
        },
    }
}

fn hex_to_bytes(s: &str) -> Vec<u8> {
    let b = s.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i + 1 < b.len() {
        let (Some(hi), Some(lo)) = ((b[i] as char).to_digit(16), (b[i + 1] as char).to_digit(16))
        else {
            break;
        };
        out.push((hi * 16 + lo) as u8);
        i += 2;
    }
    out
}

fn headers_py(h: &[(String, String)]) -> PyVal {
    PyVal::List(
        h.iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(v.clone())]))
            .collect(),
    )
}

/// `--http-cases`：`{api_key?, models?, freshness?, env_report?, cases:[…]}` ⇒
/// `{id:{raised,status,headers,body_hex,log_fields}}`。
pub fn http_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let models: Vec<PyVal> = match fx.get("models") {
        Some(PyVal::List(l)) => l.clone(),
        _ => Vec::new(),
    };
    let fx_api_key = get_str(&fx, "api_key").unwrap_or_default();
    let fx_throw_models = matches!(fx.get("throw_models"), Some(PyVal::Bool(true)));
    let fx_throw_env = matches!(fx.get("throw_env"), Some(PyVal::Bool(true)));
    let fx_models_msg = get_str(&fx, "throw_models_msg").unwrap_or_else(|| "boom".to_owned());
    let fx_env_msg = get_str(&fx, "throw_env_msg").unwrap_or_else(|| "env boom".to_owned());
    let fx_fresh = fx.get("freshness").cloned();
    let fx_report = fx.get("env_report").cloned().unwrap_or(PyVal::None);

    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let env = str_map(d.get("env"));
            let api_key = get_str(d, "api_key").unwrap_or_else(|| fx_api_key.clone());
            let throw_models = match d.get("throw_models") {
                Some(PyVal::Bool(b)) => *b,
                _ => fx_throw_models,
            };
            let throw_env = match d.get("throw_env") {
                Some(PyVal::Bool(b)) => *b,
                _ => fx_throw_env,
            };
            let mut gw = HttpGw {
                api_key,
                models: models.clone(),
                throw_models: if throw_models {
                    Some(fx_models_msg.clone())
                } else {
                    None
                },
            };
            let deps = HttpDeps {
                env: env.clone(),
                fresh: freshness_of(fx_fresh.as_ref()),
                env_report: fx_report.clone(),
                throw_env: if throw_env {
                    Some(fx_env_msg.clone())
                } else {
                    None
                },
            };
            let body = match get_str(d, "body_hex") {
                Some(h) => hex_to_bytes(&h),
                None => get_str(d, "body").unwrap_or_default().into_bytes(),
            };
            let req = Request {
                method: get_str(d, "method").unwrap_or_else(|| "GET".to_owned()),
                path: get_str(d, "path").unwrap_or_else(|| "/".to_owned()),
                headers: str_map(d.get("headers")),
                body,
            };

            let mut rec = PyDict::new();
            let early: Result<(Option<crate::server::handler::Response>, Option<PyDict>), String> =
                if req.method == "GET" {
                    Ok((Some(handle_get(&mut gw, &req, &deps)), None))
                } else {
                    handle_post_early(&gw, &req).map(|pe| (pe.resp, pe.log_fields))
                };
            match early {
                Ok((resp, log_fields)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set(
                        "status",
                        match &resp {
                            Some(r) => PyVal::Num(PyNum::new(r.status.to_string())),
                            None => PyVal::None,
                        },
                    );
                    rec.set(
                        "headers",
                        resp.as_ref()
                            .map(|r| headers_py(&r.headers))
                            .unwrap_or_else(|| PyVal::List(Vec::new())),
                    );
                    rec.set(
                        "body_hex",
                        PyVal::Str(resp.as_ref().map(|r| hex_of(&r.body)).unwrap_or_default()),
                    );
                    rec.set(
                        "log_fields",
                        match log_fields {
                            Some(d) => PyVal::Dict(d),
                            None => PyVal::None,
                        },
                    );
                }
                Err(_) => {
                    // Python 侧异常冒出去 ⇒ 连接被重置（runHttpCase 记 raised）
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    rec.set("log_fields", PyVal::None);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --reasoning-cases ─────────────────────────────────────────────────

fn cap_of(v: Option<&PyVal>) -> Option<i64> {
    match v {
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().ok().map(|x| x.trunc() as i64),
        _ => None,
    }
}

fn str_vec(v: Option<&PyVal>) -> Vec<String> {
    match v {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
    }
}

/// `--reasoning-cases`：strip / sanitize / gate / tool_calls。
pub fn reasoning_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = get_str(d, "kind").unwrap_or_default();
            let rec = match kind.as_str() {
                "strip" => {
                    let (o, n) = strip_reasoning_drafts(&get_str(d, "text").unwrap_or_default());
                    let mut r = PyDict::new();
                    r.set("out", PyVal::Str(o));
                    r.set("n", PyVal::Num(PyNum::new(n.to_string())));
                    r
                }
                "sanitize" => {
                    let text = get_str(d, "text").unwrap_or_default();
                    let cap = cap_of(d.get("cap"));
                    let want = matches!(d.get("want_info"), Some(PyVal::Bool(true)));
                    let mut info = PyDict::new();
                    let o =
                        sanitize_reasoning(&text, cap, if want { Some(&mut info) } else { None });
                    let mut r = PyDict::new();
                    r.set("out", PyVal::Str(o));
                    r.set("info", if want { PyVal::Dict(info) } else { PyVal::None });
                    r
                }
                "gate" => {
                    let mut g = ReasoningGate::new(cap_of(d.get("cap")));
                    let outs: Vec<String> =
                        str_vec(d.get("chunks")).iter().map(|x| g.feed(x)).collect();
                    let flush = g.flush();
                    let (cut, shown, total) = g.cut_info(cap_of(d.get("total")));
                    let mut ci = PyDict::new();
                    ci.set("cut", PyVal::Bool(cut));
                    ci.set("shown", PyVal::Num(PyNum::new(shown.to_string())));
                    ci.set("total", PyVal::Num(PyNum::new(total.to_string())));
                    let mut r = PyDict::new();
                    r.set("outs", str_list(outs));
                    r.set("flush", PyVal::Str(flush));
                    r.set("drafts", PyVal::Num(PyNum::new(g.drafts.to_string())));
                    r.set("sent", PyVal::Num(PyNum::new(g.sent.to_string())));
                    r.set("cut", PyVal::Bool(g.cut));
                    r.set("cut_info", PyVal::Dict(ci));
                    r
                }
                "tool_calls" => {
                    let calls: Vec<(String, String)> = match d.get("calls") {
                        Some(PyVal::List(l)) => l
                            .iter()
                            .map(|x| match x {
                                PyVal::List(p) => (
                                    p.first().map(py_str).unwrap_or_default(),
                                    p.get(1).map(py_str).unwrap_or_default(),
                                ),
                                _ => (String::new(), String::new()),
                            })
                            .collect(),
                        _ => Vec::new(),
                    };
                    let stamp = get_str(d, "stamp").unwrap_or_default();
                    let list: Vec<PyVal> = tool_calls_of(&calls, &stamp)
                        .into_iter()
                        .map(PyVal::Dict)
                        .collect();
                    let dumped = py_dumps(&PyVal::List(list))
                        .map_err(|e| CliError::Build(format!("{e:?}")))?;
                    let mut r = PyDict::new();
                    r.set("dumped", PyVal::Str(dumped));
                    r
                }
                // ⚠️ 与 TS 一致：runReasoningCase **不 catch** ⇒ 未知 kind 让整批中止
                _ => return Err(CliError::Build(format!("Error: 未知用例 kind: {kind}"))),
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --prompt-batch ────────────────────────────────────────────────────

/// `--prompt-batch`：`{items:[{id,file}]}` + 语料 ⇒ `{id:{text}}`。
pub fn prompt_batch(
    env: &dyn Env,
    index_json: &str,
    files: &BTreeMap<String, String>,
) -> Result<String, CliError> {
    let parsed = py_loads(index_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(idx) = parsed else {
        return Err(CliError::Build("index 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(items)) = idx.get("items") {
        for it in items {
            let PyVal::Dict(d) = it else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let Some(PyVal::Str(file)) = d.get("file") else {
                continue;
            };
            let Some(text) = files.get(file) else {
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            let parsed_rec =
                py_loads(&read_text(text)).map_err(|e| CliError::Build(format!("{e:?}")))?;
            let PyVal::Dict(rec) = parsed_rec else {
                return Err(CliError::Build("语料不是 dict".to_owned()));
            };
            let messages = rec.get("messages").cloned().unwrap_or(PyVal::None);
            let tools = rec.get("tools").cloned().unwrap_or(PyVal::None);
            let compact = matches!(rec.get("compact_lite"), Some(PyVal::Bool(true)));
            let forward_system = matches!(rec.get("forward_system"), Some(PyVal::Bool(true)));
            let (_, quest) = pick_quest(env, &messages, "");
            let text = if compact {
                build_plain_question(env, &messages, &quest, forward_system, false)
            } else {
                let mut diag = JsonDiag::new();
                build_agent_question(
                    env,
                    &messages,
                    &tools,
                    &quest,
                    forward_system,
                    "",
                    ProtoFamily::Empty,
                    &AgentBuildOpts::default(),
                    &mut diag,
                )
            }
            .map_err(|e| CliError::Build(format!("{e:?}")))?;
            let mut r = PyDict::new();
            r.set("text", PyVal::Str(text));
            out.set(id, PyVal::Dict(r));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --upstream-cases ──────────────────────────────────────────────────

enum UpAbort {
    /// TS `isConfigError` ⇒ 整条 case 记 `{error: "config_error"}`
    Config,
    /// TS 抛出去 ⇒ 整个 --upstream-cases 进程非零退出
    Unknown(String),
}

fn up_config_err() -> PyDict {
    let mut r = PyDict::new();
    r.set("error", PyVal::Str("config_error".to_owned()));
    r
}

fn hex_vecs(v: Option<&PyVal>) -> Vec<Vec<u8>> {
    str_vec(v).iter().map(|h| hex_to_bytes(h)).collect()
}

struct QueueTransport {
    q: Vec<(i64, Vec<u8>)>,
    calls: usize,
}

impl Transport for QueueTransport {
    fn post(&mut self, _req: &PostRequest) -> HttpResponse {
        let resp = if self.q.is_empty() {
            HttpResponse {
                status: 0,
                headers: Vec::new(),
                body: Vec::new(),
            }
        } else {
            let i = self.calls.min(self.q.len() - 1);
            HttpResponse {
                status: self.q[i].0,
                headers: Vec::new(),
                body: self.q[i].1.clone(),
            }
        };
        self.calls += 1;
        resp
    }
}

fn run_upstream_case(env: &dyn Env, d: &PyDict, tmp: &str) -> Result<PyDict, UpAbort> {
    let kind = get_str(d, "kind").unwrap_or_default();
    match kind.as_str() {
        "body" => {
            let cfg_err = |_e| UpAbort::Config;
            let rec = request_shape(
                env,
                &get_str(d, "app_code").unwrap_or_default(),
                &get_str(d, "question").unwrap_or_default(),
                &get_str(d, "model").unwrap_or_else(|| DEFAULT_MODEL.to_owned()),
                &get_str(d, "clean_time").unwrap_or_default(),
                d.get("now").and_then(num_f64).unwrap_or(0.0) as i64,
                &get_str(d, "rand_full").unwrap_or_default(),
                d.get("timeout").and_then(num_f64).map(|x| x as i64),
                &get_str(d, "path").unwrap_or_else(|| CHAT_PATH.to_owned()),
            )
            .map_err(cfg_err)?;
            Ok(rec)
        }
        "sse" | "chat_once" => {
            let chunks = hex_vecs(d.get("chunks_hex"));
            let refs: Vec<&[u8]> = chunks.iter().map(|c| c.as_slice()).collect();
            let (events, error) = parse_sse_chunks(&refs);
            let mut r = PyDict::new();
            if let Some(e) = error {
                r.set("error", PyVal::Str(e));
                return Ok(r);
            }
            if kind == "sse" {
                r.set(
                    "events",
                    PyVal::List(
                        events
                            .iter()
                            .map(|(k, t)| {
                                PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(t.clone())])
                            })
                            .collect(),
                    ),
                );
            } else {
                let o = chat_once(&events);
                r.set("answer", PyVal::Str(o.answer));
                r.set("reasoning", PyVal::Str(o.reasoning));
                r.set("events", str_list(o.events));
            }
            Ok(r)
        }
        "decode" => {
            let bytes = hex_to_bytes(&get_str(d, "bytes_hex").unwrap_or_default());
            let mut r = PyDict::new();
            r.set("text", PyVal::Str(py_decode_utf8_replace(&bytes)));
            Ok(r)
        }
        "splitlines" => {
            let mut r = PyDict::new();
            r.set(
                "lines",
                str_list(py_splitlines(&get_str(d, "text").unwrap_or_default())),
            );
            Ok(r)
        }
        "unquote" => {
            let mut r = PyDict::new();
            r.set(
                "text",
                PyVal::Str(py_unquote(&get_str(d, "text").unwrap_or_default())),
            );
            Ok(r)
        }
        "sysprompt" => {
            let mut r = PyDict::new();
            r.set(
                "text",
                PyVal::Str(crate::upstream::body::system_prompt(env)),
            );
            Ok(r)
        }
        "timeout" => {
            let cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let ns: Vec<i64> = match d.get("prompt_chars") {
                Some(PyVal::List(l)) => {
                    l.iter().map(|v| num_f64(v).unwrap_or(0.0) as i64).collect()
                }
                _ => Vec::new(),
            };
            let mut r = PyDict::new();
            r.set(
                "timeouts",
                PyVal::List(
                    ns.iter()
                        .map(|n| PyVal::Num(PyNum::new(cfg.timeout_for(Some(*n)).to_string())))
                        .collect(),
                ),
            );
            Ok(r)
        }
        "cookie_file" => {
            let name = get_str(d, "cookie_file").unwrap_or_default();
            let path = format!("{tmp}/{name}");
            let m = load_cookie_file(&path).map_err(|_| UpAbort::Config)?;
            let mut r = PyDict::new();
            r.set(
                "mapping",
                PyVal::Str(py_dumps(&PyVal::Dict(m)).unwrap_or_default()),
            );
            Ok(r)
        }
        "cookie_value" => {
            let mut r = PyDict::new();
            r.set(
                "value",
                PyVal::Str(cookie_value(
                    &get_str(d, "cookie").unwrap_or_default(),
                    &get_str(d, "name").unwrap_or_default(),
                )),
            );
            Ok(r)
        }
        "jwt_field" => {
            let mut r = PyDict::new();
            r.set(
                "value",
                PyVal::Str(jwt_field(
                    &get_str(d, "token").unwrap_or_default(),
                    &get_str(d, "field").unwrap_or_default(),
                )),
            );
            Ok(r)
        }
        "uinfo_field" => {
            let mut r = PyDict::new();
            match uinfo_field(
                &get_str(d, "uinfo").unwrap_or_default(),
                &get_str(d, "field").unwrap_or_default(),
            ) {
                Ok(v) => r.set("value", PyVal::Str(v)),
                Err(CredsError::NonDictPayload) => {
                    r.set("error", PyVal::Str("non_dict_payload".to_owned()))
                }
                Err(_) => r.set("error", PyVal::Str("non_dict_payload".to_owned())),
            }
            Ok(r)
        }
        "auth_expired" => {
            let mut r = PyDict::new();
            match py_loads(&get_str(d, "obj_json").unwrap_or_default()) {
                Ok(v) => r.set("expired", PyVal::Bool(is_auth_expired(&v))),
                Err(_) => r.set("error", PyVal::Str("bad_json".to_owned())),
            }
            Ok(r)
        }
        "json_or_sse" => {
            let raw: Option<Vec<u8>> = match get_str(d, "raw_hex") {
                Some(h) => Some(hex_to_bytes(&h)),
                None => get_str(d, "raw").map(|s| s.into_bytes()),
            };
            let d2 = json_or_sse(raw.as_deref());
            let mut r = PyDict::new();
            r.set(
                "obj",
                PyVal::Str(py_dumps(&PyVal::Dict(d2)).unwrap_or_default()),
            );
            Ok(r)
        }
        "post_json" => {
            let cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let mut r = PyDict::new();
            let body = match py_loads(&get_str(d, "body_json").unwrap_or_default()) {
                Ok(PyVal::Dict(b)) => b,
                _ => {
                    r.set("error", PyVal::Str("bad_body_json".to_owned()));
                    return Ok(r);
                }
            };
            let q: Vec<(i64, Vec<u8>)> = match d.get("responses") {
                Some(PyVal::List(l)) => l
                    .iter()
                    .map(|x| {
                        let PyVal::Dict(rd) = x else {
                            return (0, Vec::new());
                        };
                        (
                            rd.get("status").and_then(num_f64).unwrap_or(0.0) as i64,
                            hex_to_bytes(&get_str(rd, "raw_hex").unwrap_or_default()),
                        )
                    })
                    .collect(),
                _ => Vec::new(),
            };
            let refresh_flag = matches!(d.get("refresh"), Some(v) if py_truthy(v));
            let mut transport = QueueTransport { q, calls: 0 };
            let mut refresh_calls = 0i64;
            let mut refresh = || {
                refresh_calls += 1;
                refresh_flag
            };
            let out = post_json(
                &cfg,
                &get_str(d, "path").unwrap_or_default(),
                &body,
                &mut transport,
                Some(&mut refresh),
            );
            let calls = transport.calls as i64;
            r.set("result", PyVal::Str(py_dumps(&out).unwrap_or_default()));
            r.set("calls", PyVal::Num(PyNum::new(calls.to_string())));
            r.set(
                "refresh_calls",
                PyVal::Num(PyNum::new(refresh_calls.to_string())),
            );
            Ok(r)
        }
        "creds" => {
            let mut cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let sidecar: Option<PyDict> = match d.get("sidecar") {
                Some(PyVal::Dict(sm)) => Some(sm.clone()),
                _ => None,
            };
            let args: Rc<RefCell<Vec<String>>> = Rc::new(RefCell::new(Vec::new()));
            let mut fetch = |ssh: &str, ctr: &str| -> Option<PyDict> {
                let mut a = args.borrow_mut();
                a.clear();
                a.push(ssh.to_owned());
                a.push(ctr.to_owned());
                sidecar.clone()
            };
            let allow_write = matches!(d.get("write_cookie_file"), Some(v) if py_truthy(v))
                && !tmp.is_empty()
                && cfg.cookie_file.starts_with(tmp);
            let mut write = |path: &str, m: &PyDict| write_cookie_file(path, m);
            let school = get_str(d, "fetch_school_id");
            let mut school_cb = || school.clone().unwrap_or_default();
            let opts = LoadOptions {
                fetch_sidecar: Some(&mut fetch),
                write_cookie_file: if allow_write { Some(&mut write) } else { None },
                fetch_school_id: if school.is_some() {
                    Some(&mut school_cb)
                } else {
                    None
                },
            };
            let mut r = PyDict::new();
            match load_credentials(&mut cfg, opts) {
                Ok((message, src)) => {
                    r.set("message", PyVal::Str(message));
                    r.set("cred_source", PyVal::Str(src));
                    r.set("cookie", PyVal::Str(cfg.cookie));
                    r.set("token", PyVal::Str(cfg.token));
                    r.set("zhsuid", PyVal::Str(cfg.zhsuid));
                    r.set("user_nid", PyVal::Str(cfg.user_nid));
                    r.set("cas_token", PyVal::Str(cfg.cas_token));
                    r.set("school_id", PyVal::Str(cfg.school_id));
                    r.set("sidecar_args", str_list(args.borrow().clone()));
                }
                Err(CredsError::NonDictPayload) => {
                    r.set("error", PyVal::Str("non_dict_payload".to_owned()));
                }
                Err(e) => {
                    r.set("error", PyVal::Str(e.to_string()));
                    r.set("error_kind", PyVal::Str("credentials_missing".to_owned()));
                }
            }
            Ok(r)
        }
        _ => Err(UpAbort::Unknown(kind)),
    }
}

/// `--upstream-cases`：16 种 kind（body / sse / chat_once / … / creds）。
pub fn upstream_cases(env: &dyn Env, cases_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let rec = match run_upstream_case(env, d, tmp) {
                Ok(r) => r,
                Err(UpAbort::Config) => up_config_err(),
                Err(UpAbort::Unknown(k)) => {
                    return Err(CliError::Build(format!("Error: 未知用例 kind: {k}")));
                }
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --chat-cases ──────────────────────────────────────────────────────

#[derive(Default)]
struct ChatCap {
    log_fields: RefCell<Vec<PyVal>>,
    incoming: RefCell<Vec<PyVal>>,
    speed: RefCell<Vec<PyVal>>,
    traces: RefCell<Vec<PyVal>>,
    ra: RefCell<Vec<PyVal>>,
    resolve: RefCell<Vec<PyVal>>,
    ask: RefCell<Vec<PyVal>>,
    ask_stream: RefCell<Vec<PyVal>>,
    clean: RefCell<Vec<PyVal>>,
    env_calls: RefCell<Vec<PyVal>>,
}

fn must(spec: &PyDict, name: &str) -> Result<PyVal, String> {
    match spec.get(name) {
        None | Some(PyVal::None) => Err(format!("未配置的 gw 方法: {name}")),
        Some(PyVal::Dict(d)) if d.get("raise").is_some() => Err(py_str(d.get("raise").unwrap())),
        Some(v) => Ok(v.clone()),
    }
}

fn as_pair(v: &PyVal) -> (String, String) {
    match v {
        PyVal::List(l) => (
            l.first().map(py_str).unwrap_or_default(),
            l.get(1).map(py_str).unwrap_or_default(),
        ),
        _ => (String::new(), String::new()),
    }
}

struct ChatGw {
    api_key: String,
    spec: PyDict,
    cap: Rc<ChatCap>,
    ask_stream_events: Vec<StreamEvent>,
    ask_stream_err: Option<(String, String)>,
}

impl HandlerGateway for ChatGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn upstream_models(&mut self, _course: &str) -> Result<Vec<PyVal>, String> {
        Ok(Vec::new())
    }
}

impl ChatGateway for ChatGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn split_model(&mut self, _model: &str) -> Result<(String, String), UpstreamError> {
        must(&self.spec, "split_model")
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn is_auto(&self, _model: &str) -> bool {
        must(&self.spec, "is_auto")
            .map(|v| py_truthy(&v))
            .unwrap_or(false)
    }
    fn course_model_codes(&self, _course: &str) -> Vec<String> {
        match must(&self.spec, "course_model_codes") {
            Ok(PyVal::List(l)) => l.iter().map(py_str).collect(),
            _ => Vec::new(),
        }
    }
    fn split_course_only(&self, _model: &str) -> String {
        must(&self.spec, "split_course_only")
            .map(|v| py_str(&v))
            .unwrap_or_default()
    }
    fn courses(&self) -> Vec<PyVal> {
        match must(&self.spec, "courses") {
            Ok(PyVal::List(l)) => l,
            _ => Vec::new(),
        }
    }
    fn resolve_auto(
        &self,
        model: &str,
        agent_mode: bool,
        prompt_chars: usize,
        force_lane: bool,
    ) -> Result<(String, String), UpstreamError> {
        self.cap.ra.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(model.to_owned()),
            PyVal::Bool(agent_mode),
            PyVal::Num(PyNum::new(prompt_chars.to_string())),
            PyVal::Bool(force_lane),
        ]));
        let name = if force_lane {
            "resolve_auto_lane"
        } else {
            "resolve_auto"
        };
        must(&self.spec, name)
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError> {
        self.cap
            .resolve
            .borrow_mut()
            .push(PyVal::Str(course.to_owned()));
        must(&self.spec, "resolve")
            .map(|_| PyVal::Dict(PyDict::new()))
            .map_err(UpstreamError::Transport)
    }
    fn ask(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError> {
        self.cap.ask.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(course.to_owned()),
            PyVal::Str(question.to_owned()),
            PyVal::Str(model.to_owned()),
        ]));
        must(&self.spec, "ask")
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn set_clean_time(&mut self, ct: &str) {
        self.cap.clean.borrow_mut().push(PyVal::Str(ct.to_owned()));
        let _ = must(&self.spec, "set_clean_time");
    }
    fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>) {
        let mut d = PyDict::new();
        d.set("kind", PyVal::Str(kind.to_owned()));
        d.set("text", PyVal::Str(text.to_owned()));
        d.set(
            "extra",
            PyVal::Str(match extra {
                Some(x) => py_dumps(&PyVal::Dict(x.clone())).unwrap_or_default(),
                None => "null".to_owned(),
            }),
        );
        self.cap.traces.borrow_mut().push(PyVal::Dict(d));
    }
}

impl StreamGateway for ChatGw {
    fn ask_stream(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        self.cap.ask_stream.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(course.to_owned()),
            PyVal::Str(question.to_owned()),
            PyVal::Str(model.to_owned()),
        ]));
        if let Some((py, msg)) = &self.ask_stream_err {
            return Err(UpstreamError::Named(py.clone(), msg.clone()));
        }
        Ok(self.ask_stream_events.clone())
    }
}

struct ChatDepsImpl {
    env: BTreeMap<String, String>,
    seq: Vec<f64>,
    idx: Cell<usize>,
    now_ns: String,
    facts: PyVal,
    caps: PyVal,
    rendered: String,
    /// TS 的 facts_raise：extractClientFacts 抛异常被 chat.ts **catch** ⇒ envExtra=""
    facts_raise: bool,
    hb_interval: i64,
    hb_calls: RefCell<Vec<PyVal>>,
    cap: Rc<ChatCap>,
    idle: RefCell<IdleStore>,
}

impl StreamDeps for ChatDepsImpl {
    fn heartbeat_interval(&self) -> i64 {
        self.hb_interval
    }
    fn send_keepalive(&self) {}
    fn with_heartbeat(&self, events: Vec<StreamEvent>, interval: i64) -> Vec<StreamEvent> {
        self.hb_calls
            .borrow_mut()
            .push(PyVal::Num(PyNum::new(interval.to_string())));
        events
    }
}

impl ChatDeps for ChatDepsImpl {
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
    fn now(&self) -> f64 {
        let i = self.idx.get();
        let v = self
            .seq
            .get(i.min(self.seq.len().saturating_sub(1)))
            .copied()
            .unwrap_or(0.0);
        self.idx.set(i + 1);
        v
    }
    fn now_ns(&self) -> String {
        self.now_ns.clone()
    }
    fn log_request(&self, fields: &PyDict) {
        let entries: Vec<PyVal> = fields
            .iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), v.clone()]))
            .collect();
        self.cap.log_fields.borrow_mut().push(PyVal::List(entries));
    }
    fn log_incoming(&self, req: &PyVal, agent: i64) {
        self.cap.incoming.borrow_mut().push(PyVal::List(vec![
            PyVal::Num(PyNum::new(agent.to_string())),
            PyVal::Str(py_dumps(req).unwrap_or_default()),
        ]));
    }
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    ) {
        let mut d = PyDict::new();
        d.set("model", PyVal::Str(model.to_owned()));
        d.set("seconds", PyVal::Num(PyNum::new(fmt_num(secs))));
        d.set("ok", PyVal::Bool(ok));
        d.set(
            "tool_ok",
            match tool_ok {
                Some(b) => PyVal::Bool(b),
                None => PyVal::None,
            },
        );
        d.set(
            "prompt_chars",
            PyVal::Num(PyNum::new(prompt_chars.unwrap_or(0).to_string())),
        );
        self.cap.speed.borrow_mut().push(PyVal::Dict(d));
    }
    fn extract_client_facts(&self, sys_text: &str) -> PyVal {
        let mut d = PyDict::new();
        d.set("sys_text", PyVal::Str(sys_text.to_owned()));
        self.cap.env_calls.borrow_mut().push(PyVal::Dict(d));
        self.facts.clone()
    }
    fn render_env(&self, _facts: &PyVal, _caps: &PyVal) -> String {
        if self.facts_raise {
            return String::new();
        }
        self.rendered.clone()
    }
    fn detect_env(&self) -> PyVal {
        self.caps.clone()
    }
    fn idle_store(&self) -> &RefCell<IdleStore> {
        &self.idle
    }
    fn now_stamp(&self, now: f64) -> String {
        // ⚠️ 生成器用 TZ=UTC 跑 TS ⇒ 这里固定 UTC，避免宿主机时区造成假红
        stamp_with_offset(now, 0)
    }
}

/// JS 数字的 JSON 形状（TS 侧 `seconds` 是 number ⇒ `1.0` 输出成 `1`）。
fn fmt_num(x: f64) -> String {
    if x == 0.0 {
        return "0".to_owned();
    }
    if x.is_finite() && x.fract() == 0.0 && x.abs() < 9e15 {
        return format!("{}", x as i64);
    }
    format!("{x}")
}

fn cap_snapshot(cap: &ChatCap) -> (PyVal, PyVal, PyVal, PyVal, PyVal, PyVal) {
    let gw_calls = {
        let mut d = PyDict::new();
        d.set("resolve_auto", PyVal::List(cap.ra.borrow().clone()));
        d.set("resolve", PyVal::List(cap.resolve.borrow().clone()));
        d.set("ask", PyVal::List(cap.ask.borrow().clone()));
        d.set("clean_time", PyVal::List(cap.clean.borrow().clone()));
        PyVal::Dict(d)
    };
    (
        PyVal::List(cap.log_fields.borrow().clone()),
        PyVal::List(cap.incoming.borrow().clone()),
        PyVal::List(cap.speed.borrow().clone()),
        PyVal::List(cap.traces.borrow().clone()),
        gw_calls,
        PyVal::List(cap.env_calls.borrow().clone()),
    )
}

/// `--chat-cases`：非流式整链（handlePostEarly → handleChatNonStream）+ 桩记录。
pub fn chat_cases(fixture_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let seq: Vec<f64> = match fx.get("now_seq") {
        Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
        _ => Vec::new(),
    };
    let now_ns = get_str(&fx, "now_ns").unwrap_or_default();
    let facts = fx.get("facts").cloned().unwrap_or(PyVal::None);
    let caps = fx.get("caps").cloned().unwrap_or(PyVal::None);
    let rendered = get_str(&fx, "rendered").unwrap_or_default();

    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let cap = Rc::new(ChatCap::default());
            let mut gw = ChatGw {
                api_key: get_str(d, "api_key").unwrap_or_default(),
                spec: match d.get("gw") {
                    Some(PyVal::Dict(s)) => s.clone(),
                    _ => PyDict::new(),
                },
                cap: cap.clone(),
                ask_stream_events: Vec::new(),
                ask_stream_err: None,
            };
            let body_text = get_str(d, "body").unwrap_or_default();
            let body_bytes = encode_utf8_strict(&body_text);
            let mut headers = BTreeMap::new();
            match d.get("headers") {
                Some(PyVal::Dict(h)) => {
                    for (k, v) in h.iter() {
                        headers.insert(k.clone(), py_str(v));
                    }
                }
                _ => {
                    headers.insert("Content-Length".to_owned(), body_bytes.len().to_string());
                }
            }
            let req = Request {
                method: "POST".to_owned(),
                path: get_str(d, "path").unwrap_or_else(|| "/v1/chat/completions".to_owned()),
                headers,
                body: body_bytes,
            };
            let env = str_map(d.get("env"));
            let deps = ChatDepsImpl {
                env,
                seq: seq.clone(),
                idx: Cell::new(0),
                now_ns: now_ns.clone(),
                facts: facts.clone(),
                caps: caps.clone(),
                rendered: rendered.clone(),
                facts_raise: matches!(d.get("facts_raise"), Some(v) if py_truthy(v)),
                hb_interval: 0,
                hb_calls: RefCell::new(Vec::new()),
                cap: cap.clone(),
                idle: RefCell::new(IdleStore::new()),
            };

            let mut rec = PyDict::new();
            let early = handle_post_early(&gw, &req);
            let mut is_early = false;
            let mut pe_log: Option<PyDict> = None;
            let (status, resp) = match early {
                Err(_) => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    out.set(id, PyVal::Dict(rec));
                    continue;
                }
                Ok(pe) => match pe.resp {
                    Some(r) => {
                        is_early = true;
                        pe_log = pe.log_fields;
                        (Some(r.status), Some(r))
                    }
                    None => {
                        let body = pe.req.unwrap_or_else(PyDict::new);
                        match handle_chat_non_stream(&mut gw, &body, &deps) {
                            Ok(r) => (Some(r.status), Some(r)),
                            Err(_) => (None, None),
                        }
                    }
                },
            };
            match (status, resp) {
                (Some(st), Some(r)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set("status", PyVal::Num(PyNum::new(st.to_string())));
                    rec.set("headers", headers_py(&r.headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&r.body)));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    if is_early {
                        // TS：`log_fields: pe.logFields ? [Object.entries(pe.logFields)] : []`
                        let v = match pe_log {
                            Some(p) => {
                                let entries: Vec<PyVal> = p
                                    .iter()
                                    .map(|(k, val)| {
                                        PyVal::List(vec![PyVal::Str(k.clone()), val.clone()])
                                    })
                                    .collect();
                                PyVal::List(vec![PyVal::List(entries)])
                            }
                            None => PyVal::List(Vec::new()),
                        };
                        rec.set("log_fields", v);
                    } else {
                        rec.set("log_fields", lf);
                    }
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                }
                _ => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --stream-cases ────────────────────────────────────────────────────

struct CapSink {
    chunks: Vec<u8>,
    flushes: i64,
    closed: bool,
    head_status: Option<i64>,
    head_headers: Vec<(String, String)>,
}

impl StreamSink for CapSink {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]) {
        self.head_status = Some(status);
        self.head_headers = headers.to_vec();
    }
    fn write(&mut self, chunk: &[u8]) {
        self.chunks.extend_from_slice(chunk);
    }
    fn flush(&mut self) {
        self.flushes += 1;
    }
    fn close_connection(&mut self) {
        self.closed = true;
    }
}

fn cap_snapshot_stream(
    cap: &ChatCap,
    hb_calls: &RefCell<Vec<PyVal>>,
) -> (PyVal, PyVal, PyVal, PyVal, PyVal, PyVal, PyVal) {
    let gw_calls = {
        let mut d = PyDict::new();
        d.set("resolve_auto", PyVal::List(cap.ra.borrow().clone()));
        d.set("resolve", PyVal::List(cap.resolve.borrow().clone()));
        d.set("ask", PyVal::List(cap.ask.borrow().clone()));
        d.set("ask_stream", PyVal::List(cap.ask_stream.borrow().clone()));
        d.set("clean_time", PyVal::List(cap.clean.borrow().clone()));
        PyVal::Dict(d)
    };
    (
        PyVal::List(cap.log_fields.borrow().clone()),
        PyVal::List(cap.incoming.borrow().clone()),
        PyVal::List(cap.speed.borrow().clone()),
        PyVal::List(cap.traces.borrow().clone()),
        gw_calls,
        PyVal::List(cap.env_calls.borrow().clone()),
        PyVal::List(hb_calls.borrow().clone()),
    )
}

/// `--stream-cases`：流式整链（handlePostEarly → handleChatStream + 假 sink）。
pub fn stream_cases(fixture_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fx_seq: Vec<f64> = match fx.get("now_seq") {
        Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
        _ => Vec::new(),
    };
    let now_ns = get_str(&fx, "now_ns").unwrap_or_default();
    let facts = fx.get("facts").cloned().unwrap_or(PyVal::None);
    let caps = fx.get("caps").cloned().unwrap_or(PyVal::None);
    let rendered = get_str(&fx, "rendered").unwrap_or_default();

    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let cap = Rc::new(ChatCap::default());
            // ask_stream 脚本：`{raise:{py,msg}}` ⇒ 立即抛；否则事件列表
            let mut ask_events: Vec<StreamEvent> = Vec::new();
            let mut ask_err: Option<(String, String)> = None;
            match d.get("ask_stream") {
                Some(PyVal::List(l)) => {
                    for ev in l {
                        if let PyVal::List(pair) = ev
                            && pair.len() >= 2
                        {
                            ask_events.push((py_str(&pair[0]), pair[1].clone()));
                        }
                    }
                }
                Some(PyVal::Dict(r)) if r.get("raise").is_some() => {
                    if let Some(PyVal::Dict(inner)) = r.get("raise") {
                        ask_err = Some((
                            get_str(inner, "py").unwrap_or_default(),
                            get_str(inner, "msg").unwrap_or_default(),
                        ));
                    }
                }
                _ => {}
            }
            let mut gw = ChatGw {
                api_key: get_str(d, "api_key").unwrap_or_default(),
                spec: match d.get("gw") {
                    Some(PyVal::Dict(s)) => s.clone(),
                    _ => PyDict::new(),
                },
                cap: cap.clone(),
                ask_stream_events: ask_events,
                ask_stream_err: ask_err,
            };
            let body_text = get_str(d, "body").unwrap_or_default();
            let body_bytes = encode_utf8_strict(&body_text);
            let mut headers = BTreeMap::new();
            match d.get("headers") {
                Some(PyVal::Dict(h)) => {
                    for (k, v) in h.iter() {
                        headers.insert(k.clone(), py_str(v));
                    }
                }
                _ => {
                    headers.insert("Content-Length".to_owned(), body_bytes.len().to_string());
                }
            }
            let req = Request {
                method: "POST".to_owned(),
                path: get_str(d, "path").unwrap_or_else(|| "/v1/chat/completions".to_owned()),
                headers,
                body: body_bytes,
            };
            let env = str_map(d.get("env"));
            let hb_interval = {
                let raw = env.get("POLYMAS_HEARTBEAT").cloned().unwrap_or_default();
                raw.trim().parse::<i64>().unwrap_or(0)
            };
            let seq = match d.get("now_seq") {
                Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
                _ => fx_seq.clone(),
            };
            let deps = ChatDepsImpl {
                env,
                seq,
                idx: Cell::new(0),
                now_ns: now_ns.clone(),
                facts: facts.clone(),
                caps: caps.clone(),
                rendered: rendered.clone(),
                facts_raise: false,
                hb_interval,
                hb_calls: RefCell::new(Vec::new()),
                cap: cap.clone(),
                idle: RefCell::new(IdleStore::new()),
            };

            let mut sink = CapSink {
                chunks: Vec::new(),
                flushes: 0,
                closed: false,
                head_status: None,
                head_headers: Vec::new(),
            };
            let mut rec = PyDict::new();
            let early = handle_post_early(&gw, &req);
            let mut is_early = false;
            let mut pe_log: Option<PyDict> = None;
            let result: Result<Option<crate::server::handler::Response>, ()> = match early {
                Err(_) => Err(()),
                Ok(pe) => match pe.resp {
                    Some(r) => {
                        is_early = true;
                        pe_log = pe.log_fields;
                        Ok(Some(r))
                    }
                    None => {
                        let body = pe.req.unwrap_or_else(PyDict::new);
                        match handle_chat_stream(&mut gw, &body, &deps, &mut sink) {
                            Ok(v) => Ok(v),
                            Err(_) => Err(()),
                        }
                    }
                },
            };
            match result {
                Err(()) => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    rec.set("hb_calls", hb);
                }
                Ok(Some(r)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set("status", PyVal::Num(PyNum::new(r.status.to_string())));
                    rec.set("headers", headers_py(&r.headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&r.body)));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    if is_early {
                        let v = match pe_log {
                            Some(p) => {
                                let entries: Vec<PyVal> = p
                                    .iter()
                                    .map(|(k, val)| {
                                        PyVal::List(vec![PyVal::Str(k.clone()), val.clone()])
                                    })
                                    .collect();
                                PyVal::List(vec![PyVal::List(entries)])
                            }
                            None => PyVal::List(Vec::new()),
                        };
                        rec.set("log_fields", v);
                    } else {
                        rec.set("log_fields", lf);
                    }
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    rec.set("hb_calls", hb);
                }
                Ok(None) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set(
                        "status",
                        match sink.head_status {
                            Some(s) => PyVal::Num(PyNum::new(s.to_string())),
                            None => PyVal::None,
                        },
                    );
                    rec.set("headers", headers_py(&sink.head_headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&sink.chunks)));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    rec.set("hb_calls", hb);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --select-cases ────────────────────────────────────────────────────

fn err_rec(py: &str, msg: &str) -> PyVal {
    let mut inner = PyDict::new();
    inner.set("py", PyVal::Str(py.to_owned()));
    inner.set("msg", PyVal::Str(msg.to_owned()));
    let mut d = PyDict::new();
    d.set("__err__", PyVal::Dict(inner));
    PyVal::Dict(d)
}

struct SelIo<'a> {
    agents: Option<&'a PyVal>,
    mapinfo: Option<&'a PyVal>,
    models: Option<&'a PyVal>,
    agent_calls: Cell<i64>,
    map_calls: Cell<i64>,
    models_calls: Cell<i64>,
}

impl SelectIo for SelIo<'_> {
    fn agent_of_course(&self, cid: &str) -> PyVal {
        self.agent_calls.set(self.agent_calls.get() + 1);
        match self.agents.and_then(|v| match v {
            PyVal::Dict(d) => d.get(cid),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => deep_copy(v),
            _ => PyVal::None,
        }
    }
    fn map_info(&self, cid: &str) -> Result<PyVal, CatalogPyError> {
        self.map_calls.set(self.map_calls.get() + 1);
        match self.mapinfo.and_then(|v| match v {
            PyVal::Dict(d) => d.get(cid),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => Ok(deep_copy(v)),
            _ => Ok(PyVal::Dict(PyDict::new())),
        }
    }
    fn models(&self, app_code: &PyVal) -> PyVal {
        self.models_calls.set(self.models_calls.get() + 1);
        let key = py_str(app_code);
        match self.models.and_then(|v| match v {
            PyVal::Dict(d) => d.get(&key),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => deep_copy(v),
            _ => PyVal::List(Vec::new()),
        }
    }
}

fn catalog_err_of(e: &CatalogPyError) -> PyVal {
    err_rec(&e.py_name, &e.message)
}

/// `--select-cases`：44 个纯选路用例；输出用 **dumpAscii**（ensure_ascii=True）。
pub fn select_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let world = match d.get("world") {
                Some(PyVal::Dict(w)) => w.clone(),
                _ => PyDict::new(),
            };
            let courses = world.get("courses").cloned().unwrap_or(PyVal::None);
            let agents_v = world.get("agents").cloned();
            let map_v = world.get("mapinfo").cloned();
            let models_v = world.get("models").cloned();
            let cat_ret = world.get("catalog_ret").cloned();
            let codes: Option<BTreeSet<String>> = match world.get("codes") {
                Some(PyVal::List(l)) => Some(l.iter().map(py_str).collect()),
                _ => None,
            };
            let now = world.get("now").and_then(num_f64).unwrap_or(0.0);

            let base = build_static_aliases();
            let cat_aliases: Option<PyVal> = match &cat_ret {
                Some(PyVal::Dict(cr)) => Some(
                    cr.get("aliases")
                        .cloned()
                        .unwrap_or(PyVal::Dict(PyDict::new())),
                ),
                _ => None,
            };
            let tbl = alias_table(&base, cat_aliases.as_ref());

            let io = SelIo {
                agents: agents_v.as_ref(),
                mapinfo: map_v.as_ref(),
                models: models_v.as_ref(),
                agent_calls: Cell::new(0),
                map_calls: Cell::new(0),
                models_calls: Cell::new(0),
            };

            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a0 = list.get(1).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "static_aliases" => PyVal::Dict(base.clone()),
                            "kg_models" => PyVal::List(kg_assistant_models()),
                            "alias_table" => PyVal::Dict(tbl.clone()),
                            "match_model_code" => PyVal::Str(
                                match_model_code(&a0, codes.as_ref())
                                    .map_err(|e| catalog_err_of(&e))?,
                            ),
                            "split_model" => {
                                let (c0, m0) = split_model(&a0, &tbl, codes.as_ref())
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(vec![PyVal::Str(c0), PyVal::Str(m0)])
                            }
                            "resolve" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::Dict(r)
                            }
                            "resolve_cached" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r1 = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let r2 = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let mut o = PyDict::new();
                                o.set("r1", PyVal::Dict(r1));
                                o.set("r2", PyVal::Dict(r2));
                                o.set(
                                    "agent_calls",
                                    PyVal::Num(PyNum::new(io.agent_calls.get().to_string())),
                                );
                                o.set(
                                    "map_calls",
                                    PyVal::Num(PyNum::new(io.map_calls.get().to_string())),
                                );
                                o.set(
                                    "models_calls",
                                    PyVal::Num(PyNum::new(io.models_calls.get().to_string())),
                                );
                                PyVal::Dict(o)
                            }
                            "catalog" => {
                                let sorted: Option<Vec<String>> =
                                    codes.as_ref().map(|s| s.iter().cloned().collect());
                                PyVal::Dict(catalog_assemble(&courses, sorted.as_deref(), now))
                            }
                            "upstream_model_codes" => {
                                let r = upstream_model_codes(&courses, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let mut sorted = r.out.clone();
                                sorted.sort();
                                let mut per = PyDict::new();
                                for (k, arr) in r.per.iter() {
                                    per.set(k.clone(), str_list(arr.clone()));
                                }
                                let mut o = PyDict::new();
                                o.set("out", str_list(sorted));
                                o.set("per", PyVal::Dict(per));
                                PyVal::Dict(o)
                            }
                            "upstream_models" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r = upstream_models(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(r)
                            }
                            _ => return Err(err_rec("Error", &format!("未知 op: {name}"))),
                        })
                    })();
                    match v {
                        Ok(val) => ops_out.push(val),
                        Err(e) => ops_out.push(e),
                    }
                }
            }
            let mut res = PyDict::new();
            res.set("ops", PyVal::List(ops_out));
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(dump_ascii(&PyVal::Dict(out)))
}

// ── --speed-cases ─────────────────────────────────────────────────────

struct SpIo {
    env: BTreeMap<String, String>,
    now_seq: Vec<f64>,
    r_seq: Vec<f64>,
    i_seq: Vec<f64>,
    i: Cell<usize>,
    j: Cell<usize>,
    k: Cell<usize>,
    randint_calls: RefCell<Vec<PyVal>>,
    random_calls: Cell<i64>,
}

fn pick_seq(seq: &[f64], idx: usize) -> f64 {
    if seq.is_empty() {
        return 0.0;
    }
    seq[idx.min(seq.len() - 1)]
}

impl SpeedIo for SpIo {
    fn now(&self) -> f64 {
        let v = pick_seq(&self.now_seq, self.i.get());
        self.i.set(self.i.get() + 1);
        v
    }
    fn random(&self) -> f64 {
        self.random_calls.set(self.random_calls.get() + 1);
        let v = pick_seq(&self.r_seq, self.j.get());
        self.j.set(self.j.get() + 1);
        v
    }
    fn randint(&self, lo: i64, hi: i64) -> i64 {
        self.randint_calls.borrow_mut().push(PyVal::List(vec![
            PyVal::Num(PyNum::new(lo.to_string())),
            PyVal::Num(PyNum::new(hi.to_string())),
        ]));
        let raw = pick_seq(&self.i_seq, self.k.get()) as i64;
        self.k.set(self.k.get() + 1);
        let m = hi - lo + 1;
        // TS: a + (((v % m) + m) % m)
        lo + (((raw % m) + m) % m)
    }
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

fn speed_err(e: &crate::catalog::speed::PyNamedError) -> PyVal {
    err_rec(&e.py_name, &e.message)
}

fn mk_speed(io: &SpIo, path: &str, ctor: &PyDict) -> SpeedRegistry {
    let num = |k: &str, d: f64| ctor.get(k).and_then(num_f64).unwrap_or(d);
    SpeedRegistry::new(
        io,
        &RealSpeedFs,
        Some(path),
        num("min_samples", 3.0) as i64,
        num("explore", 0.15),
        num("success_floor", 0.8),
        num("tool_floor", 0.0),
    )
}

/// `--speed-cases`：与 TS `runSpeedCase` 同序；输出用 pyDumps（NaN/Infinity 字面量）。
pub fn speed_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fs = RealSpeedFs;
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let dir = format!("{tmp}/{id}");
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).map_err(|e| CliError::Io(e.to_string()))?;
            if let Some(PyVal::Dict(disk)) = d.get("disk") {
                for (name, text) in disk.iter() {
                    let fp = format!("{dir}/{name}");
                    if let Some(parent) = std::path::Path::new(&fp).parent() {
                        std::fs::create_dir_all(parent).map_err(|e| CliError::Io(e.to_string()))?;
                    }
                    std::fs::write(&fp, py_str(text)).map_err(|e| CliError::Io(e.to_string()))?;
                }
            }
            let ctor = match d.get("ctor") {
                Some(PyVal::Dict(v)) => v.clone(),
                _ => PyDict::new(),
            };
            let rel = get_str(&ctor, "path").unwrap_or_default();
            let path = format!(
                "{dir}/{}",
                if rel.is_empty() {
                    "speed.json".to_owned()
                } else {
                    rel
                }
            );
            let mut env = str_map(d.get("env"));
            // ⚠️ TS 把 process.env.HOME 指到用例目录（default_path 用 homedir()）
            env.insert("HOME".to_owned(), dir.clone());
            let seq_of = |k: &str| -> Vec<f64> {
                match d.get(k) {
                    Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
                    _ => Vec::new(),
                }
            };
            let io = SpIo {
                env: env.clone(),
                now_seq: seq_of("now_seq"),
                r_seq: seq_of("random_seq"),
                i_seq: seq_of("randint_seq"),
                i: Cell::new(0),
                j: Cell::new(0),
                k: Cell::new(0),
                randint_calls: RefCell::new(Vec::new()),
                random_calls: Cell::new(0),
            };

            let mut reg = mk_speed(&io, &path, &ctor);
            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a: Vec<PyVal> = list.iter().skip(1).cloned().collect();
                    let get = |i: usize| a.get(i).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "bucket_of" => PyVal::Num(PyNum::new(bucket_of(&get(0)).to_string())),
                            "bucket_label" => PyVal::Str(bucket_label(&get(0))),
                            "enabled" => PyVal::Bool(enabled(&env)),
                            "default_path" => PyVal::Str(default_path(&env)),
                            "record" => {
                                reg.record(&io, &fs, &get(0), &get(1), &get(2), &get(3), &get(4))
                                    .map_err(|e| speed_err(&e))?;
                                PyVal::None
                            }
                            "rank" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let r = reg
                                    .rank(&codes, &stat, Some(&prompt))
                                    .map_err(|e| speed_err(&e))?;
                                str_list(r)
                            }
                            "pick" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let tf = get(3);
                                let r = reg
                                    .pick(&io, &codes, &stat, Some(&prompt), Some(&tf))
                                    .map_err(|e| speed_err(&e))?;
                                PyVal::Str(r)
                            }
                            "pick_module" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let tf = get(3);
                                let r = pick_with(
                                    &io,
                                    &mut reg,
                                    &env,
                                    &codes,
                                    &stat,
                                    Some(&prompt),
                                    Some(&tf),
                                )
                                .map_err(|e| speed_err(&e))?;
                                PyVal::Str(r)
                            }
                            "snapshot" => PyVal::Dict(reg.snapshot()),
                            "bucket_stats" => PyVal::Dict(reg.bucket_stats()),
                            "reload" => {
                                reg = mk_speed(&io, &path, &ctor);
                                PyVal::None
                            }
                            "write_disk" => {
                                let _ = fs.write(&path, &py_str(&get(0)));
                                PyVal::None
                            }
                            _ => return Err(err_rec("Error", &format!("未知 op: {name}"))),
                        })
                    })();
                    match v {
                        Ok(val) => ops_out.push(val),
                        Err(e) => ops_out.push(e),
                    }
                }
            }
            let mut res = PyDict::new();
            res.set("ops", PyVal::List(ops_out));
            res.set(
                "randint_calls",
                PyVal::List(io.randint_calls.borrow().clone()),
            );
            res.set(
                "random_calls",
                PyVal::Num(PyNum::new(io.random_calls.get().to_string())),
            );
            let exists = fs.exists(&path);
            res.set("file_exists", PyVal::Bool(exists));
            res.set(
                "file_text",
                if exists {
                    PyVal::Str(fs.read(&path).unwrap_or_default())
                } else {
                    PyVal::None
                },
            );
            res.set("tmp_left", PyVal::Bool(fs.exists(&format!("{path}.tmp"))));
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

fn as_list(v: &PyVal) -> Vec<PyVal> {
    match v {
        PyVal::List(l) => l.clone(),
        _ => Vec::new(),
    }
}

// ── --log-cases ───────────────────────────────────────────────────────

fn log_env(fx: &PyDict, d: &PyDict, dir: &str) -> LogEnv {
    let mut out: LogEnv = HashMap::new();
    if let Some(PyVal::Dict(base)) = fx.get("base_env") {
        for (k, v) in base.iter() {
            out.insert(k.clone(), py_str(v));
        }
    }
    if let Some(PyVal::Dict(own)) = d.get("env") {
        for (k, v) in own.iter() {
            out.insert(k.clone(), py_str(v));
        }
    }
    out.into_iter()
        .map(|(k, v)| (k, v.replace("__DIR__", dir)))
        .collect()
}

fn read_hex_if_exists(p: &str) -> PyVal {
    match std::fs::read(p) {
        Ok(b) => PyVal::Str(hex_of(&b)),
        Err(_) => PyVal::None,
    }
}

fn log_err(e: PyError) -> String {
    format!("{}: {}", e.py_name, e.msg)
}

fn apply_cap(c: Option<&PyVal>) {
    match c {
        None | Some(PyVal::None) => reset_reasoning_cap_provider(),
        Some(v) => {
            let n = num_f64(v).unwrap_or(0.0);
            set_reasoning_cap_provider(Box::new(move || n));
        }
    }
}

/// `--log-cases`：54 个日志用例（真文件系统写在固定 tmp 下）。
pub fn log_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = get_str(d, "kind").unwrap_or_default();
            let dir = format!("{tmp}/{id}");
            let now = d.get("now").and_then(num_f64).unwrap_or(1_700_000_000.0);
            let env = log_env(&fx, d, &dir);
            let hms = py_strftime_hms(now, 0);

            let rec: Result<PyVal, String> = (|| -> Result<PyVal, String> {
                let mut r = PyDict::new();
                match kind.as_str() {
                    "default_path" => {
                        r.set("path", PyVal::Str(log_default_path(&env)));
                    }
                    "content_enabled" => {
                        r.set("value", PyVal::Bool(content_enabled(&env)));
                    }
                    "full_enabled" => {
                        r.set("value", PyVal::Bool(full_enabled(&env)));
                    }
                    "incoming_path" => {
                        r.set("path", PyVal::Str(incoming_path(&env)));
                    }
                    "scale" => {
                        let v = must_load(d.get("value_json")).map_err(fail_str)?;
                        r.set("text", PyVal::Str(py_scale(&v).map_err(log_err)?));
                    }
                    "shape" => {
                        let v = must_load(d.get("value_json")).map_err(fail_str)?;
                        r.set("text", PyVal::Str(shape(&v)));
                    }
                    "human" => {
                        apply_cap(d.get("cap"));
                        let rec_v = must_load(d.get("rec_json")).map_err(fail_str)?;
                        let PyVal::Dict(rec_d) = rec_v else {
                            return Err("Error: rec 必须是 dict".to_owned());
                        };
                        let mut capfn = || reasoning_cap();
                        r.set(
                            "line",
                            PyVal::Str(human(&rec_d, &hms, &mut capfn).map_err(log_err)?),
                        );
                    }
                    "rotate" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        if let Some(PyVal::Dict(files)) = d.get("files") {
                            for (name, content) in files.iter() {
                                std::fs::write(format!("{dir}/{name}"), py_str(content))
                                    .map_err(|e| e.to_string())?;
                            }
                        }
                        let target = get_str(d, "target").unwrap_or_default();
                        let max_bytes = d.get("max_bytes").and_then(num_f64).unwrap_or(0.0);
                        let keep = d.get("keep").and_then(num_f64).unwrap_or(0.0);
                        rotate(&format!("{dir}/{target}"), max_bytes as u64, keep as u32);
                        let mut names: Vec<String> = std::fs::read_dir(&dir)
                            .map_err(|e| e.to_string())?
                            .filter_map(|e| e.ok())
                            .map(|e| e.file_name().to_string_lossy().into_owned())
                            .collect();
                        names.sort();
                        let mut listing = PyDict::new();
                        for n in names {
                            let size = std::fs::metadata(format!("{dir}/{n}"))
                                .map(|m| m.len())
                                .unwrap_or(0);
                            listing.set(n, PyVal::Num(PyNum::new(size.to_string())));
                        }
                        r.set("listing", PyVal::Dict(listing));
                    }
                    "event" | "request" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        apply_cap(d.get("cap"));
                        let fields = match d.get("fields_json") {
                            Some(v) if !matches!(v, PyVal::None) => {
                                let parsed = must_load(Some(v)).map_err(fail_str)?;
                                match parsed {
                                    PyVal::Dict(x) => Some(x),
                                    _ => return Err("Error: fields 必须是 dict".to_owned()),
                                }
                            }
                            _ => None,
                        };
                        let mut lines: Vec<String> = Vec::new();
                        let ctx = LogCtx {
                            env: &env,
                            now,
                            hms: &hms,
                        };
                        {
                            let mut sink = |l: &str| lines.push(l.to_owned());
                            let res = if kind == "request" {
                                request(&ctx, fields.as_ref(), Some(&mut sink))
                            } else {
                                event(
                                    &ctx,
                                    &get_str(d, "name").unwrap_or_default(),
                                    fields.as_ref(),
                                    Some(&mut sink),
                                )
                            };
                            res.map_err(log_err)?;
                        }
                        let p = log_default_path(&env);
                        r.set("stdout", str_list(lines));
                        r.set(
                            "file_hex",
                            if p.is_empty() {
                                PyVal::None
                            } else {
                                read_hex_if_exists(&p)
                            },
                        );
                    }
                    "summarize" => {
                        let body = must_load(d.get("body_json")).map_err(fail_str)?;
                        let dumped = summarize_body(&body, &env);
                        r.set(
                            "dumped",
                            PyVal::Str(py_dumps(&PyVal::Dict(dumped)).unwrap_or_default()),
                        );
                    }
                    "incoming" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        let extra = match d.get("extra_json") {
                            Some(v) if !matches!(v, PyVal::None) => {
                                let parsed = must_load(Some(v)).map_err(fail_str)?;
                                match parsed {
                                    PyVal::Dict(x) => Some(x),
                                    _ => return Err("Error: extra 必须是 dict".to_owned()),
                                }
                            }
                            _ => None,
                        };
                        let body = must_load(d.get("body_json")).map_err(fail_str)?;
                        let ctx = LogCtx {
                            env: &env,
                            now,
                            hms: &hms,
                        };
                        incoming(&ctx, Some(&body), extra.as_ref());
                        r.set(
                            "in_hex",
                            read_hex_if_exists(&format!("{dir}/requests_in.jsonl")),
                        );
                        r.set(
                            "full_hex",
                            read_hex_if_exists(&format!("{dir}/requests_full.jsonl")),
                        );
                    }
                    _ => return Err(format!("Error: 未知用例 kind: {kind}")),
                }
                Ok(PyVal::Dict(r))
            })();
            reset_reasoning_cap_provider();
            match rec {
                Ok(v) => out.set(id, v),
                Err(msg) => {
                    let mut r = PyDict::new();
                    r.set("error", PyVal::Str(msg));
                    out.set(id, PyVal::Dict(r));
                }
            }
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --runtime-cases ───────────────────────────────────────────────────

struct RtCfg {
    mode: String,
    value: PyVal,
    cfg: ConfigLike,
}

impl GatewayCfg for RtCfg {
    fn timeout_for(&self, prompt_chars: &PyVal) -> PyVal {
        if self.mode == "ret" {
            return self.value.clone();
        }
        if self.mode == "raise" {
            // TS 抛 ⇒ gateway_timeout_for 里 int() 失败 ⇒ 120
            return PyVal::Dict(PyDict::new());
        }
        // TS：cfg.timeoutFor 抛 ⇒ gateway_timeout_for 的 except 兜成 120
        cfg_timeout_for(&self.cfg, prompt_chars).unwrap_or_else(|_| PyVal::Dict(PyDict::new()))
    }
    fn timeout_long_chars(&self) -> PyVal {
        self.cfg.timeout_long_chars.clone()
    }
}

struct RtFsIo;

impl TraceIo for RtFsIo {
    fn makedirs(&self, d: &str) -> Result<(), String> {
        if let Ok(m) = std::fs::metadata(d) {
            if m.is_dir() {
                return Ok(());
            }
            return Err(format!("FileExistsError: [Errno 17] File exists: '{d}'"));
        }
        std::fs::create_dir_all(d).map_err(|e| e.to_string())
    }
    fn exists(&self, p: &str) -> Result<bool, String> {
        Ok(std::path::Path::new(p).exists())
    }
    fn getsize(&self, p: &str) -> Result<i64, String> {
        std::fs::metadata(p)
            .map(|m| m.len() as i64)
            .map_err(|e| e.to_string())
    }
    fn replace(&self, a: &str, b: &str) -> Result<(), String> {
        std::fs::rename(a, b).map_err(|e| e.to_string())
    }
    fn append_utf8(&self, p: &str, t: &str) -> Result<(), String> {
        use std::io::Write;
        if let Some(parent) = std::path::Path::new(p).parent()
            && !parent.as_os_str().is_empty()
        {
            let _ = std::fs::create_dir_all(parent);
        }
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(p)
            .map_err(|e| e.to_string())?;
        f.write_all(t.as_bytes()).map_err(|e| e.to_string())
    }
}

fn rt_list_dir(root: &str) -> PyDict {
    let mut out = PyDict::new();
    let Ok(rd) = std::fs::read_dir(root) else {
        return out;
    };
    let mut names: Vec<String> = rd
        .filter_map(|e| e.ok())
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    for n in names {
        let f = format!("{root}/{n}");
        let Ok(md) = std::fs::metadata(&f) else {
            continue;
        };
        if md.is_dir() {
            out.set(n, PyVal::Str("!DIR".to_owned()));
            continue;
        }
        let text = std::fs::read(&f)
            .map(|b| py_decode_utf8_replace(&b))
            .unwrap_or_else(|_| "!UNREADABLE".to_owned());
        out.set(n, PyVal::Str(text));
    }
    out
}

fn rt_num(v: &PyVal) -> f64 {
    match v {
        PyVal::Num(n) => n.raw.parse::<f64>().unwrap_or(0.0),
        PyVal::Bool(b) => {
            if *b {
                1.0
            } else {
                0.0
            }
        }
        PyVal::None => 0.0,
        other => py_str(other).parse::<f64>().unwrap_or(0.0),
    }
}

fn num_out(v: f64) -> PyVal {
    if v.is_finite() && v.fract() == 0.0 && v.abs() < 9e15 {
        PyVal::Num(PyNum::new((v as i64).to_string()))
    } else {
        PyVal::Num(PyNum::new(crate::protocol::pyjson::py_float_repr(v)))
    }
}

/// `--runtime-cases`：83 个运行时用例（真文件系统写在固定 tmp 下）。
pub fn runtime_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fsio = RtFsIo;
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let cid = id.clone();
            let world = match d.get("world") {
                Some(PyVal::Dict(w)) => w.clone(),
                _ => PyDict::new(),
            };
            let case_root = format!("{tmp}/{cid}");
            // cfg
            let cfg_d = match world.get("cfg") {
                Some(PyVal::Dict(v)) => v.clone(),
                _ => PyDict::new(),
            };
            let cfg = RtCfg {
                mode: get_str(&cfg_d, "mode").unwrap_or_default(),
                value: cfg_d.get("value").cloned().unwrap_or(PyVal::None),
                cfg: ConfigLike {
                    timeout: cfg_d.get("timeout").cloned().unwrap_or(PyVal::None),
                    timeout_long: cfg_d.get("timeout_long").cloned().unwrap_or(PyVal::None),
                    timeout_long_chars: cfg_d
                        .get("timeout_long_chars")
                        .cloned()
                        .unwrap_or(PyVal::None),
                },
            };
            let mut box_ = if get_str(&world, "tls_init").as_deref() == Some("empty") {
                TlsBox {
                    tls: Some(Tls::default()),
                }
            } else {
                new_tls_box()
            };
            let setter = get_str(&world, "up_setter").unwrap_or_default();
            let calls: Rc<RefCell<Vec<PyVal>>> = Rc::new(RefCell::new(Vec::new()));
            let mut br: BreakerState = new_breaker();
            // trace 规格
            let tr = match world.get("trace") {
                Some(PyVal::Dict(t)) => t.clone(),
                _ => PyDict::new(),
            };
            let tr_dir = get_str(&tr, "dir").unwrap_or_default();
            let tr_root = format!("{case_root}/{tr_dir}");
            let max_bytes = tr
                .get("max_bytes")
                .and_then(num_f64)
                .unwrap_or(268_435_456.0);
            let seeded = Cell::new(false);
            let seed = || {
                if seeded.get() {
                    return;
                }
                seeded.set(true);
                let _ = std::fs::remove_dir_all(&case_root);
                let _ = std::fs::create_dir_all(&case_root);
                if matches!(tr.get("dir_is_file"), Some(v) if py_truthy(v)) {
                    let _ = std::fs::write(&tr_root, "我是个文件，不是目录");
                    return;
                }
                let sd = match tr.get("seed_dirs") {
                    Some(PyVal::List(l)) => l.clone(),
                    _ => Vec::new(),
                };
                let sf = match tr.get("seed") {
                    Some(PyVal::Dict(m)) => Some(m.clone()),
                    _ => None,
                };
                let has_files = sf
                    .as_ref()
                    .map(|m| m.keys().next().is_some())
                    .unwrap_or(false);
                if sd.is_empty() && !has_files {
                    return;
                }
                let _ = std::fs::create_dir_all(&tr_root);
                for n in sd {
                    let _ = std::fs::create_dir_all(format!("{tr_root}/{}", py_str(&n)));
                }
                if let Some(m) = sf {
                    for (k, v) in m.iter() {
                        let _ = std::fs::write(format!("{tr_root}/{k}"), py_str(v));
                    }
                }
            };

            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a: Vec<PyVal> = list.iter().skip(1).cloned().collect();
                    let get = |i: usize| a.get(i).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "breaker_fail" => {
                                let args = as_list(&get(0));
                                breaker_fail(
                                    &mut br,
                                    args.get(2).map(rt_num).unwrap_or(0.0),
                                    args.first().unwrap_or(&PyVal::None),
                                    args.get(1).unwrap_or(&PyVal::None),
                                );
                                PyVal::None
                            }
                            "breaker_open" => PyVal::Bool(breaker_open(&br, rt_num(&get(0)))),
                            "breaker_ok" => {
                                breaker_ok(&mut br);
                                PyVal::None
                            }
                            "breaker_error" => {
                                let mut r = PyDict::new();
                                r.set("cls", PyVal::Str("RuntimeError".to_owned()));
                                r.set("msg", PyVal::Str(breaker_error_msg(&br)));
                                PyVal::Dict(r)
                            }
                            "breaker_state" => {
                                let mut r = PyDict::new();
                                r.set("fails", num_out(br.up_fails as f64));
                                r.set("timeouts", num_out(br.up_timeouts as f64));
                                r.set(
                                    "fail_at",
                                    PyVal::Num(PyNum::new(crate::protocol::pyjson::py_float_repr(
                                        br.up_fail_at,
                                    ))),
                                );
                                PyVal::Dict(r)
                            }
                            "timeout_for" => gateway_timeout_for(&cfg, &get(0)),
                            "cfg_timeout_for" => match cfg.mode.as_str() {
                                "ret" => cfg.value.clone(),
                                "raise" => {
                                    return Err(err_rec("RuntimeError", "cfg 炸了"));
                                }
                                _ => cfg_timeout_for(&cfg.cfg, &get(0))
                                    .map_err(|e| catalog_err_of(&e))?,
                            },
                            "long_ctx" => PyVal::Bool(long_ctx(&cfg, &get(0))),
                            "trace_max_bytes" => {
                                let raw = match get(0) {
                                    PyVal::None => None,
                                    v => Some(py_str(&v)),
                                };
                                PyVal::Num(PyNum::new(
                                    trace_max_bytes(raw.as_deref())
                                        .map_err(|e| catalog_err_of(&e))?
                                        .to_string(),
                                ))
                            }
                            "set_clean_time" => {
                                set_clean_time(&mut box_, &get(0));
                                PyVal::None
                            }
                            "take_clean_time" => take_clean_time(&mut box_),
                            "forward_clean_time" => {
                                calls.borrow_mut().clear();
                                if setter == "ok" {
                                    let calls2 = calls.clone();
                                    forward_clean_time(
                                        Some(move |v: &PyVal| calls2.borrow_mut().push(v.clone())),
                                        &get(0),
                                    );
                                } else {
                                    forward_clean_time(None::<fn(&PyVal)>, &get(0));
                                }
                                PyVal::List(calls.borrow().clone())
                            }
                            "reset_stream_events" => {
                                reset_stream_events(&mut box_);
                                PyVal::None
                            }
                            "note_stream_event" => {
                                let args = as_list(&get(0));
                                note_stream_event(
                                    &mut box_,
                                    args.first().unwrap_or(&PyVal::None),
                                    args.get(1).unwrap_or(&PyVal::None),
                                )
                                .map_err(|e| catalog_err_of(&e))?;
                                PyVal::None
                            }
                            "take_stream_events" => PyVal::List(take_stream_events(&mut box_)),
                            "trace" => {
                                let args = as_list(&get(0));
                                seed();
                                let opts = TraceOpts {
                                    trace_dir: PyVal::Str(if tr_dir.is_empty() {
                                        String::new()
                                    } else {
                                        tr_root.clone()
                                    }),
                                    now: args.get(2).map(rt_num).unwrap_or(0.0),
                                    kind: args.first().cloned().unwrap_or(PyVal::None),
                                    text: args.get(1).cloned().unwrap_or(PyVal::None),
                                    extra: if args.len() > 3 {
                                        args[3].clone()
                                    } else {
                                        PyVal::None
                                    },
                                    max_bytes,
                                };
                                trace_write(&fsio, &opts);
                                PyVal::Dict(rt_list_dir(&tr_root))
                            }
                            _ => return Err(err_rec("Error", &format!("未知 op: {name}"))),
                        })
                    })();
                    match v {
                        Ok(val) => ops_out.push(val),
                        Err(e) => ops_out.push(e),
                    }
                }
            }
            let mut res = PyDict::new();
            res.set("ops", PyVal::List(ops_out));
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(dump_ascii(&PyVal::Dict(out)))
}

// ── --catalog-cases ───────────────────────────────────────────────────

fn b64_decode(s: &str) -> Vec<u8> {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::new();
    let mut buf = 0u32;
    let mut bits = 0u32;
    for b in s.bytes() {
        if b == b'=' {
            break;
        }
        let Some(v) = T.iter().position(|&c| c == b) else {
            continue;
        };
        buf = (buf << 6) | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
            buf &= (1 << bits) - 1;
        }
    }
    out
}

struct CatVfsIo<'a> {
    vfs: &'a RefCell<HashMap<String, (f64, Vec<u8>)>>,
}

impl CatalogIo for CatVfsIo<'_> {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        match self.vfs.borrow().get(path) {
            Some((m, _)) => Ok(*m),
            None => Err(format!("OSError: No such file or directory: {path}")),
        }
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        let vfs = self.vfs.borrow();
        let Some((_, bytes)) = vfs.get(path) else {
            return Err(format!("OSError: No such file or directory: {path}"));
        };
        crate::catalog::decode_utf8_strict(bytes)
            .map_err(|_| "TypeError: The encoded data was not valid for encoding utf-8".to_owned())
    }
}

struct CatRealIo;

impl CatalogIo for CatRealIo {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        let m = std::fs::metadata(path).map_err(|e| format!("OSError: {e}"))?;
        let t = m
            .modified()
            .map_err(|e| format!("OSError: {e}"))?
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        Ok(t)
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        let bytes = std::fs::read(path).map_err(|e| format!("OSError: {e}"))?;
        crate::catalog::decode_utf8_strict(&bytes)
            .map_err(|_| "TypeError: The encoded data was not valid for encoding utf-8".to_owned())
    }
}

fn tier_cache_dump(cache: &CatTierCache) -> PyDict {
    let mut d = PyDict::new();
    d.set(
        "mtime",
        PyVal::Num(PyNum::new(crate::protocol::pyjson::py_float_repr(
            cache.mtime,
        ))),
    );
    d.set(
        "smart",
        match &cache.smart {
            Some(v) => str_list(v.clone()),
            None => PyVal::None,
        },
    );
    d.set(
        "fast",
        match &cache.fast {
            Some(v) => str_list(v.clone()),
            None => PyVal::None,
        },
    );
    d
}

fn expand_units(v: &PyVal, units: &[PyVal]) -> PyVal {
    let PyVal::Str(s) = v else {
        return v.clone();
    };
    // `$uN`（字面反斜杠 + u + 数字）
    let Some(rest) = s.strip_prefix("\\u") else {
        return v.clone();
    };
    let Ok(idx) = rest.parse::<usize>() else {
        return v.clone();
    };
    let Some(PyVal::List(cps)) = units.get(idx) else {
        return v.clone();
    };
    let mut out = String::new();
    for cp in cps {
        if let Some(c) = num_f64(cp).and_then(|n| char::from_u32(n as u32)) {
            out.push(c);
        }
    }
    PyVal::Str(out)
}

/// `--catalog-cases`：72 个目录/档位用例（输出 dumpAscii 文本）。
pub fn catalog_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            // env
            let mut env: BTreeMap<String, String> = BTreeMap::new();
            if let Some(PyVal::Dict(e)) = d.get("env") {
                for (k, v) in e.iter() {
                    env.insert(k.clone(), py_str(v).replace("$TMP", tmp));
                }
            }
            let mut menv = crate::config::MapEnv::new();
            for (k, v) in &env {
                menv = menv.with(k, v);
            }
            // vfs
            let vfs_cell: RefCell<HashMap<String, (f64, Vec<u8>)>> = RefCell::new(HashMap::new());
            let vfs = &vfs_cell;
            if let Some(PyVal::Dict(v)) = d.get("vfs") {
                for (path, ent) in v.iter() {
                    let PyVal::Dict(e) = ent else { continue };
                    let mtime = e.get("mtime").and_then(num_f64).unwrap_or(0.0);
                    let bytes = match e.get("b64") {
                        Some(PyVal::Str(b)) => b64_decode(b),
                        _ => py_str(e.get("text").unwrap_or(&PyVal::None)).into_bytes(),
                    };
                    vfs.borrow_mut().insert(path.clone(), (mtime, bytes));
                }
            }
            let io = CatVfsIo { vfs };
            let units: Vec<PyVal> = match d.get("units") {
                Some(PyVal::List(l)) => l.clone(),
                _ => Vec::new(),
            };
            let mut cache = new_tier_cache();
            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a: Vec<PyVal> = list
                        .iter()
                        .skip(1)
                        .map(|x| expand_units(x, &units))
                        .collect();
                    let get = |i: usize| a.get(i).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "gb_code" => match gb_code_str(&py_str(&get(0))) {
                                Some(code) => num_out(code as f64),
                                None => PyVal::None,
                            },
                            "gb_table_dump" => PyVal::List(
                                gb_table_dump()
                                    .into_iter()
                                    .map(|(ch, code)| {
                                        PyVal::List(vec![
                                            PyVal::Str(ch.to_string()),
                                            num_out(code as f64),
                                        ])
                                    })
                                    .collect(),
                            ),
                            "gb_scan" => {
                                let from = num_f64(&get(0)).unwrap_or(0.0) as i64;
                                let to = num_f64(&get(1)).unwrap_or(0.0) as i64;
                                let mut rows: Vec<PyVal> = Vec::new();
                                for cp in from..to {
                                    let Some(ch) = char::from_u32(cp as u32) else {
                                        continue;
                                    };
                                    if let Some(code) = crate::catalog::gb_code(ch) {
                                        rows.push(PyVal::List(vec![
                                            num_out(cp as f64),
                                            num_out(code as f64),
                                        ]));
                                    }
                                }
                                PyVal::List(rows)
                            }
                            "pinyin_initial" => {
                                // ⚠️ TS 对 **ASCII 整串**做 upper（"ab" ⇒ "AB"）；
                                //    非 ASCII 只有单字能查表（多字 ⇒ gbCode 返回 null ⇒ ""）
                                let s = py_str(&get(0));
                                let r = if s.is_ascii() {
                                    if !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric())
                                    {
                                        s.to_ascii_uppercase()
                                    } else {
                                        String::new()
                                    }
                                } else if s.chars().count() == 1 {
                                    s.chars().next().map(pinyin_initial).unwrap_or_default()
                                } else {
                                    String::new()
                                };
                                PyVal::Str(r)
                            }
                            "bool_of_num" => {
                                // ⚠️ JS/TS：number 的 truthy 是 `v !== 0` ⇒ NaN **是** true
                                let n = py_str(&get(0)).parse::<f64>().unwrap_or(f64::NAN);
                                PyVal::Bool(n != 0.0)
                            }
                            "pinyin_initials" => PyVal::Str(pinyin_initials(&py_str(&get(0)))),
                            "strip_term" => PyVal::Str(strip_term(&get(0))),
                            "course_stable_key" => PyVal::Str(course_stable_key(&get(0))),
                            "course_items" => PyVal::List(
                                course_items(&get(0))
                                    .map_err(|e| catalog_err_of(&e))?
                                    .into_iter()
                                    .map(|it| {
                                        PyVal::List(vec![
                                            PyVal::Str(it.key),
                                            PyVal::Str(it.name),
                                            PyVal::Str(it.cid),
                                        ])
                                    })
                                    .collect(),
                            ),
                            "build_course_aliases" => PyVal::Dict(
                                build_course_aliases(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "build_course_index" => PyVal::Dict(
                                build_course_index(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "split_model_code" => {
                                let (a0, a1, a2) = split_model_code(&get(0));
                                PyVal::List(vec![PyVal::Str(a0), PyVal::Str(a1), PyVal::Str(a2)])
                            }
                            "build_model_aliases" => PyVal::Dict(
                                build_model_aliases(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "build_combined_aliases" => PyVal::Dict(
                                build_combined_aliases(&get(0), &get(1))
                                    .map_err(|e| catalog_err_of(&e))?,
                            ),
                            "tier_file_path" => PyVal::Str(tier_file_path(&menv)),
                            "load_tiers" => {
                                let (s, f) = load_tiers(&mut cache, &menv, &io);
                                PyVal::List(vec![str_list(s), str_list(f)])
                            }
                            "model_tier" => PyVal::Str(model_tier(&get(0), &mut cache, &menv, &io)),
                            "split_by_tier" => {
                                let (s, f) = split_by_tier(&get(0), &mut cache, &menv, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(vec![PyVal::List(s), PyVal::List(f)])
                            }
                            "pick_model" => {
                                let p = get(1);
                                let pri = if matches!(p, PyVal::None) {
                                    None
                                } else {
                                    Some(&p)
                                };
                                pick_model(&get(0), pri).map_err(|e| catalog_err_of(&e))?
                            }
                            "pick_flagship" => {
                                pick_flagship(&get(0)).map_err(|e| catalog_err_of(&e))?
                            }
                            "py_isdigit" => PyVal::Bool(py_is_digit(&py_str(&get(0)))),
                            "vfs_set" => {
                                let p = py_str(&get(0));
                                let m = num_f64(&get(1)).unwrap_or(0.0);
                                let bytes = py_str(&get(2)).into_bytes();
                                vfs.borrow_mut().insert(p, (m, bytes));
                                PyVal::None
                            }
                            "vfs_del" => {
                                vfs.borrow_mut().remove(&py_str(&get(0)));
                                PyVal::None
                            }
                            "reset_tier_cache" => {
                                cache = new_tier_cache();
                                PyVal::None
                            }
                            "real_load_tiers" => {
                                let (s, f) = load_tiers(&mut cache, &menv, &CatRealIo);
                                PyVal::List(vec![str_list(s), str_list(f)])
                            }
                            "real_tier_cache" => PyVal::Dict(tier_cache_dump(&cache)),
                            "tier_cache" => PyVal::Dict(tier_cache_dump(&cache)),
                            _ => return Err(err_rec("Error", &format!("未知 op: {name}"))),
                        })
                    })();
                    match v {
                        Ok(val) => ops_out.push(val),
                        Err(e) => ops_out.push(e),
                    }
                }
            }
            let mut res = PyDict::new();
            res.set("ops", PyVal::List(ops_out));
            res.set("tier_cache", PyVal::Dict(tier_cache_dump(&cache)));
            res.set(
                "tier_swallowed",
                PyVal::Num(PyNum::new(cache.swallowed.to_string())),
            );
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(dump_ascii(&PyVal::Dict(out)))
}

fn opt_str(v: Option<&PyVal>) -> Option<String> {
    match v {
        Some(PyVal::Str(s)) => Some(s.clone()),
        _ => None,
    }
}

/// `--tokens-cases`：`{cases:[{id,kind,...}]}` ⇒ `{id:{value|dumped|error}}`。
pub fn tokens_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = opt_str(d.get("kind")).unwrap_or_default();
            let mut rec = PyDict::new();
            match kind.as_str() {
                "estimate" => {
                    let t = opt_str(d.get("text"));
                    rec.set(
                        "value",
                        PyVal::Num(PyNum::new(estimate_tokens(t.as_deref()).to_string())),
                    );
                }
                "estimate_of" => {
                    let parts: Vec<Option<String>> = match d.get("parts") {
                        Some(PyVal::List(l)) => l.iter().map(|v| opt_str(Some(v))).collect(),
                        _ => Vec::new(),
                    };
                    let refs: Vec<Option<&str>> = parts.iter().map(|p| p.as_deref()).collect();
                    rec.set(
                        "value",
                        PyVal::Num(PyNum::new(estimate_tokens_of(&refs).to_string())),
                    );
                }
                "usage_for" => {
                    let p = opt_str(d.get("prompt"));
                    let comp = opt_str(d.get("completion"));
                    let dumped = py_dumps(&PyVal::Dict(usage_for(p.as_deref(), comp.as_deref())))
                        .map_err(|e| CliError::Build(format!("{e:?}")))?;
                    rec.set("dumped", PyVal::Str(dumped));
                }
                _ => {
                    rec.set("error", PyVal::Str(format!("Error: 未知用例 kind: {kind}")));
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── 子命令驱动（纯函数：输入 JSON 文本 → stdout 文本）──────────────────

/// `--batch`：`{allowed, items:[{id,file}], files:{file:text}}` ⇒ `{id: runOne}`。
pub fn batch(index_json: &str, files: &BTreeMap<String, String>) -> Result<String, CliError> {
    let parsed = py_loads(index_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(idx) = parsed else {
        return Err(CliError::Build("index 不是 dict".to_owned()));
    };
    let allowed: Vec<String> = match idx.get("allowed") {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(items)) = idx.get("items") {
        for it in items {
            let PyVal::Dict(d) = it else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let Some(PyVal::Str(file)) = d.get("file") else {
                continue;
            };
            let Some(text) = files.get(file) else {
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错，不静默跳过
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            out.set(id, PyVal::Dict(run_one(&read_text(text), &allowed)));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

/// `--parse`：单条、默认工具白名单。
pub fn parse_file(text: &str) -> String {
    let allowed: Vec<String> = CLI_DEFAULT_ALLOWED
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    py_dumps(&PyVal::Dict(run_one(&read_text(text), &allowed))).unwrap_or_default()
}

/// `--env-facts`：`{cases:[{id,facts,extra}]}` ⇒ `{id:{text}}`。
pub fn env_facts(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let facts: Vec<(String, String)> = match d.get("facts") {
                Some(PyVal::Dict(f)) => py_dict_to_str_map(f).into_iter().collect(),
                _ => Vec::new(),
            };
            let extra = match d.get("extra") {
                Some(PyVal::Str(s)) => s.clone(),
                _ => String::new(),
            };
            let mut rec = PyDict::new();
            rec.set("text", PyVal::Str(format_env_facts(&facts, &extra)));
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

/// `--upstream-batch`：`{items:[{id,file}], files}` + env 参数 ⇒ `{id: requestShape}`。
#[allow(clippy::too_many_arguments)]
pub fn upstream_batch(
    env: &dyn Env,
    index_json: &str,
    files: &BTreeMap<String, String>,
    app_code: &str,
    model: &str,
    clean_time: &str,
    now: i64,
    rand_full: &str,
) -> Result<String, CliError> {
    let parsed = py_loads(index_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(idx) = parsed else {
        return Err(CliError::Build("index 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(items)) = idx.get("items") {
        for it in items {
            let PyVal::Dict(d) = it else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let Some(PyVal::Str(file)) = d.get("file") else {
                continue;
            };
            let Some(text) = files.get(file) else {
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错，不静默跳过
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            let parsed_rec =
                py_loads(&read_text(text)).map_err(|e| CliError::Build(format!("{e:?}")))?;
            let PyVal::Dict(rec) = parsed_rec else {
                return Err(CliError::Build("语料不是 dict".to_owned()));
            };
            let question = match rec.get("want") {
                Some(PyVal::Str(s)) => s.clone(),
                Some(v) => py_str(v),
                None => String::new(),
            };
            let shape = request_shape(
                env, app_code, &question, model, clean_time, now, rand_full, None, CHAT_PATH,
            )?;
            out.set(id, PyVal::Dict(shape));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}
