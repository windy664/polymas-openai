//! 网关的 HTTP 壳 + 依赖注入实现（从 `main.rs` 拆出，2026-12-18）。
//!
//! `main()` 只留：参数/命令分派 + 装配 + 监听循环。

use std::collections::BTreeMap;

use crate::app::{HttpRequest, resolve_endpoint, validate_env};
use crate::gateway::gateway::{TsGateway, TsGatewayOptions};
use crate::gateway::net_http::HttpNet;
use crate::gateway::runtime::TraceIo;
use crate::gateway::upstreamclient::Net;
use crate::gateway::upstreamclient::UpstreamClient;
use crate::log::write::{LogCtx, incoming as log_incoming_write, request as log_request_write};
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_truthy};
use crate::server::chat::{ChatDeps, handle_chat_non_stream};
use crate::server::handler::{Deps, Freshness, env_int};
use crate::server::handler::{
    Request as HRequest, Response as HResponse, err_obj, handle_get, handle_post_early,
    json_response,
};
use crate::server::idle::IdleStore;
use crate::server::stream::StreamDeps;
use crate::server::stream::{StreamSink, handle_chat_stream};
use crate::upload::{
    MultipartRequest, MultipartResponse, UploadClient, UploadError, UploadFile, UploadTransport,
    multipart_content_type,
};
use crate::upstream::config::UpstreamConfig;
use crate::upstream::consts::CLOUD_API;
use crate::upstream::creds::{LoadOptions, load_credentials};
use crate::upstream::refresh::{CookieWriter, RefreshDeps, refresh_flow};

use crate::upstream::refresh::{
    credentials_valid_body, credentials_valid_request, sidecar_fetch_cmd, sidecar_output_cookies,
    sidecar_trigger_cmd, trigger_output_ok,
};
use std::cell::RefCell;
use std::collections::HashMap;

/// 真实 trace 目录（`POLYMAS_TRACE_DIR` 才会用到）。
pub(crate) struct RealTraceIo;

