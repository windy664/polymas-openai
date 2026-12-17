//! upstreamclient —— 真打上游的客户端封装（TS `src/gateway/upstreamclient.ts`，397 行）。
//!
//! ⭐ 为什么单独一层：`upstream/http.rs` **刻意不带默认传输**（判据要离线跑）。
//!    真发包在运行时那一层接上，http/sse/body/headers 一行不改。
//!
//! ⚠️ 已知差异（与 TS 版相同的登记项 + Rust 的传输形态）：
//!    · 凭证过期后的自动续期由**注入的回调**完成（Python/TS 走 sidecar）；过期且无续期能力
//!      ⇒ 抛明确错误，不静默重试。
//!    · 图谱课 MapCourse 客户端未搬 ⇒ `map_info()` 抛 `NotImplementedError`。
//!    · URL 编码按 JS `encodeURIComponent` 的保留集（`!~*'()` 不转义）。
//!    · Rust 的传输是**同步**的，`chat_events` 先收完整流再返回事件（服务器层的增量输出
//!      由 stream 适配器负责）；SSE 解析仍走 `sse.rs` 同一份。

use crate::gateway::updiag;
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_loads, py_str, py_truthy};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::{CHAT_PATH, CLOUD_API};
use crate::upstream::headers::{HeaderList, build_headers};
use crate::upstream::http::{
    PostRequest, build_post_request, build_stream_request, is_auth_expired,
};
use crate::upstream::pytext::py_decode_utf8_replace;
use crate::upstream::sse::{
    ChatOnceResult, SseError, SseEvent, SseParser, chat_once as fold_events,
};

// ── 错误 ────────────────────────────────────────────────────────────────

/// 上游读超时（Python: `TimeoutError` ⇒ 熔断靠类名判）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UpstreamError {
    /// pyName = TimeoutError
    Timeout(String),
    /// pyName = RuntimeError（凭证作废且无续期能力）
    AuthExpired(String),
    /// pyName = NotImplementedError
    NotImplemented(String),
    /// pyName = AttributeError（SSE 载荷不是 dict）
    Attribute(String),
    /// 传输层其它错误（pyName = Error）
    Transport(String),
    /// 通用「带 Python 异常类名」的错误（网关层装配错误 / catalog 抛出的错）
    Named(String, String),
    /// 上游返回了非 200 的 HTTP 状态（4xx 属请求/路由问题，**不该**触发熔断）
    HttpStatus(i64, String),
}

impl UpstreamError {
    pub fn py_name(&self) -> &str {
        match self {
            Self::Timeout(_) => "TimeoutError",
            Self::AuthExpired(_) => "RuntimeError",
            Self::NotImplemented(_) => "NotImplementedError",
            Self::Attribute(_) => "AttributeError",
            Self::Transport(_) => "Error",
            Self::HttpStatus(_, _) => "Error",
            Self::Named(name, _) => name,
        }
    }

    pub fn message(&self) -> &str {
        match self {
            Self::Timeout(m)
            | Self::AuthExpired(m)
            | Self::NotImplemented(m)
            | Self::Attribute(m)
            | Self::Transport(m) => m,
            Self::HttpStatus(_, m) => m,
            Self::Named(_, m) => m,
        }
    }
}

impl std::fmt::Display for UpstreamError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.py_name(), self.message())
    }
}

impl std::error::Error for UpstreamError {}

impl UpstreamError {
    pub fn timeout_default() -> Self {
        Self::Timeout("上游读超时（socket 空闲超过 timeout）".to_owned())
    }
    pub fn auth_expired(msg: &str) -> Self {
        Self::AuthExpired(format!(
            "上游凭证已作废（401）：{msg} ⇒ 需要续期（sidecar）"
        ))
    }
    pub fn not_implemented(what: &str) -> Self {
        Self::NotImplemented(format!("尚未实现：{what}"))
    }
}

impl From<SseError> for UpstreamError {
    fn from(e: SseError) -> Self {
        Self::Attribute(e.to_string())
    }
}

