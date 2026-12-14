//! cli —— 对拍入口的纯函数层（TS `src/cli.ts` 的**第一刀**，2,110 行中的纯助手）。
//!
//! 已搬：`runOne` / `requestShape` / `quoteAscii` / `dumpAscii` / `deepCopy` /
//!       `pyDictToStrMap` / `readText` + `--parse` / `--batch` / `--env-facts` /
//!       `--upstream-batch` 四个子命令的驱动函数。
//! ⚠️ 其余子命令（frames/heartbeat/tokens/http/chat/stream/speed/catalog/select/runtime）
//!    尚未搬；本文件**不打勾**。

use std::collections::BTreeMap;

use indexmap::IndexMap;

use crate::config::Env;
use crate::openai::tokens::{estimate_tokens, estimate_tokens_of, usage_for};
use crate::prompt::history::format_env_facts;
use crate::protocol::index::{JsonDiag, ParseOutcome, parse_agent_reply_safe};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps, py_loads, py_num_repr};
use crate::protocol::pystr::py_str;
use crate::upstream::body::{ChatBodyInput, build_chat_body};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::{CHAT_PATH, CLOUD_API};
use crate::upstream::headers::{HeaderList, build_headers};
use crate::upstream::http::{build_post_request, build_stream_request};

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