impl TraceIo for RealTraceIo {
    fn archive_if_old(&self, path: &str, now: f64) {
        crate::log::rotate::archive_if_old(path, now, crate::log::rotate::ARCHIVE_KEEP);
    }
    fn makedirs(&self, d: &str) -> Result<(), String> {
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
        crate::sys::replace_file(a, b).map_err(|e| e.to_string())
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

// ── 运行时 deps（同一个对象实现三套 trait）──────────────────────────────
/// 上传用的 reqwest 传输（multipart 已由 upload 模块拼好，这里只发字节）。
pub(crate) struct MpTransport {
    client: reqwest::blocking::Client,
}

impl UploadTransport for MpTransport {
    fn post_multipart(&mut self, req: &MultipartRequest) -> Result<MultipartResponse, UploadError> {
        let mut rb = self
            .client
            .post(&req.url)
            .timeout(std::time::Duration::from_secs(req.timeout.max(1) as u64));
        for (k, v) in &req.headers {
            rb = rb.header(k.as_str(), v.as_str());
        }
        let resp = rb
            .body(req.body.clone())
            .send()
            .map_err(|e| UploadError::Transport(e.to_string()))?;
        let status = resp.status().as_u16() as i64;
        let body = resp
            .bytes()
            .map_err(|e| UploadError::Transport(e.to_string()))?
            .to_vec();
        Ok(MultipartResponse { status, body })
    }
}

pub(crate) struct MainDeps {
    env: BTreeMap<String, String>,
    cfg: UpstreamConfig,
    idle: RefCell<IdleStore>,
    fresh_io: crate::runtime::fresh::RealFreshIo,
    port: i64,
    cred_source: String,
}

impl MainDeps {
    pub(crate) fn new(
        env: BTreeMap<String, String>,
        cfg: UpstreamConfig,
        port: i64,
        cred_source: &str,
    ) -> Self {
        Self {
            env,
            cfg,
            idle: RefCell::new(IdleStore::new()),
            fresh_io: crate::runtime::fresh::RealFreshIo::new(concat!(
                env!("CARGO_MANIFEST_DIR"),
                "/src"
            )),
            port,
            cred_source: cred_source.to_owned(),
        }
    }
    fn stamp_now() -> f64 {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }
}

impl Deps for MainDeps {
    fn freshness(&self) -> Freshness {
        let f = crate::runtime::fresh::freshness(&self.fresh_io);
        Freshness {
            fresh: f.fresh,
            started_at_iso: f.started_at_iso,
            source_newest_iso: f.source_newest_iso,
            stale_files: f.stale_files,
        }
    }
    fn env_report(&self) -> Result<PyVal, String> {
        let mut d = PyDict::new();
        d.set("runtime", PyVal::Str("rust".to_owned()));
        d.set("port", PyVal::Num(PyNum::new(self.port.to_string())));
        d.set("map_course", PyVal::Bool(false));
        d.set("cred_source", PyVal::Str(self.cred_source.clone()));
        Ok(PyVal::Dict(d))
    }
    fn env_map(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

impl ChatDeps for MainDeps {
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
    fn now(&self) -> f64 {
        Self::stamp_now()
    }
    fn now_ns(&self) -> String {
        let ns = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        ns.to_string()
    }
    fn log_request(&self, fields: &PyDict) {
        let env: HashMap<String, String> = self
            .env
            .iter()
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        let now = Self::stamp_now();
        let stamp = crate::server::chat::now_stamp(now);
        let hms = &stamp[11..];
        let ctx = LogCtx {
            env: &env,
            now,
            hms,
        };
        let mut sink = |l: &str| eprintln!("{l}");
        if let Err(e) = log_request_write(&ctx, Some(fields), Some(&mut sink)) {
            eprintln!("[polymas-rs] 日志格式化失败：{e}");
        }
    }
    fn log_incoming(&self, req: &PyVal, agent: i64) {
        let env: HashMap<String, String> = self
            .env
            .iter()
            .map(|(k, v)| (k.clone(), v.clone()))
            .collect();
        let now = Self::stamp_now();
        let stamp = crate::server::chat::now_stamp(now);
        let hms = &stamp[11..];
        let mut ex = PyDict::new();
        ex.set("agent", PyVal::Num(PyNum::new(agent.to_string())));
        let ctx = LogCtx {
            env: &env,
            now,
            hms,
        };
        log_incoming_write(&ctx, Some(req), Some(&ex));
    }
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    ) {
        let mut reg = crate::catalog::speed::SpeedRegistry::new(
            &SpeedIoImpl(&self.env),
            &crate::catalog::speed::RealSpeedFs,
            None,
            3,
            0.15,
            0.8,
            0.0,
        );
        let io = SpeedIoImpl(&self.env);
        let _ = reg.record(
            &io,
            &crate::catalog::speed::RealSpeedFs,
            &PyVal::Str(model.to_owned()),
            &PyVal::Num(PyNum::new(self::fmt_num(secs))),
            &PyVal::Bool(ok),
            &tool_ok.map_or(PyVal::None, PyVal::Bool),
            &PyVal::Num(PyNum::new(prompt_chars.unwrap_or(0).to_string())),
        );
    }
    fn upload_inline_image(&self, payload: &str) -> Result<Option<String>, String> {
        use base64::Engine as _;
        // ⚠️ 目前只认 data: URL（本地字节）；http(s) URL 需要先下载 ⇒ 明确报错，不静默
        let Some(rest) = payload.strip_prefix("data:") else {
            return Err("仅支持 data: URL 的入站图片".to_owned());
        };
        let Some((meta, b64)) = rest.split_once(',') else {
            return Err("data URL 缺逗号".to_owned());
        };
        let mime = meta.split(';').next().unwrap_or("image/png").to_owned();
        let bytes = base64::engine::general_purpose::STANDARD
            .decode(b64)
            .map_err(|e| format!("base64 解码失败：{e}"))?;
        let ext = mime.rsplit('/').next().unwrap_or("bin").to_owned();
        let boundary = format!(
            "----polymas{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        );
        let file = UploadFile {
            name: format!("image.{ext}"),
            mime: mime.clone(),
            bytes,
        };
        let mut transport = MpTransport {
            client: reqwest::blocking::Client::new(),
        };
        let headers = vec![
            ("Cookie".to_owned(), self.cfg.cookie.clone()),
            ("Authorization".to_owned(), self.cfg.token.clone()),
            ("Content-Type".to_owned(), multipart_content_type(&boundary)),
        ];
        let mut client = UploadClient {
            base_url: CLOUD_API.to_owned(),
            boundary,
            timeout: self.cfg.timeout.max(10),
            max_bytes: 20 * 1024 * 1024,
            folder_id: None,
            headers,
            transport: &mut transport,
        };
        let r = client.upload(&file, &[]).map_err(|e| e.to_string())?;
        Ok(Some(r.file_id))
    }

    fn extract_client_facts(&self, _sys: &str) -> PyVal {
        PyVal::Dict(PyDict::new())
    }
    fn render_env(&self, _f: &PyVal, _c: &PyVal) -> String {
        String::new()
    }
    fn detect_env(&self) -> PyVal {
        PyVal::Dict(PyDict::new())
    }
    fn idle_store(&self) -> &RefCell<IdleStore> {
        &self.idle
    }
}

pub(crate) struct SpeedIoImpl<'a>(&'a BTreeMap<String, String>);

impl crate::catalog::speed::SpeedIo for SpeedIoImpl<'_> {
    fn now(&self) -> f64 {
        MainDeps::stamp_now()
    }
    fn random(&self) -> f64 {
        0.5
    }
    fn randint(&self, lo: i64, _hi: i64) -> i64 {
        lo
    }
    fn env(&self) -> BTreeMap<String, String> {
        self.0.clone()
    }
}

impl StreamDeps for MainDeps {
    fn heartbeat_interval(&self) -> i64 {
        env_int(&self.env, "POLYMAS_HEARTBEAT", 0)
    }
    fn send_keepalive(&self) {}
}

pub(crate) fn run_cmd(argv: &[String]) -> Option<String> {
    let out = std::process::Command::new(&argv[0])
        .args(&argv[1..])
        .output()
        .ok()?;
    Some(String::from_utf8_lossy(&out.stdout).into_owned())
}

pub(crate) fn sidecar_fetch(ssh: &str, ctr: &str) -> Option<PyDict> {
    run_cmd(&sidecar_fetch_cmd(ssh, ctr)).and_then(|s| sidecar_output_cookies(&s))
}

pub(crate) fn sidecar_trigger(ssh: &str, ctr: &str) -> bool {
    run_cmd(&sidecar_trigger_cmd(ssh, ctr))
        .map(|s| trigger_output_ok(&s))
        .unwrap_or(false)
}

pub(crate) fn credentials_valid(c: &UpstreamConfig) -> bool {
    let Ok(mut net) = HttpNet::new() else {
        return false;
    };
    match net.post(&credentials_valid_request(c)) {
        Ok(r) => r.status == 200 && credentials_valid_body(&r.body),
        Err(_) => false,
    }
}

pub(crate) fn write_text_600(path: &str, text: &str) {
    if let Some(dir) = std::path::Path::new(path).parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if std::fs::write(path, text.as_bytes()).is_err() {
        return;
    }
    crate::sys::restrict_file(path);
}

pub(crate) fn fmt_num(x: f64) -> String {
    let s = format!("{x}");
    if s.contains('.') { s } else { format!("{s}.0") }
}

pub(crate) fn env_map_from_process() -> BTreeMap<String, String> {
    let mut m = BTreeMap::new();
    for (k, v) in std::env::vars() {
        m.insert(k, v);
    }
    m
}

pub(crate) fn reason(status: i64) -> &'static str {
    match status {
        200 => "OK",
        400 => "Bad Request",
        404 => "Not Found",
        405 => "Method Not Allowed",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        _ => "Unknown",
    }
}

/// 真流式出口：SSE 直接写到 socket（无 Content-Length ⇒ connection-close 定界）。
pub(crate) struct SocketSink<'a> {
    out: &'a mut std::net::TcpStream,
}

