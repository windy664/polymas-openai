//! app —— 网关入口的装配与请求分派（TS `src/main.ts`，418 行）。
//!
//! ⚠️ 这是**重写**而非逐行搬（文档允许：目标 ≤150 行装配）：Node 的 http 换成
//!    本模块的「请求 → 响应」纯函数 + `main.rs` 里的 tokio 监听壳。
//!    可离线对拍的部分全部在这里：env 校验、地址/端口解析、方法分派、流式收尾。

use std::collections::BTreeMap;

use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_truthy};
use crate::server::ChatGateway;
use crate::server::StreamGateway;
use crate::server::chat::{ChatDeps, handle_chat_non_stream};
use crate::server::handler::{
    Deps, HandlerGateway, Request, Response, handle_get, handle_post_early, json_response,
};
use crate::server::stream::{StreamDeps, StreamSink, handle_chat_stream};

pub const PROD_PORT: i64 = 8402;
pub const DEFAULT_SHADOW_PORT: i64 = 8403;

pub const INT_KEYS: &[&str] = &[
    "POLYMAS_MAX_CONTEXT_CHARS",
    "POLYMAS_MAX_DESC_CHARS",
    "POLYMAS_MAX_PARAMS_CHARS",
    "POLYMAS_DESC_BUDGET",
    "POLYMAS_HIST_TOOL_CHARS",
    "POLYMAS_TOOL_RESULT_CHARS",
    "POLYMAS_HIST_CALL_ARGS_CHARS",
    "POLYMAS_RETRY_MAX_FIRST_MS",
];
pub const FLOAT_KEYS: &[&str] = &["POLYMAS_CONTEXT_HEAD_RATIO"];

/// ⭐ 启动时校验 env：行内注释 / 非整数 / 非数字 ⇒ 启动中止（不拖到第一个请求）。
pub fn validate_env(env: &BTreeMap<String, String>) -> Result<(), String> {
    let mut bad: Vec<String> = Vec::new();
    for k in INT_KEYS {
        let Some(v) = env.get(*k) else { continue };
        if v.is_empty() {
            continue;
        }
        if v.contains('#') {
            bad.push(format!("{k} 值里含 #（行内注释不被支持）：{}", quoted(v)));
            continue;
        }
        if !is_py_int(v.trim()) {
            bad.push(format!("{k} 不是整数：{}", quoted(v)));
        }
    }
    for k in FLOAT_KEYS {
        let Some(v) = env.get(*k) else { continue };
        if v.is_empty() {
            continue;
        }
        if v.contains('#') {
            bad.push(format!("{k} 值里含 #（行内注释不被支持）：{}", quoted(v)));
            continue;
        }
        if !is_py_float(v.trim()) {
            bad.push(format!("{k} 不是数字：{}", quoted(v)));
        }
    }
    if bad.is_empty() {
        Ok(())
    } else {
        Err(format!("invalid env: {}", bad.join("; ")))
    }
}

fn quoted(v: &str) -> String {
    py_dumps(&PyVal::Str(v.to_owned())).unwrap_or_default()
}

fn is_py_int(s: &str) -> bool {
    let body = s.strip_prefix(['+', '-']).unwrap_or(s);
    !body.is_empty() && body.chars().all(|c| c.is_ascii_digit())
}

fn is_py_float(s: &str) -> bool {
    // ^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$
    let mut t = s;
    if let Some(rest) = t.strip_prefix(['+', '-']) {
        t = rest;
    }
    let (mant, exp) = match t.find(['e', 'E']) {
        Some(i) => (&t[..i], Some(&t[i + 1..])),
        None => (t, None),
    };
    let mant_ok = match mant.split_once('.') {
        Some((a, b)) => {
            (!a.is_empty() || !b.is_empty())
                && a.chars().all(|c| c.is_ascii_digit())
                && b.chars().all(|c| c.is_ascii_digit())
        }
        None => !mant.is_empty() && mant.chars().all(|c| c.is_ascii_digit()),
    };
    if !mant_ok {
        return false;
    }
    match exp {
        None => true,
        Some(e) => {
            let e = e.strip_prefix(['+', '-']).unwrap_or(e);
            !e.is_empty() && e.chars().all(|c| c.is_ascii_digit())
        }
    }
}

