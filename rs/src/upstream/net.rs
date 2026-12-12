//! net —— 传输层实现（reqwest + tokio）：把三个 trait 接上真实网络。
//!
//! 三个接口：
//! - `http::Transport`（同步）：给 `post_json` 那条同步链路用（内部 `block_on` 一个专用 runtime）
//! - `cas::rest::CasTransport`（同步）：CAS 取验证码 / 提交登录
//! - sidecar 命令（异步 + 同步包装）：`ssh` 跑远端 `docker exec`
//!
//! ⚠️ **同步实现刻意不在异步上下文里调用**：`block_on` 在 tokio worker 里会 panic。
//! 将来 server 层是异步的，直接用 `post_async` / `run_cmd_async`，不要碰同步包装。
//! ⚠️ `timeout` 是 **socket 读超时**（两次读之间的间隔），不是总时长：这里用
//! `Client::builder().read_timeout` 表达，别换成 `timeout`（那是总时长语义）。

use std::time::Duration;

use crate::cas::rest::BROWSER_UA;
use crate::cas::rest::CasError;
use crate::protocol::pyjson::PyDict;
use crate::upstream::config::UpstreamConfig;
use crate::upstream::http::{HttpResponse, PostRequest, Transport};
use crate::upstream::refresh::{
    container_candidates, sidecar_fetch_cmd, sidecar_output_cookies, sidecar_trigger_cmd,
    trigger_output_ok,
};

#[derive(Debug)]
pub enum NetError {
    Build(String),
    Request(String),
}

impl std::fmt::Display for NetError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Build(m) => write!(f, "HTTP 客户端构造失败：{m}"),
            Self::Request(m) => write!(f, "HTTP 请求失败：{m}"),
        }
    }
}

impl std::error::Error for NetError {}

/// 发出去的请求（把 `PostRequest` 转成 reqwest 的形状）
fn to_reqwest(
    client: &reqwest::Client,
    req: &PostRequest,
) -> Result<reqwest::RequestBuilder, NetError> {
    let mut builder = client
        .post(&req.url)
        .timeout(Duration::from_secs(req.timeout.max(1) as u64));
    for (k, v) in &req.headers {
        builder = builder.header(k.as_str(), v.as_str());
    }
    if let Some(body) = &req.body {
        builder = builder.body(body.clone());
    }
    Ok(builder)
}

/// 异步 HTTP 客户端（真实网络）
pub struct HttpTransport {
    client: reqwest::Client,
}

impl HttpTransport {
    pub fn new() -> Result<Self, NetError> {
        let client = reqwest::Client::builder()
            .user_agent(BROWSER_UA)
            // ⚠️ read_timeout = 两次读之间的间隔（与 Python 的 socket timeout 同义）
            .read_timeout(Duration::from_secs(600))
            .build()
            .map_err(|e| NetError::Build(e.to_string()))?;
        Ok(Self { client })
    }

    /// 最小接口（验活 / 取验证码都走它）
    pub async fn get_bytes(&self, url: &str, timeout: i64) -> Result<Vec<u8>, NetError> {
        let resp = self
            .client
            .get(url)
            .timeout(Duration::from_secs(timeout.max(1) as u64))
            .send()
            .await
            .map_err(|e| NetError::Request(e.to_string()))?;
        let bytes = resp
            .bytes()
            .await
            .map_err(|e| NetError::Request(e.to_string()))?;
        Ok(bytes.to_vec())
    }

    pub async fn post_async(&self, req: &PostRequest) -> Result<HttpResponse, NetError> {
        let builder = to_reqwest(&self.client, req)?;
        let resp = builder
            .send()
            .await
            .map_err(|e| NetError::Request(e.to_string()))?;
        let status = resp.status().as_u16() as i64;
        let headers: Vec<(String, String)> = resp
            .headers()
            .iter()
            .map(|(k, v)| (k.as_str().to_owned(), v.to_str().unwrap_or("").to_owned()))
            .collect();
        let body = resp
            .bytes()
            .await
            .map_err(|e| NetError::Request(e.to_string()))?
            .to_vec();
        Ok(HttpResponse {
            status,
            headers,
            body,
        })
    }
}

/// 同步包装：给 `http::post_json` 这类同步链路用
pub struct BlockingTransport {
    rt: tokio::runtime::Runtime,
    inner: HttpTransport,
}

impl BlockingTransport {
    pub fn new() -> Result<Self, NetError> {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|e| NetError::Build(e.to_string()))?;
        Ok(Self {
            rt,
            inner: HttpTransport::new()?,
        })
    }
}

impl Transport for BlockingTransport {
    /// ⚠️ 网络失败时返回 `status: 0` + 空 body（调用方按「解析失败 ⇒ {code:0,...}」兜底），
    /// 而不是 panic —— 这一层不许把「网络抖动」升级成进程崩溃。
    fn post(&mut self, req: &PostRequest) -> HttpResponse {
        match self.rt.block_on(self.inner.post_async(req)) {
            Ok(r) => r,
            Err(_) => HttpResponse {
                status: 0,
                headers: Vec::new(),
                body: Vec::new(),
            },
        }
    }
}