impl StreamSink for SocketSink<'_> {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]) {
        use std::io::Write;
        let mut out = format!("HTTP/1.1 {status} {}\r\n", reason(status));
        for (k, v) in headers {
            out.push_str(&format!("{k}: {v}\r\n"));
        }
        // ⚠️ handle_chat_stream 自己已经带 Connection: close ⇒ 别再发一条
        if !headers
            .iter()
            .any(|(k, _)| k.eq_ignore_ascii_case("connection"))
        {
            out.push_str("Connection: close\r\n");
        }
        out.push_str("\r\n");
        let _ = self.out.write_all(out.as_bytes());
        let _ = self.out.flush();
    }
    fn write(&mut self, chunk: &[u8]) {
        use std::io::Write;
        let _ = self.out.write_all(chunk);
    }
    fn flush(&mut self) {
        use std::io::Write;
        let _ = self.out.flush();
    }
    fn close_connection(&mut self) {
        use std::io::Write;
        let _ = self.out.flush();
    }
}

pub(crate) fn write_resp(
    stream: &mut std::net::TcpStream,
    resp: &HResponse,
) -> std::io::Result<()> {
    use std::io::Write;
    let mut out = format!("HTTP/1.1 {} {}\r\n", resp.status, reason(resp.status));
    for (k, v) in &resp.headers {
        out.push_str(&format!("{k}: {v}\r\n"));
    }
    // ⚠️ json_response 自己已经带 Content-Length ⇒ 不能重复发（实测 curl 收到两条）
    if !resp
        .headers
        .iter()
        .any(|(k, _)| k.eq_ignore_ascii_case("content-length"))
    {
        out.push_str(&format!("Content-Length: {}\r\n", resp.body.len()));
    }
    out.push_str("Connection: close\r\n\r\n");
    stream.write_all(out.as_bytes())?;
    stream.write_all(&resp.body)?;
    stream.flush()
}

