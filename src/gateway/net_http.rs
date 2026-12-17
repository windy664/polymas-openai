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

/// 流式请求的**总时长**上限（秒）。
///
/// ⚠️ `reqwest::blocking` 的 `.timeout()` 是**整个请求**（含读完 body）的上限，
/// **不是**「等响应头」。两起事故都是用它时算错了口径：
/// - 2026-12-16：没显式设 ⇒ 用 reqwest 默认 30s ⇒ 首字 >30s 的请求全被砍；
/// - 2026-12-17：设成 `clamp(1,180)` ⇒ 把「首字 140~150s、总时长 >180s」的
///   长请求全砍掉（实测 `ms=180008`，而前一天同类请求成功跑过 1332s）。
///
/// 现在固定 30 分钟：
/// - 生产实测**最长成功 1332s**（glm-5.3，22 分钟）⇒ 上限必须显著高于它；
/// - 「别让用户干等」由客户端自己的空闲看门狗（opencode/pi 15 分钟）和
///   网关心跳负责，不靠这里；
/// - 这里只做**兜底**：上游僵死时不要把唯一 worker 线程永久占住。
pub const STREAM_TOTAL_TIMEOUT_SECS: i64 = 1800;

/// 流式请求总时长上限。忽略 `POLYMAS_TIMEOUT`：后者口径是「socket 读超时」，
/// 与「整轮时长」不是一回事（reqwest blocking 也没有 read_timeout）。
pub fn stream_total_timeout() -> i64 {
    STREAM_TOTAL_TIMEOUT_SECS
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
        // ⚠️ 流式**不能用「等首字节」的超时**：要覆盖整轮（含上游检索静默 + 长回答）。
        // ⚠️ reqwest 0.12 的 **blocking** ClientBuilder 没有 read_timeout ⇒ 无法在上游
        //    静默时主动醒来发 keepalive（Idle 目前只有判据桩会发）。见 docs §9.5.75。
        let _ = read_timeout;
        // ⭐ 必须显式设：否则是 reqwest blocking 的默认 30s（见 `stream_total_timeout`）
        let client = Client::builder()
            .timeout(dur(stream_total_timeout()))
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
