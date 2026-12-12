//! http —— `_urllib_post / _urllib_post_stream / _post_json` 的**语义**（不触网）。
//!
//! ⚠️⚠️ 本模块**没有任何默认传输实现**：transport 必须由调用方注入。
//! 这样所有判据都能离线跑，也不可能误打上游；真正的 reqwest 实现随运行时那一刀进来。
//!
//! ⚠️ `timeout` 是 **socket 读超时**（两次读之间的间隔），不是总时长。

use super::config::UpstreamConfig;
use super::consts::CLOUD_API;
use super::headers::{HeaderList, build_headers, wire_headers};
use super::pytext::{py_decode_utf8_replace, py_splitlines};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_loads, py_slice, py_str, py_strip, py_truthy,
};

pub struct PostRequest {
    pub url: String,
    /// 已 latin-1 兜底 + 键 capitalize（= urllib 上线形态）
    pub headers: HeaderList,
    /// `json.dumps(body).encode()`；body 为 `None` 时是空
    pub body: Option<Vec<u8>>,
    pub timeout: i64,
}

pub struct HttpResponse {
    pub status: i64,
    pub headers: HeaderList,
    pub body: Vec<u8>,
}

/// 传输层（波次 3 的 reqwest 实现 / 判据里的桩）
pub trait Transport {
    fn post(&mut self, req: &PostRequest) -> HttpResponse;
}

/// Python `_urllib_post(url, body, headers, timeout)` 的请求构造
pub fn build_post_request(
    url: &str,
    body: Option<&PyDict>,
    headers: &HeaderList,
    timeout: i64,
) -> PostRequest {
    PostRequest {
        url: url.to_owned(),
        headers: wire_headers(headers),
        body: body.map(|b| {
            py_dumps(&PyVal::Dict(b.clone()))
                .unwrap_or_default()
                .into_bytes()
        }),
        timeout,
    }
}

/// Python `_urllib_post_stream`：请求构造与 `_urllib_post` **完全相同**，
/// 区别只在「不读完」⇒ 由调用方逐行读（SSE 用）。
pub fn build_stream_request(
    url: &str,
    body: &PyDict,
    headers: &HeaderList,
    timeout: i64,
) -> PostRequest {
    build_post_request(url, Some(body), headers, timeout)
}

/// Python `_is_auth_expired(d)`：polymas 会话过期的两种表现
pub fn is_auth_expired(d: &PyVal) -> bool {
    let Some(dict) = d.as_dict() else {
        return false;
    };
    // d.get("code") in (401, "401") —— Python 的 == 语义：401.0 也命中
    match dict.get("code") {
        Some(PyVal::Str(s)) if s == "401" => return true,
        Some(PyVal::Num(n)) if n.raw.parse::<f64>().map(|f| f == 401.0).unwrap_or(false) => {
            return true;
        }
        _ => {}
    }
    // str(d.get("msg") or d.get("message") or "")
    let mut v = dict.get("msg").cloned().unwrap_or(PyVal::None);
    if !py_truthy(&v) {
        v = dict.get("message").cloned().unwrap_or(PyVal::None);
    }
    if !py_truthy(&v) {
        v = PyVal::Str(String::new());
    }
    let msg = py_str(&v);
    msg.contains("未登录") || msg.contains("拒绝访问") || msg.contains("token已失效")
}

/// Python `_json_or_sse(raw)`：纯 JSON 与 SSE 包装两种封装都认
pub fn json_or_sse(raw: Option<&[u8]>) -> PyDict {
    let Some(raw) = raw else {
        return PyDict::new();
    };
    let text = py_decode_utf8_replace(raw);
    let text = py_strip(&text);
    if text.is_empty() {
        return PyDict::new();
    }
    let c0 = text.chars().next().unwrap_or('\u{0}');
    if c0 == '{' || c0 == '[' {
        return match py_loads(text) {
            Ok(PyVal::Dict(d)) => d,
            Ok(other) => {
                let mut w = PyDict::new();
                w.set("data", other);
                w
            }
            Err(_) => PyDict::new(),
        };
    }
    for line in py_splitlines(text) {
        let l = py_strip(&line);
        if !l.starts_with("data:") {
            continue;
        }
        let tail = py_slice(l, 5, None);
        let payload = py_strip(&tail);
        if payload.is_empty() || payload == "[DONE]" {
            continue;
        }
        if let Ok(PyVal::Dict(d)) = py_loads(payload) {
            return d;
        }
    }
    PyDict::new()
}

/// Python `_post_json` 的解析兜底：解析失败 ⇒ `{code: status, msg: raw[:300]}`
fn parse_or_fallback(resp: &HttpResponse) -> PyVal {
    let text = py_decode_utf8_replace(&resp.body);
    match py_loads(&text) {
        Ok(v) => v,
        Err(_) => {
            let mut d = PyDict::new();
            d.set("code", PyVal::Num(PyNum::from_i64(resp.status)));
            let head: Vec<u8> = resp.body.iter().take(300).copied().collect();
            d.set("msg", PyVal::Str(py_decode_utf8_replace(&head)));
            PyVal::Dict(d)
        }
    }
}

/// Python `Upstream._post_json(path, body)`：
/// 解析失败 ⇒ `{code: status, msg: raw[:300]}`；会话过期且续期成功 ⇒ **再打一次**，
/// 重试解析失败则**落回第一次的 d**。
pub fn post_json(
    cfg: &UpstreamConfig,
    path: &str,
    body: &PyDict,
    transport: &mut dyn Transport,
    refresh: Option<&mut dyn FnMut() -> bool>,
) -> PyVal {
    let make = |cfg: &UpstreamConfig| {
        build_post_request(
            &format!("{CLOUD_API}{path}"),
            Some(body),
            &build_headers(cfg, false),
            cfg.timeout,
        )
    };
    let d = parse_or_fallback(&transport.post(&make(cfg)));
    if is_auth_expired(&d)
        && let Some(refresh) = refresh
        && refresh()
    {
        let retry = transport.post(&make(cfg));
        let text = py_decode_utf8_replace(&retry.body);
        if let Ok(v) = py_loads(&text) {
            return v;
        }
        // Python: except Exception: pass ⇒ 落回**第一次**的 d
    }
    d
}