pub(crate) fn server_error(msg: &str) -> HResponse {
    json_response(
        500,
        &err_obj(&format!("网关内部错误：{msg}"), Some("server_error")),
    )
}

pub(crate) fn serve_once(
    stream: &mut std::net::TcpStream,
    gw: &mut TsGateway,
    deps: &MainDeps,
) -> Result<(), std::io::Error> {
    use std::io::Read;
    let mut buf: Vec<u8> = Vec::new();
    let mut tmp = [0u8; 4096];
    let header_end = loop {
        if let Some(p) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break p;
        }
        let n = stream.read(&mut tmp)?;
        if n == 0 {
            return Ok(());
        }
        buf.extend_from_slice(&tmp[..n]);
    };
    let head = String::from_utf8_lossy(&buf[..header_end]).into_owned();
    let mut lines = head.split("\r\n");
    let req_line = lines.next().unwrap_or("");
    let mut rp = req_line.split_whitespace();
    let method = rp.next().unwrap_or("").to_owned();
    let path = rp.next().unwrap_or("/").to_owned();
    let mut headers: BTreeMap<String, String> = BTreeMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_owned());
        }
    }
    let clen: usize = headers
        .get("content-length")
        .and_then(|s| s.parse().ok())
        .unwrap_or(0);
    let mut body: Vec<u8> = buf[header_end + 4..].to_vec();
    while body.len() < clen {
        let n = stream.read(&mut tmp)?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&tmp[..n]);
    }
    body.truncate(clen);
    let req = HttpRequest {
        method,
        path,
        headers,
        body,
    };
    let hreq = HRequest {
        method: req.method.clone(),
        path: req.path.clone(),
        headers: req.headers.clone(),
        body: req.body.clone(),
    };
    if req.method == "GET" {
        let resp = handle_get(gw, &hreq, deps);
        write_resp(stream, &resp)
    } else if req.method != "POST" {
        let resp = json_response(405, &err_obj("method not allowed", None));
        write_resp(stream, &resp)
    } else {
        let pre = match handle_post_early(gw, &hreq) {
            Ok(p) => p,
            Err(msg) => {
                let resp = server_error(&msg);
                return write_resp(stream, &resp);
            }
        };
        if let Some(resp) = pre.resp {
            return write_resp(stream, &resp);
        }
        let Some(body) = pre.req else {
            let resp = json_response(405, &err_obj("method not allowed", None));
            return write_resp(stream, &resp);
        };
        if py_truthy(body.get("stream").unwrap_or(&PyVal::None)) {
            let r = {
                let mut sink = SocketSink { out: stream };
                handle_chat_stream(gw, &body, deps, &mut sink)
            };
            match r {
                Ok(Some(resp)) => write_resp(stream, &resp),
                Ok(None) => Ok(()),
                Err(e) => {
                    // 头可能已发；只能尽量写一帧错误后断开（与"已交付"一致）
                    let resp = server_error(e.message());
                    let _ = write_resp(stream, &resp);
                    Ok(())
                }
            }
        } else {
            match handle_chat_non_stream(gw, &body, deps) {
                Ok(resp) => write_resp(stream, &resp),
                Err(e) => {
                    let resp = server_error(e.message());
                    write_resp(stream, &resp)
                }
            }
        }
    }
}