// ── 传输 ────────────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NetResponse {
    pub status: i64,
    pub headers: HeaderList,
    pub body: Vec<u8>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NetStreamResponse {
    pub status: i64,
    pub headers: HeaderList,
    pub chunks: Vec<Vec<u8>>,
}

/// 增量读：每次返回下一块字节；`Ok(None)` = EOF。
pub trait StreamReader {
    fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError>;
}

/// 流式响应的开头（status/headers）+ 一个增量 reader。
pub struct StreamStart {
    pub status: i64,
    pub headers: HeaderList,
    pub reader: Box<dyn StreamReader>,
}

/// 流式回调的两种信号：一条 SSE 事件 / 上游静默（该发心跳了）。
pub enum StreamItem {
    Event(SseEvent),
    Idle,
}

pub struct VecChunkReader {
    it: std::vec::IntoIter<Vec<u8>>,
}

impl StreamReader for VecChunkReader {
    fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
        Ok(self.it.next())
    }
}

/// 注入的传输层（生产是 reqwest；判据是脚本化桩）。
pub trait Net {
    fn post(&mut self, req: &PostRequest) -> Result<NetResponse, UpstreamError>;
    fn get(
        &mut self,
        url: &str,
        headers: &HeaderList,
        timeout: i64,
    ) -> Result<NetResponse, UpstreamError>;
    fn stream(&mut self, req: &PostRequest) -> Result<NetStreamResponse, UpstreamError>;

    /// **增量**读（判据桩默认走 `stream()` 再一次性喂 ⇒ 行为与旧路径一致）。
    fn stream_reader(
        &mut self,
        req: &PostRequest,
        _read_timeout: i64,
    ) -> Result<StreamStart, UpstreamError> {
        let r = self.stream(req)?;
        Ok(StreamStart {
            status: r.status,
            headers: r.headers,
            reader: Box::new(VecChunkReader {
                it: r.chunks.into_iter(),
            }),
        })
    }
}

fn dict_or_empty(v: Option<&PyVal>) -> PyDict {
    match v {
        Some(PyVal::Dict(d)) => d.clone(),
        _ => PyDict::new(),
    }
}

