//! reqwest 的真实传输层（替换 `NotWiredNet`）。
//!
//! ⚠️ 网关其余部分全是**同步**的（`Net` trait 也是同步）⇒ 这里用 `reqwest::blocking`。
//!    调用方必须保证在**非 async** 线程里调用（`main.rs` 的监听壳就是 std 阻塞 socket）。
//!
//! ⚠️ `stream()` 目前把整个响应读成一个 chunk：`StreamGateway` 消费的是
//!    `Vec<StreamEvent>`，逐块语义在上层坍缩成一次性解析；真正的逐字节流式
//!    留给监听壳的 sink（见 docs §9.5.68 的诚实边界）。

use std::time::Duration;

use reqwest::blocking::Client;

use super::upstreamclient::{
    Net, NetResponse, NetStreamResponse, StreamReader, StreamStart, UpstreamError,
};
use crate::upstream::headers::HeaderList;
use crate::upstream::http::PostRequest;

pub struct HttpNet {
    client: Client,
}

fn dur(timeout: i64) -> Duration {
    Duration::from_secs(timeout.max(1) as u64)
}

fn map_err(e: reqwest::Error) -> UpstreamError {
    if e.is_timeout() {
        UpstreamError::Timeout(e.to_string())
    } else {
        UpstreamError::Transport(e.to_string())
    }
}

/// 流式请求**等响应头**的上限（秒）。
///
/// ⚠️ reqwest blocking 的默认超时是 **30 秒**（源码 `Timeout(Some(30s))`）。
/// 2026-12-16 事故：`stream_reader` 新建 client 时没设 `.timeout()` ⇒ 上游首字
/// 超过 30s 的请求一律被砍成 `ms=30002`，客户端只看到 `upstream error`。
///
/// 取值：跟随请求超时（长 prompt 是 600s），但**封顶 180s** —— 再长就会
/// 把单 worker 卡死（客户端也早就放弃了）。
pub fn stream_first_byte_timeout(req_timeout: i64) -> i64 {
    req_timeout.clamp(1, 180)
}

fn headers_of(resp: &reqwest::blocking::Response) -> HeaderList {
    let mut out: HeaderList = Vec::new();
    for (k, v) in resp.headers().iter() {
        out.push((
            k.as_str().to_owned(),
            String::from_utf8_lossy(v.as_bytes()).into_owned(),
        ));
    }
    out
}

impl HttpNet {
    pub fn new() -> Result<Self, String> {
        let client = Client::builder()
            .build()
            .map_err(|e| format!("reqwest client: {e}"))?;
        Ok(Self { client })
    }
}

struct HttpReader {
    resp: reqwest::blocking::Response,
}

impl StreamReader for HttpReader {
    fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
        use std::io::Read;
        let mut buf = [0u8; 8192];
        match self.resp.read(&mut buf) {
            Ok(0) => Ok(None),
            Ok(n) => Ok(Some(buf[..n].to_vec())),
            Err(e) if e.kind() == std::io::ErrorKind::TimedOut => {
                Err(UpstreamError::Timeout(e.to_string()))
            }
            Err(e) => Err(UpstreamError::Transport(e.to_string())),
        }
    }
}

impl Net for HttpNet {
    fn post(&mut self, req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        let mut rb = self.client.post(&req.url).timeout(dur(req.timeout));
        for (k, v) in &req.headers {
            rb = rb.header(k.as_str(), v.as_str());
        }
        if let Some(b) = &req.body {
            rb = rb.body(b.clone());
        }
        let resp = rb.send().map_err(map_err)?;
        let status = resp.status().as_u16() as i64;
        let headers = headers_of(&resp);
        let body = resp.bytes().map_err(map_err)?.to_vec();
        Ok(NetResponse {
            status,
            headers,
            body,
        })
    }

    fn get(
        &mut self,
        url: &str,
        headers: &HeaderList,
        timeout: i64,
    ) -> Result<NetResponse, UpstreamError> {
        let mut rb = self.client.get(url).timeout(dur(timeout));
        for (k, v) in headers {
            rb = rb.header(k.as_str(), v.as_str());
        }
        let resp = rb.send().map_err(map_err)?;
        let status = resp.status().as_u16() as i64;
        let headers = headers_of(&resp);
        let body = resp.bytes().map_err(map_err)?.to_vec();
        Ok(NetResponse {
            status,
            headers,
            body,
        })
    }

    fn stream(&mut self, req: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        let r = self.post(req)?;
        Ok(NetStreamResponse {
            status: r.status,
            headers: r.headers,
            chunks: vec![r.body],
        })
    }

    fn stream_reader(
        &mut self,
        req: &PostRequest,
        read_timeout: i64,
    ) -> Result<StreamStart, UpstreamError> {
        // ⚠️ 流式**不能**用总超时（长回答会被砍）。
        // ⚠️ reqwest 0.12 的 **blocking** ClientBuilder 没有 read_timeout ⇒ 无法在上游
        //    静默时主动醒来发 keepalive（Idle 目前只有判据桩会发）。见 docs §9.5.75。
        let _ = read_timeout;
        // ⭐ 必须显式设：否则是 reqwest blocking 的默认 30s（见 stream_first_byte_timeout）
        let client = Client::builder()
            .timeout(dur(stream_first_byte_timeout(req.timeout)))
            .build()
            .map_err(|e| UpstreamError::Transport(e.to_string()))?;
        let mut rb = client.post(&req.url);
        for (k, v) in &req.headers {
            rb = rb.header(k.as_str(), v.as_str());
        }
        if let Some(body) = &req.body {
            rb = rb.body(body.clone());
        }
        let resp = rb.send().map_err(map_err)?;
        let status = resp.status().as_u16() as i64;
        let headers = headers_of(&resp);
        Ok(StreamStart {
            status,
            headers,
            reader: Box::new(HttpReader { resp }),
        })
    }
}