/// 嵌入式网关句柄：宿主（如 Ru41）在自身进程内起网关后用它停服/取地址。
///
/// 线程是普通 `std::thread`，不依赖宿主的 tokio runtime；`Drop` 只置停止标志，
/// 不 join（避免在飞的长请求阻塞宿主退出）。需要确定停服时显式调 [`Self::join`]。
pub struct ServerHandle {
    base_url: String,
    shutdown: std::sync::Arc<std::sync::atomic::AtomicBool>,
    threads: Vec<std::thread::JoinHandle<()>>,
}

impl ServerHandle {
    /// 形如 `http://127.0.0.1:18402`（不含 `/v1`）。
    pub fn base_url(&self) -> &str {
        &self.base_url
    }

    pub fn shutdown(&self) {
        self.shutdown
            .store(true, std::sync::atomic::Ordering::Relaxed);
    }

    /// 等待所有 worker 退出；不置停止标志（独立二进制常驻用）。
    pub fn wait(mut self) {
        for h in self.threads.drain(..) {
            let _ = h.join();
        }
    }

    /// 停服并等待所有 worker 退出（嵌入宿主关停用）。
    pub fn join(self) {
        self.shutdown();
        self.wait();
    }
}

impl Drop for ServerHandle {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// 用显式环境表起一个网关（不读进程环境，便于宿主注入）。
///
/// 绑定是同步完成的：返回 `Ok` 时端口已在监听。凭证装载失败只告警不阻断
/// （与独立二进制一致），请求期会走补预热。
pub fn start(env: BTreeMap<String, String>) -> Result<ServerHandle, String> {
    validate_env(&env)?;
    let (host, port) = resolve_endpoint(&env, None, None)?;
    if env.get("POLYMAS_RUST_HTTP").map(String::as_str) != Some("1") {
        return Err("HTTP 壳需 POLYMAS_RUST_HTTP=1".to_owned());
    }
    let mut cfg = UpstreamConfig::from_env(&EnvMap(&env)).map_err(|e| format!("config: {e}"))?;
    {
        let mut fetch = |ssh: &str, ctr: &str| sidecar_fetch(ssh, ctr);
        let mut write = |path: &str, m: &PyDict| crate::upstream::creds::write_cookie_file(path, m);
        let opts = LoadOptions {
            fetch_sidecar: Some(&mut fetch),
            write_cookie_file: Some(&mut write),
            fetch_school_id: None,
        };
        match load_credentials(&mut cfg, opts) {
            Ok((msg, src)) => eprintln!("[polymas-rs] 凭证：{msg}（{src}）"),
            Err(e) => eprintln!("[polymas-rs] ⚠️ 凭证装载失败：{e}"),
        }
    }
    let listener = std::net::TcpListener::bind((host.as_str(), port as u16))
        .map_err(|e| format!("listen {host}:{port}: {e}"))?;
    // 嵌入模式要能停服：accept 用非阻塞 + 短轮询检查停止标志。
    listener
        .set_nonblocking(true)
        .map_err(|e| format!("listen nonblocking: {e}"))?;
    let listener = std::sync::Arc::new(listener);
    let shutdown = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    // 并发：每个 worker 自己建一份 TsGateway（含独立契约缓存）⇒ 不需要把
    // Box<dyn Net>/TraceIo 变成 Send；默认 1 ⇒ 行为与之前完全一致。
    let workers = env
        .get("POLYMAS_RUST_WORKERS")
        .and_then(|s| s.trim().parse::<usize>().ok())
        .unwrap_or(1)
        .clamp(1, 16);
    eprintln!("[polymas-rs] 已起： http://{host}:{port}（workers={workers}）");
    let mut handles = Vec::new();
    for wid in 0..workers {
        let l = listener.clone();
        let cfg = cfg.clone();
        let env_w = env.clone();
        let stop = shutdown.clone();
        handles.push(std::thread::spawn(move || {
            let net = match HttpNet::new() {
                Ok(n) => n,
                Err(e) => {
                    eprintln!("[polymas-rs] worker {wid} ⛔ {e}");
                    return;
                }
            };
            let mut opts = TsGatewayOptions::new(env_w.clone());
            opts.trace_io = Box::new(RealTraceIo);
            let deps = MainDeps::new(env_w, cfg.clone(), port, "env");
            let refresh: crate::gateway::upstreamclient::RefreshFn =
                Box::new(|c: &mut UpstreamConfig| -> bool {
                    let mut fetch = |ssh: &str, ctr: &str| sidecar_fetch(ssh, ctr);
                    let mut trig = |ssh: &str, ctr: &str| sidecar_trigger(ssh, ctr);
                    let mut valid = |c2: &UpstreamConfig| credentials_valid(c2);
                    let mut write = |p: &str, t: &str| write_text_600(p, t);
                    let w: Option<CookieWriter<'_>> = Some(&mut write);
                    refresh_flow(
                        c,
                        RefreshDeps {
                            fetch_sidecar: &mut fetch,
                            trigger_refresh: &mut trig,
                            valid: &mut valid,
                            write_cookie_file: w,
                        },
                    )
                });
            let mut gw = TsGateway::new(
                cfg.clone(),
                UpstreamClient::new(cfg, Box::new(net), Some(refresh)),
                opts,
            );
            if let Err(e) = gw.warmup() {
                eprintln!("[polymas-rs] worker {wid} 预热失败：{e}");
            }
            // 2026-12-16 事故：启动时凭证过期 ⇒ warmup 失败 ⇒ warmed=false 后永不重试。
            // ⇒ 请求入口在「目录不可用」时补一次预热（30s 节流，避免上游故障时打爆）。
            let mut last_warm: Option<std::time::Instant> = None;
            while !stop.load(std::sync::atomic::Ordering::Relaxed) {
                match l.accept() {
                    Ok((mut s, _)) => {
                        let _ = s.set_nonblocking(false);
                        if !gw.is_ready() {
                            let now = std::time::Instant::now();
                            let due = last_warm.is_none_or(|t| {
                                now.duration_since(t) >= std::time::Duration::from_secs(30)
                            });
                            if due {
                                last_warm = Some(now);
                                match gw.warmup() {
                                    Ok(()) => eprintln!("[polymas-rs] worker {wid} 补预热成功"),
                                    Err(e) => {
                                        eprintln!("[polymas-rs] worker {wid} 补预热失败：{e}")
                                    }
                                }
                            }
                        }
                        if let Err(e) = serve_once(&mut s, &mut gw, &deps) {
                            // 客户端在响应交付后正常关闭（curl/浏览器常见）⇒ 不算失败
                            if !matches!(
                                e.kind(),
                                std::io::ErrorKind::BrokenPipe
                                    | std::io::ErrorKind::ConnectionReset
                            ) {
                                eprintln!("[polymas-rs] worker {wid} 连接处理失败：{e}");
                            }
                        }
                    }
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        std::thread::sleep(std::time::Duration::from_millis(20));
                    }
                    Err(e) => eprintln!("[polymas-rs] worker {wid} accept 失败：{e}"),
                }
            }
        }));
    }
    Ok(ServerHandle {
        base_url: format!("http://{host}:{port}"),
        shutdown,
        threads: handles,
    })
}