/// Python `_q(v)`：`urllib.parse.quote(str(v), safe="")`（按 JS `encodeURIComponent` 的保留集）。
pub fn encode_uri_component(s: &str) -> String {
    let mut out = String::new();
    for b in s.as_bytes() {
        let c = *b as char;
        let keep = c.is_ascii_alphanumeric()
            || matches!(c, '-' | '_' | '.' | '!' | '~' | '*' | '\'' | '(' | ')');
        if keep {
            out.push(c);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

// ── 客户端 ──────────────────────────────────────────────────────────────

pub type RefreshFn = Box<dyn FnMut(&mut UpstreamConfig) -> bool>;

pub struct UpstreamClient {
    cfg: UpstreamConfig,
    net: Box<dyn Net>,
    /// 续期回调（None ⇒ 过期明确报错）
    refresh: Option<RefreshFn>,
    clean_time: String,
}

impl UpstreamClient {
    pub fn new(cfg: UpstreamConfig, net: Box<dyn Net>, refresh: Option<RefreshFn>) -> Self {
        Self {
            cfg,
            net,
            refresh,
            clean_time: String::new(),
        }
    }

    /// 图谱课需要直接用同一份 Net（GET has / POST mapUid / chatHome）。
    pub fn net_mut(&mut self) -> &mut dyn Net {
        &mut *self.net
    }

    fn parse_or_fallback(&self, resp: &NetResponse) -> PyVal {
        let text = py_decode_utf8_replace(&resp.body);
        if let Ok(v) = py_loads(&text) {
            return v;
        }
        let raw = &resp.body[..resp.body.len().min(300)];
        let mut d = PyDict::new();
        d.set("code", PyVal::Num(PyNum::new(resp.status.to_string())));
        d.set("msg", PyVal::Str(py_decode_utf8_replace(raw)));
        PyVal::Dict(d)
    }

    /// 过期时的报错文案（把上游原话带上）。
    fn expired_msg(d: &PyVal) -> String {
        let o = dict_or_empty(Some(d));
        let m = o.get("msg");
        if m.is_some_and(py_truthy) {
            py_str(m.unwrap())
        } else {
            py_str(o.get("message").unwrap_or(&PyVal::None))
        }
    }

    fn make_post(&self, path: &str, body: &PyDict) -> PostRequest {
        build_post_request(
            &format!("{CLOUD_API}{path}"),
            Some(body),
            &build_headers(&self.cfg, false),
            self.cfg.timeout,
        )
    }

    /// Python `_post_json`：解析失败 ⇒ `{code, msg}`；过期且续期成功 ⇒ **再打一次**。
    pub fn post_json(&mut self, path: &str, body: &PyDict) -> Result<PyVal, UpstreamError> {
        let req = self.make_post(path, body);
        let resp = self.net.post(&req)?;
        let d = self.parse_or_fallback(&resp);
        if is_auth_expired(&d) {
            if self.refresh.is_none() {
                return Err(UpstreamError::auth_expired(&Self::expired_msg(&d)));
            }
            let ok = (self.refresh.as_mut().unwrap())(&mut self.cfg);
            if ok {
                let req = self.make_post(path, body);
                let resp = self.net.post(&req)?;
                let text = py_decode_utf8_replace(&resp.body);
                if let Ok(v) = py_loads(&text) {
                    return Ok(v);
                }
                // Python: except Exception: pass ⇒ 落回**第一次**的 d
            }
        }
        Ok(d)
    }

    /// Python `_get_json`：同样的兜底 + 过期续期重试。
    pub fn get_json(&mut self, path: &str) -> Result<PyVal, UpstreamError> {
        let url = format!("{CLOUD_API}{path}");
        let headers = build_headers(&self.cfg, false);
        let resp = self.net.get(&url, &headers, self.cfg.timeout)?;
        let d = self.parse_or_fallback(&resp);
        if is_auth_expired(&d) {
            if self.refresh.is_none() {
                return Err(UpstreamError::auth_expired(&Self::expired_msg(&d)));
            }
            let ok = (self.refresh.as_mut().unwrap())(&mut self.cfg);
            if ok {
                let headers = build_headers(&self.cfg, false);
                let resp = self.net.get(&url, &headers, self.cfg.timeout)?;
                let text = py_decode_utf8_replace(&resp.body);
                if let Ok(v) = py_loads(&text) {
                    return Ok(v);
                }
            }
        }
        Ok(d)
    }

    /// Python `Upstream.list_courses()`。
    pub fn list_courses(&mut self) -> Result<Vec<PyVal>, UpstreamError> {
        let mut body = PyDict::new();
        body.set("keyword", PyVal::Str(String::new()));
        body.set("term", PyVal::Str(String::new()));
        body.set("schoolId", PyVal::Str(self.cfg.school_id.clone()));
        body.set("status", PyVal::Num(PyNum::new("2")));
        body.set("page", PyVal::Num(PyNum::new("1")));
        body.set("size", PyVal::Num(PyNum::new("16")));
        let r = self.post_json("/student-course/student/index/queryStudentCourse", &body)?;
        let data = dict_or_empty(dict_or_empty(Some(&r)).get("data"));
        match data.get("list") {
            Some(PyVal::List(v)) => Ok(v.clone()),
            _ => Ok(Vec::new()),
        }
    }

    /// Python `_term_of(course_id)`。
    fn term_of(&mut self, course_id: &str) -> Result<String, UpstreamError> {
        for c in self.list_courses()? {
            let d = dict_or_empty(Some(&c));
            if py_str(d.get("courseId").unwrap_or(&PyVal::None))
                != py_str(&PyVal::Str(course_id.to_owned()))
            {
                continue;
            }
            let Some(PyVal::List(tl)) = d.get("termList") else {
                continue;
            };
            for t in tl {
                let td = dict_or_empty(Some(t));
                let tid = td.get("termId").unwrap_or(&PyVal::None);
                if py_truthy(tid) {
                    return Ok(py_str(tid));
                }
            }
        }
        Ok(String::new())
    }

    /// Python `Upstream.agent_of_course(course_id)`。
    pub fn agent_of_course(&mut self, course_id: &str) -> Result<PyVal, UpstreamError> {
        let r = self.get_json(&format!(
            "/basic-course/agentBotCourse/getByCourseId?courseId={}",
            encode_uri_component(course_id)
        ))?;
        let code = dict_or_empty(dict_or_empty(Some(&r)).get("data"))
            .get("code")
            .cloned()
            .unwrap_or(PyVal::None);
        if !py_truthy(&code) {
            return Ok(PyVal::None);
        }
        let mut detail_body = PyDict::new();
        detail_body.set("appsCode", code.clone());
        let detail = self.post_json(
            "/polymasApp/user/relation/agent/queryAgentDetail",
            &detail_body,
        )?;
        let d = dict_or_empty(dict_or_empty(Some(&detail)).get("data"));
        let mut out = PyDict::new();
        out.set("appCode", code.clone());
        out.set("appName", d.get("appName").cloned().unwrap_or(PyVal::None));
        out.set("appType", d.get("appType").cloned().unwrap_or(PyVal::None));
        out.set(
            "appCategory",
            d.get("appCategory").cloned().unwrap_or(PyVal::None),
        );
        out.set(
            "isV5",
            PyVal::Bool(py_truthy(d.get("isV5").unwrap_or(&PyVal::None))),
        );
        out.set("friendNid", code.clone());
        let term = self.term_of(course_id)?;
        if !term.is_empty() {
            let mut rel_body = PyDict::new();
            rel_body.set("userNid", PyVal::Str(self.cfg.user_nid.clone()));
            rel_body.set("terminalType", PyVal::Str("PC".to_owned()));
            rel_body.set("term", PyVal::Str(term));
            rel_body.set("roleTypeForPC", PyVal::Str("PC_STUDENT".to_owned()));
            rel_body.set("courseId", PyVal::Str(course_id.to_owned()));
            let rel = self.post_json("/polymasApp/user/relation/new/agent/list", &rel_body)?;
            let items = dict_or_empty(Some(&rel)).get("data").cloned();
            if let Some(PyVal::List(items)) = items {
                for it in items {
                    let id = dict_or_empty(Some(&it));
                    if py_str(id.get("appType").unwrap_or(&PyVal::None)) == "AUTO_SMART_ROBOT" {
                        out.set(
                            "friendNid",
                            id.get("friendNid").cloned().unwrap_or(PyVal::None),
                        );
                        out.set(
                            "friendNickName",
                            id.get("friendNickName").cloned().unwrap_or(PyVal::None),
                        );
                        break;
                    }
                }
            }
        }
        Ok(PyVal::Dict(out))
    }

    /// Python `Upstream.models(app_code)`。
    pub fn models(&mut self, app_code: &PyVal) -> Result<PyVal, UpstreamError> {
        let r = self.get_json(&format!(
            "/chatim/v1/robot/model/properties?appCode={}",
            encode_uri_component(&py_str(app_code))
        ))?;
        let m = dict_or_empty(dict_or_empty(Some(&r)).get("data"))
            .get("models")
            .cloned();
        match m {
            Some(PyVal::List(v)) => Ok(PyVal::List(v)),
            _ => Ok(PyVal::List(Vec::new())),
        }
    }

    /// Python `Upstream._chat_events`（同步收集；增量输出由服务器层负责）。
    pub fn chat_events(
        &mut self,
        body: &PyDict,
        timeout: i64,
    ) -> Result<Vec<SseEvent>, UpstreamError> {
        let url = format!("{CLOUD_API}{CHAT_PATH}");
        let mut req = build_stream_request(&url, body, &build_headers(&self.cfg, true), timeout);
        let mut resp = self.net.stream(&req)?;
        // ⭐ 2026-12-17：留痕（状态码 / content-type / 字节 / 事件数 / 前 512B）
        updiag::begin(resp.status, &resp.headers);
        // ⭐ 2026-12-16 事故：聊天流以前**不看状态码** ⇒ 401 被当成「空答复」，
        //    客户端只看到 502「上游未返回任何内容」而不会触发续期。
        if resp.status == 401 || resp.status == 403 {
            if let Some(r) = self.refresh.as_mut()
                && r(&mut self.cfg)
            {
                req = build_stream_request(&url, body, &build_headers(&self.cfg, true), timeout);
                resp = self.net.stream(&req)?;
            }
            if resp.status == 401 || resp.status == 403 {
                return Err(UpstreamError::auth_expired("流式请求被拒，续期未成功"));
            }
            updiag::begin(resp.status, &resp.headers);
        }
        if resp.status != 200 {
            return Err(UpstreamError::HttpStatus(
                resp.status,
                format!("上游 HTTP {}（流式无内容）", resp.status),
            ));
        }
        let mut parser = SseParser::new();
        let mut out: Vec<SseEvent> = Vec::new();
        for chunk in &resp.chunks {
            updiag::push(chunk);
            parser.feed(chunk)?;
            let evs = parser.drain();
            for _ in &evs {
                updiag::event();
            }
            out.extend(evs);
        }
        parser.flush()?;
        let evs = parser.drain();
        for _ in &evs {
            updiag::event();
        }
        out.extend(evs);
        Ok(out)
    }

    /// 流式：**边读边回调**（`Idle` = 一次读超时，调用方发心跳后继续）。
    ///
    /// 返回 `Ok(())`；回调返回 `false` ⇒ 提前停止（关掉上游连接）。
    pub fn chat_events_stream(
        &mut self,
        body: &PyDict,
        timeout: i64,
        read_timeout: i64,
        on: &mut dyn FnMut(StreamItem) -> Result<bool, UpstreamError>,
    ) -> Result<(), UpstreamError> {
        let url = format!("{CLOUD_API}{CHAT_PATH}");
        let mut req = build_stream_request(&url, body, &build_headers(&self.cfg, true), timeout);
        let mut start = self.net.stream_reader(&req, read_timeout)?;
        // ⭐ 2026-12-17：留痕（同 chat_events；空答复时调用方写进 trace）
        updiag::begin(start.status, &start.headers);
        // ⭐ 同上：401 要先续期再重试，否则只会得到「空答复」
        if start.status == 401 || start.status == 403 {
            if let Some(r) = self.refresh.as_mut()
                && r(&mut self.cfg)
            {
                req = build_stream_request(&url, body, &build_headers(&self.cfg, true), timeout);
                start = self.net.stream_reader(&req, read_timeout)?;
            }
            if start.status == 401 || start.status == 403 {
                return Err(UpstreamError::auth_expired("流式请求被拒，续期未成功"));
            }
            updiag::begin(start.status, &start.headers);
        }
        if start.status != 200 {
            return Err(UpstreamError::HttpStatus(
                start.status,
                format!("上游 HTTP {}（流式无内容）", start.status),
            ));
        }
        let mut parser = SseParser::new();
        loop {
            match start.reader.next_chunk() {
                Ok(Some(chunk)) => {
                    updiag::push(&chunk);
                    parser.feed(&chunk)?;
                    for ev in parser.drain() {
                        updiag::event();
                        if !on(StreamItem::Event(ev))? {
                            return Ok(());
                        }
                    }
                }
                Ok(None) => break,
                Err(UpstreamError::Timeout(_)) => {
                    if !on(StreamItem::Idle)? {
                        return Ok(());
                    }
                }
                Err(e) => return Err(e),
            }
        }
        parser.flush()?;
        for ev in parser.drain() {
            updiag::event();
            if !on(StreamItem::Event(ev))? {
                return Ok(());
            }
        }
        Ok(())
    }

    /// Python `Upstream._chat_once`。
    pub fn chat_once(
        &mut self,
        body: &PyDict,
        timeout: i64,
    ) -> Result<ChatOnceResult, UpstreamError> {
        let evs = self.chat_events(body, timeout)?;
        Ok(fold_events(&evs))
    }

    /// Python `Upstream.set_clean_time`（Gateway 转发游标）。
    pub fn set_clean_time(&mut self, ct: &str) {
        self.clean_time = if ct.is_empty() {
            String::new()
        } else {
            ct.to_owned()
        };
    }

    /// 一次性游标（读走即清）。
    pub fn take_clean_time(&mut self) -> String {
        std::mem::take(&mut self.clean_time)
    }
}