// ── CAS 传输 ────────────────────────────────────────────────────────────

/// CAS 的三步（取验证码 / 提交登录）走同一个 reqwest 客户端
pub struct CasReqwest {
    rt: tokio::runtime::Runtime,
    inner: HttpTransport,
}

impl CasReqwest {
    pub fn new() -> Result<Self, NetError> {
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|e| NetError::Build(e.to_string()))?;
        Ok(Self {
            rt,
            inner: HttpTransport::new()?,
        })
    }
}

impl crate::cas::rest::CasTransport for CasReqwest {
    fn fetch_kaptcha(&mut self, url: &str) -> Result<String, CasError> {
        let body = self
            .rt
            .block_on(self.inner.get_bytes(url, 30))
            .map_err(|e| CasError::BadResponse(format!("取验证码失败：{e}")))?;
        Ok(String::from_utf8_lossy(&body).into_owned())
    }

    fn post_login(&mut self, url: &str, form: &[(&str, String)]) -> Result<String, CasError> {
        let client = self.rt.block_on(async {
            let owned: Vec<(&str, String)> = form.iter().map(|(k, v)| (*k, v.clone())).collect();
            let pairs: Vec<(&str, &str)> = owned.iter().map(|(k, v)| (*k, v.as_str())).collect();
            let resp = self
                .inner
                .client
                .post(url)
                .form(&pairs)
                .send()
                .await
                .map_err(|e| CasError::BadResponse(format!("提交登录失败：{e}")))?;
            let body = resp
                .text()
                .await
                .map_err(|e| CasError::BadResponse(format!("读登录响应失败：{e}")))?;
            Ok::<String, CasError>(body)
        })?;
        Ok(client)
    }
}

// ── sidecar（ssh 子进程）────────────────────────────────────────────────

/// 异步跑一条命令（不阻塞事件循环）；超时 = 杀进程
///
/// ⚠️ 与 Python 的 `subprocess.run` 差异：这里是**异步**的。Node 版当年特意避开
/// `spawnSync`，因为 300 秒的浏览器换发会把整个事件循环卡死。
pub async fn run_cmd_async(cmd: &[String], timeout_ms: u64) -> (String, bool) {
    use tokio::io::AsyncReadExt as _;

    let Some(program) = cmd.first() else {
        return (String::new(), false);
    };
    let mut child = match tokio::process::Command::new(program)
        .args(&cmd[1..])
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .spawn()
    {
        Ok(c) => c,
        Err(_) => return (String::new(), false),
    };
    // ⚠️ 读 stdout 必须与「等退出」**并发**：先读到 EOF 再等 wait 的话，
    //    超时判断要等到子进程自己结束才生效（sleep 5 就白等了 5 秒）。
    let mut out = child.stdout.take();
    let reader = tokio::spawn(async move {
        let mut buf = Vec::new();
        if let Some(o) = out.as_mut() {
            let _ = o.read_to_end(&mut buf).await;
        }
        String::from_utf8_lossy(&buf).into_owned()
    });

    match tokio::time::timeout(Duration::from_millis(timeout_ms), child.wait()).await {
        Ok(Ok(status)) => {
            let stdout = reader.await.unwrap_or_default();
            (stdout, status.success())
        }
        Ok(Err(_)) => {
            let stdout = reader.await.unwrap_or_default();
            (stdout, false)
        }
        // 超时：杀掉子进程，再给读端 200ms 收尾（保留已产生的输出）
        Err(_) => {
            let _ = child.kill().await;
            let stdout = tokio::time::timeout(Duration::from_millis(200), reader)
                .await
                .ok()
                .and_then(|r| r.ok())
                .unwrap_or_default();
            (stdout, false)
        }
    }
}

/// 同步包装（判据 / 非异步链路用）
pub fn run_cmd(cmd: &[String], timeout_ms: u64) -> (String, bool) {
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("runtime");
    rt.block_on(run_cmd_async(cmd, timeout_ms))
}

/// 读 sidecar cookie jar（容器名会变 ⇒ 依次试候选名）
pub fn fetch_sidecar_cookies(ssh: &str, container: &str) -> Option<PyDict> {
    for name in container_candidates(container) {
        let (stdout, _) = run_cmd(&sidecar_fetch_cmd(ssh, &name), 40_000);
        if let Some(m) = sidecar_output_cookies(&stdout) {
            return Some(m);
        }
    }
    None
}

/// 触发 sidecar 用浏览器换发（30~60s）
pub fn trigger_sidecar_session_refresh(ssh: &str, container: &str) -> bool {
    let (stdout, _) = run_cmd(&sidecar_trigger_cmd(ssh, container), 300_000);
    trigger_output_ok(&stdout)
}

/// 按 `UpstreamConfig` 验活（打最轻的接口，code 必须是数字 200）
pub fn credentials_valid(cfg: &UpstreamConfig) -> bool {
    use crate::upstream::refresh::{credentials_valid_body, credentials_valid_request};
    let mut transport = match BlockingTransport::new() {
        Ok(t) => t,
        Err(_) => return false,
    };
    let resp = transport.post(&credentials_valid_request(cfg));
    credentials_valid_body(&resp.body)
}