/// 显式环境表 → `UpstreamConfig` 读取用的 `Env` 实现。
struct EnvMap<'a>(&'a BTreeMap<String, String>);

impl crate::config::Env for EnvMap<'_> {
    fn get(&self, name: &str) -> Option<String> {
        self.0.get(name).cloned()
    }
}

/// 网关入口：独立二进制 `polymas` 与宿主薄壳（Ru41 的 `ru41-gateway`）共用。
///
/// 返回值为进程退出码；`argv[0]` 不参与解析，无子命令 = 起服务。
/// ⚠️ 行为与拆分前 `main.rs` 逐字节一致：argv / env / 退出码 / 日志都不变。
pub fn main(argv: Vec<String>) -> i32 {
    // 平台初始化：记录进程启动时刻（fresh 判据）＋ Windows 控制台 UTF-8/ANSI。
    crate::sys::mark_process_start();
    crate::sys::init_console();
    // 网关自带 CLI：`polymas log` = 日志查看器；无参数 = 起服务（systemd 就是这样用）。
    if let Some(cmd) = argv.get(1).map(String::as_str) {
        match cmd {
            "log" => return crate::logview::run(&argv[2..]),
            "-h" | "--help" | "help" => {
                print!("{}", crate::logview::USAGE);
                return 0;
            }
            "-V" | "--version" => {
                println!("polymas {}", env!("CARGO_PKG_VERSION"));
                return 0;
            }
            other => {
                eprintln!("未知命令：{other}");
                print!("{}", crate::logview::USAGE);
                return 2;
            }
        }
    }
    let env = env_map_from_process();
    if env.get("POLYMAS_RUST_HTTP").map(String::as_str) != Some("1") {
        if let Err(e) = validate_env(&env) {
            eprintln!("[polymas-rs] ⛔ {e}");
            return 1;
        }
        let (host, port) = match resolve_endpoint(&env, None, None) {
            Ok(v) => v,
            Err(e) => {
                eprintln!("[polymas-rs] ⛔ {e}");
                return 1;
            }
        };
        println!(
            "polymas {}（装配已就绪；HTTP 壳需 POLYMAS_RUST_HTTP=1，端口 {host}:{port}）",
            env!("CARGO_PKG_VERSION")
        );
        return 0;
    }
    match start(env) {
        Ok(handle) => {
            handle.wait();
            0
        }
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ {e}");
            1
        }
    }
}

#[cfg(test)]
mod embed_entry {
    /// 薄壳入口必须保留独立二进制的子命令行为（版本查询不上网、不装配）。
    #[test]
    fn version_subcommand_returns_zero() {
        assert_eq!(super::main(vec!["polymas".into(), "--version".into()]), 0);
    }

    /// 未知子命令仍然是 2，与拆分前一致。
    #[test]
    fn unknown_subcommand_returns_two() {
        assert_eq!(
            super::main(vec!["polymas".into(), "definitely-not-a-command".into()]),
            2
        );
    }
}
