//! 装配与启动（TS `src/main.ts`，418 行的重写：装配 + 请求分派 + 极薄 HTTP 壳）。
//!
//! ⚠️ **HTTP 传输（reqwest）尚未接**：`NotWiredNet` 让所有上游请求直接 502。
//!    这是刻意留的缺口（文档 §D：真发包随运行时那一刀），别把它当可切流版本。
//! ⚠️ 默认**不监听**；要起 HTTP 壳必须显式 `POLYMAS_RUST_HTTP=1`（且 8402 需显式允许）。

use std::collections::BTreeMap;

use polymas::app::{HttpRequest, handle_http, resolve_endpoint, validate_env};
use polymas::config::ProcessEnv;
use polymas::gateway::gateway::{TsGateway, TsGatewayOptions};
use polymas::gateway::runtime::TraceIo;
use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, UpstreamClient, UpstreamError,
};
use polymas::prompt::switches::Arm;
use polymas::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps};
use polymas::server::chat::ChatDeps;
use polymas::server::handler::{Deps, Freshness, env_int};
use polymas::server::idle::IdleStore;
use polymas::server::stream::StreamDeps;
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;
use std::cell::RefCell;

// ── 未接线的上游传输 ───────────────────────────────────────────────────
struct NotWiredNet;

impl Net for NotWiredNet {
    fn post(&mut self, _req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        Err(UpstreamError::Transport(
            "上游传输尚未接线（reqwest 在运行时那一刀）".into(),
        ))
    }
    fn get(
        &mut self,
        _url: &str,
        _headers: &Vec<(String, String)>,
        _timeout: i64,
    ) -> Result<NetResponse, UpstreamError> {
        Err(UpstreamError::Transport(
            "上游传输尚未接线（reqwest 在运行时那一刀）".into(),
        ))
    }
    fn stream(&mut self, _req: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        Err(UpstreamError::Transport(
            "上游传输尚未接线（reqwest 在运行时那一刀）".into(),
        ))
    }
}

struct NoTraceIo;

impl TraceIo for NoTraceIo {
    fn makedirs(&self, _d: &str) -> Result<(), String> {
        Err("no trace io".into())
    }
    fn exists(&self, _p: &str) -> Result<bool, String> {
        Err("no trace io".into())
    }
    fn getsize(&self, _p: &str) -> Result<i64, String> {
        Err("no trace io".into())
    }
    fn replace(&self, _a: &str, _b: &str) -> Result<(), String> {
        Err("no trace io".into())
    }
    fn append_utf8(&self, _p: &str, _t: &str) -> Result<(), String> {
        Err("no trace io".into())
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

async fn serve_once(
    stream: &mut tokio::net::TcpStream,
    gw: &mut TsGateway,
    deps: &MainDeps,
) -> Result<(), std::io::Error> {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    let mut buf: Vec<u8> = Vec::new();
    let mut tmp = [0u8; 4096];
    let header_end = loop {
        if let Some(p) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break p;
        }
        let n = stream.read(&mut tmp).await?;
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
        let n = stream.read(&mut tmp).await?;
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
    let resp = handle_http(gw, &req, deps);
    let mut out = format!("HTTP/1.1 {} {}\r\n", resp.status, reason(resp.status));
    for (k, v) in &resp.headers {
        out.push_str(&format!("{k}: {v}\r\n"));
    }
    out.push_str(&format!("Content-Length: {}\r\n", resp.body.len()));
    out.push_str("Connection: close\r\n\r\n");
    stream.write_all(out.as_bytes()).await?;
    stream.write_all(&resp.body).await?;
    stream.flush().await?;
    Ok(())
}

#[tokio::main]
async fn main() {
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
    let up = UpstreamClient::new(cfg.clone(), Box::new(NotWiredNet), None);
    let mut opts = TsGatewayOptions::new(env.clone());
    opts.trace_io = Box::new(NoTraceIo);
    let mut gw = TsGateway::new(cfg, up, opts);
    if let Err(e) = gw.warmup() {
        eprintln!("[polymas-rs] 预热失败（上游传输未接线？）：{e}");
    }
    let deps = MainDeps::new(env, port, "env");
    let listener = match tokio::net::TcpListener::bind((host.as_str(), port as u16)).await {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ listen {host}:{port}: {e}");
            std::process::exit(1);
        }
    };
    eprintln!("[polymas-rs] 已起： http://{host}:{port}");
    loop {
        let Ok((mut sock, _peer)) = listener.accept().await else {
            continue;
        };
        if let Err(e) = serve_once(&mut sock, &mut gw, &deps).await {
            eprintln!("[polymas-rs] 连接处理失败：{e}");
        }
    }
}

// Arm 仅用于提醒：协议臂状态在 deps 之外（保留导入以便后续接线）。
#[allow(dead_code)]
fn _arm_probe() -> Arm {
    Arm::Off
}
