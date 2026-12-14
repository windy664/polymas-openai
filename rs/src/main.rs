//! 装配与启动（TS `src/main.ts`，418 行的重写：装配 + 请求分派 + 极薄 HTTP 壳）。
//!
//! ✅ 上游传输已接：`gateway::net_http::HttpNet`（reqwest blocking）。
//! ⚠️ 监听壳是 **std 阻塞 socket + 单线程串行**（先保证正确性；并发/真流式见 §9.5.68）。
//! ⚠️ 默认**不监听**；要起 HTTP 壳必须显式 `POLYMAS_RUST_HTTP=1`（且 8402 需显式允许）。

use std::collections::BTreeMap;

use polymas::app::{HttpRequest, resolve_endpoint, validate_env};
use polymas::config::ProcessEnv;
use polymas::gateway::gateway::{TsGateway, TsGatewayOptions};
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::runtime::TraceIo;
use polymas::gateway::upstreamclient::UpstreamClient;
use polymas::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps, py_truthy};
use polymas::server::chat::{ChatDeps, handle_chat_non_stream};
use polymas::server::handler::{Deps, Freshness, env_int};
use polymas::server::handler::{
    Request as HRequest, Response as HResponse, err_obj, handle_get, handle_post_early,
    json_response,
};
use polymas::server::idle::IdleStore;
use polymas::server::stream::StreamDeps;
use polymas::server::stream::{StreamSink, handle_chat_stream};
use polymas::upstream::config::UpstreamConfig;
use std::cell::RefCell;

/// 真实 trace 目录（`POLYMAS_TRACE_DIR` 才会用到）。
struct RealTraceIo;

impl TraceIo for RealTraceIo {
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

// ── 运行时 deps（同一个对象实现三套 trait）──────────────────────────────
struct MainDeps {
    env: BTreeMap<String, String>,
    idle: RefCell<IdleStore>,
    fresh_io: polymas::runtime::fresh::RealFreshIo,
    port: i64,
    cred_source: String,
}

impl MainDeps {
    fn new(env: BTreeMap<String, String>, port: i64, cred_source: &str) -> Self {
        Self {
            env,
            idle: RefCell::new(IdleStore::new()),
            fresh_io: polymas::runtime::fresh::RealFreshIo::new(concat!(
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
        let f = polymas::runtime::fresh::freshness(&self.fresh_io);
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
        eprintln!(
            "[polymas-rs] {}",
            py_dumps(&PyVal::Dict(fields.clone())).unwrap_or_default()
        );
    }
    fn log_incoming(&self, _req: &PyVal, _agent: i64) {}
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    ) {
        let mut reg = polymas::catalog::speed::SpeedRegistry::new(
            &SpeedIoImpl(&self.env),
            &polymas::catalog::speed::RealSpeedFs,
            None,
            3,
            0.15,
            0.8,
            0.0,
        );
        let io = SpeedIoImpl(&self.env);
        let _ = reg.record(
            &io,
            &polymas::catalog::speed::RealSpeedFs,
            &PyVal::Str(model.to_owned()),
            &PyVal::Num(PyNum::new(crate::fmt_num(secs))),
            &PyVal::Bool(ok),
            &tool_ok.map_or(PyVal::None, PyVal::Bool),
            &PyVal::Num(PyNum::new(prompt_chars.unwrap_or(0).to_string())),
        );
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

struct SpeedIoImpl<'a>(&'a BTreeMap<String, String>);

impl polymas::catalog::speed::SpeedIo for SpeedIoImpl<'_> {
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

fn fmt_num(x: f64) -> String {
    let s = format!("{x}");
    if s.contains('.') { s } else { format!("{s}.0") }
}

fn env_map_from_process() -> BTreeMap<String, String> {
    let mut m = BTreeMap::new();
    for (k, v) in std::env::vars() {
        m.insert(k, v);
    }
    m
}

fn reason(status: i64) -> &'static str {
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
struct SocketSink<'a> {
    out: &'a mut std::net::TcpStream,
}

impl StreamSink for SocketSink<'_> {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]) {
        use std::io::Write;
        let mut out = format!("HTTP/1.1 {status} {}\r\n", reason(status));
        for (k, v) in headers {
            out.push_str(&format!("{k}: {v}\r\n"));
        }
        out.push_str("Connection: close\r\n\r\n");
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

fn write_resp(stream: &mut std::net::TcpStream, resp: &HResponse) -> std::io::Result<()> {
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

fn server_error(msg: &str) -> HResponse {
    json_response(
        500,
        &err_obj(&format!("网关内部错误：{msg}"), Some("server_error")),
    )
}

fn serve_once(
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

fn main() {
    let env = env_map_from_process();
    if let Err(e) = validate_env(&env) {
        eprintln!("[polymas-rs] ⛔ {e}");
        std::process::exit(1);
    }
    let (host, port) = match resolve_endpoint(&env, None, None) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ {e}");
            std::process::exit(1);
        }
    };
    if env.get("POLYMAS_RUST_HTTP").map(String::as_str) != Some("1") {
        println!(
            "polymas {}（装配已就绪；HTTP 壳需 POLYMAS_RUST_HTTP=1，端口 {host}:{port}）",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }
    let cfg = match UpstreamConfig::from_env(&ProcessEnv) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ config: {e}");
            std::process::exit(1);
        }
    };
    let net = match HttpNet::new() {
        Ok(n) => n,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ {e}");
            std::process::exit(1);
        }
    };
    let up = UpstreamClient::new(cfg.clone(), Box::new(net), None);
    let mut opts = TsGatewayOptions::new(env.clone());
    opts.trace_io = Box::new(RealTraceIo);
    let mut gw = TsGateway::new(cfg, up, opts);
    if let Err(e) = gw.warmup() {
        eprintln!("[polymas-rs] 预热失败：{e}");
    }
    let deps = MainDeps::new(env, port, "env");
    let listener = match std::net::TcpListener::bind((host.as_str(), port as u16)) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ listen {host}:{port}: {e}");
            std::process::exit(1);
        }
    };
    eprintln!("[polymas-rs] 已起： http://{host}:{port}");
    for sock in listener.incoming() {
        match sock {
            Ok(mut s) => {
                if let Err(e) = serve_once(&mut s, &mut gw, &deps) {
                    eprintln!("[polymas-rs] 连接处理失败：{e}");
                }
            }
            Err(e) => eprintln!("[polymas-rs] accept 失败：{e}"),
        }
    }
}