/// `POLYMAS_ADDR` / 显式 host/port ⇒ (host, port)；8402 需显式允许。
pub fn resolve_endpoint(
    env: &BTreeMap<String, String>,
    host_opt: Option<&str>,
    port_opt: Option<i64>,
) -> Result<(String, i64), String> {
    let addr = env
        .get("POLYMAS_ADDR")
        .cloned()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| format!("127.0.0.1:{DEFAULT_SHADOW_PORT}"));
    // ⚠️ 与 TS 一致：host / port 从同一 addr 分别取（opts 覆盖 host 时不跳号）
    let parts: Vec<&str> = addr.split(':').collect();
    let addr_host = parts.first().copied().unwrap_or("");
    let addr_port = parts.get(1).copied().unwrap_or("");
    let host = match host_opt {
        Some(h) => h.to_owned(),
        None => {
            if addr_host.is_empty() {
                "127.0.0.1".to_owned()
            } else {
                addr_host.to_owned()
            }
        }
    };
    let port = match port_opt {
        Some(p) => p,
        None => addr_port.parse::<i64>().unwrap_or(DEFAULT_SHADOW_PORT),
    };
    if port == PROD_PORT && env.get("POLYMAS_ALLOW_PROD_PORT").map(String::as_str) != Some("1") {
        return Err(format!(
            "⛔ 端口 {PROD_PORT} 是生产端口；确认切流请显式设 POLYMAS_ALLOW_PROD_PORT=1"
        ));
    }
    Ok((host, port))
}

// ── 分派 ───────────────────────────────────────────────────────────────

pub struct HttpRequest {
    pub method: String,
    pub path: String,
    pub headers: BTreeMap<String, String>,
    pub body: Vec<u8>,
}

fn err_obj(message: &str, type_: Option<&str>) -> PyVal {
    let mut inner = PyDict::new();
    inner.set("message", PyVal::Str(message.to_owned()));
    if let Some(t) = type_ {
        inner.set("type", PyVal::Str(t.to_owned()));
    }
    let mut d = PyDict::new();
    d.set("error", PyVal::Dict(inner));
    PyVal::Dict(d)
}

fn to_handler_request(r: &HttpRequest) -> Request {
    Request {
        method: r.method.clone(),
        path: r.path.clone(),
        headers: r.headers.clone(),
        body: r.body.clone(),
    }
}

/// 流式出口：攒字节（判据对拍 / 服务器逐段写出由调用方处理）。
#[derive(Default)]
pub struct VecSink {
    pub bytes: Vec<u8>,
}

impl StreamSink for VecSink {
    fn send_head(&mut self, _status: i64, _headers: &[(String, String)]) {}
    fn write(&mut self, chunk: &[u8]) {
        self.bytes.extend_from_slice(chunk);
    }
    fn flush(&mut self) {}
    fn close_connection(&mut self) {}
}

const SSE_HEADERS: &[(&str, &str)] = &[
    ("Content-Type", "text/event-stream; charset=utf-8"),
    ("Cache-Control", "no-cache"),
    ("Connection", "close"),
];

/// 「请求 → 响应」纯函数（TS `handle()` 的分派部分）。
pub fn handle_http<G, D>(gw: &mut G, req: &HttpRequest, deps: &D) -> Response
where
    G: HandlerGateway + ChatGateway + StreamGateway,
    D: Deps + ChatDeps + StreamDeps,
{
    if req.method == "GET" {
        return handle_get(gw, &to_handler_request(req), deps);
    }
    if req.method != "POST" {
        return json_response(405, &err_obj("method not allowed", None));
    }
    let pre = match handle_post_early(gw, &to_handler_request(req)) {
        Ok(p) => p,
        Err(msg) => return server_error(&msg),
    };
    if let Some(resp) = pre.resp {
        return resp;
    }
    let Some(body) = pre.req else {
        return json_response(405, &err_obj("method not allowed", None));
    };
    if py_truthy(body.get("stream").unwrap_or(&PyVal::None)) {
        let mut sink = VecSink::default();
        match handle_chat_stream(gw, &body, deps, &mut sink) {
            Ok(None) => Response {
                status: 200,
                headers: SSE_HEADERS
                    .iter()
                    .map(|(k, v)| ((*k).to_owned(), (*v).to_owned()))
                    .collect(),
                body: sink.bytes,
            },
            Ok(Some(early)) => early,
            Err(e) => server_error(e.message()),
        }
    } else {
        match handle_chat_non_stream(gw, &body, deps) {
            Ok(resp) => resp,
            Err(e) => server_error(e.message()),
        }
    }
}

fn server_error(msg: &str) -> Response {
    json_response(
        500,
        &err_obj(&format!("网关内部错误：{msg}"), Some("server_error")),
    )
}
