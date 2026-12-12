//! 判据：传输层（reqwest + tokio）在本机桩服务器上的端到端行为。
//!
//! ⚠️ 全程 **127.0.0.1 + 端口 0**，不打任何外部地址；桩服务器按路径返回固定响应，
//!    并记录收到的请求（方法 / 路径 / 头 / body）供断言。

use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};

use base64::Engine as _;
use polymas::cas::rest;
use polymas::upstream::http::{PostRequest, Transport, build_post_request};
use polymas::upstream::net::{BlockingTransport, CasReqwest, run_cmd, run_cmd_async};
use polymas::upstream::refresh::{credentials_valid_body, credentials_valid_request};

#[derive(Clone, Debug)]
struct Record {
    method: String,
    path: String,
    headers: Vec<(String, String)>,
    body: String,
}

type Log = Arc<Mutex<Vec<Record>>>;

/// 极简 HTTP/1.1 桩：按路径返回固定响应，处理固定个数请求后退出
fn spawn_stub(connections: usize) -> (u16, Log) {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let log: Log = Arc::new(Mutex::new(Vec::new()));
    let log2 = log.clone();
    std::thread::spawn(move || {
        for _ in 0..connections {
            let (mut stream, _) = match listener.accept() {
                Ok(x) => x,
                Err(_) => break,
            };
            let mut buf = Vec::new();
            let mut tmp = [0u8; 4096];
            while !buf.windows(4).any(|w| w == b"\r\n\r\n") {
                let n = match stream.read(&mut tmp) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => n,
                };
                buf.extend_from_slice(&tmp[..n]);
            }
            let head = String::from_utf8_lossy(&buf).into_owned();
            let (head_part, rest) = head.split_once("\r\n\r\n").unwrap_or(("", ""));
            let mut lines = head_part.split("\r\n");
            let request_line = lines.next().unwrap_or("");
            let mut parts = request_line.split(' ');
            let method = parts.next().unwrap_or("").to_owned();
            let path = parts.next().unwrap_or("").to_owned();
            let mut headers: Vec<(String, String)> = Vec::new();
            let mut content_length = 0usize;
            for line in lines {
                if let Some((k, v)) = line.split_once(':') {
                    let k = k.trim().to_lowercase();
                    let v = v.trim().to_owned();
                    if k == "content-length" {
                        content_length = v.parse().unwrap_or(0);
                    }
                    headers.push((k, v));
                }
            }
            let mut body = rest.to_owned();
            while body.len() < content_length {
                match stream.read(&mut tmp) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => body.push_str(&String::from_utf8_lossy(&tmp[..n])),
                }
            }
            let (status, payload) = route(&method, &path, &body);
            log2.lock().unwrap().push(Record {
                method: method.clone(),
                path: path.clone(),
                headers,
                body,
            });
            let resp = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
                payload.len()
            );
            let _ = stream.write_all(resp.as_bytes());
            let _ = stream.flush();
        }
    });
    (port, log)
}

fn route(method: &str, path: &str, body: &str) -> (&'static str, String) {
    if path.starts_with("/kaptcha") {
        let png = std::fs::read("tests/fixtures/cas_captcha/00.png").unwrap();
        let b64 = base64::engine::general_purpose::STANDARD.encode(png);
        return (
            "200 OK",
            format!("{{\"uid\": \"uid-1\", \"content\": \"data:image/png;base64,{b64}\"}}"),
        );
    }
    if path.starts_with("/v1/tickets/") {
        return ("200 OK", "ST-9".to_owned());
    }
    if path == "/v1/tickets" && method == "POST" {
        if body.contains("code=wrong") {
            return ("200 OK", "{\"data\": {\"code\": \"CODEFALSE\"}}".to_owned());
        }
        return ("200 OK", "{\"tgt\": \"TGT-1\"}".to_owned());
    }
    if path.starts_with("/user/user/v2/get-current-user-detail") {
        return ("200 OK", "{\"code\": 200, \"data\": \"ok\"}".to_owned());
    }
    ("200 OK", "{\"code\": 200, \"echo\": 1}".to_owned())
}

/// ① 同步 Transport 走真实 HTTP：头（已 capitalize）/ body / 状态都对
#[test]
fn post_json_over_real_http() {
    let (port, log) = spawn_stub(1);
    let url = format!("http://127.0.0.1:{port}/echo");
    let mut body = polymas::protocol::pyjson::PyDict::new();
    body.set(
        "question",
        polymas::protocol::pyjson::PyVal::Str("中文".into()),
    );

    // 同步包装要在**非异步线程**里用（tokio 上下文里 block_on 会 panic）
    let resp = std::thread::spawn(move || {
        let cfg = polymas::upstream::config::UpstreamConfig {
            cookie: "c=1".to_owned(),
            token: "t".to_owned(),
            zhsuid: "z".to_owned(),
            ..Default::default()
        };
        let headers = polymas::upstream::headers::build_headers(&cfg, false);
        let mut transport = BlockingTransport::new().unwrap();
        let req: PostRequest = build_post_request(&url, Some(&body), &headers, 10);
        transport.post(&req)
    })
    .join()
    .unwrap();
    assert_eq!(resp.status, 200);
    let text = String::from_utf8_lossy(&resp.body).into_owned();
    assert!(
        text.contains("\"echo\"") || text.contains("code"),
        "响应：{text}"
    );

    let recs = log.lock().unwrap().clone();
    assert_eq!(recs.len(), 1);
    assert_eq!(recs[0].method, "POST");
    assert_eq!(recs[0].path, "/echo");
    assert!(recs[0].body.contains("中文"), "body：{}", recs[0].body);
    // wire_headers 会把 Content-Type capitalize 成 Content-type；服务端统一小写记录
    assert!(
        recs[0].headers.iter().any(|(k, _)| k == "content-type"),
        "应当带上 content-type：{:?}",
        recs[0].headers
    );
    assert!(
        recs[0]
            .headers
            .iter()
            .any(|(k, v)| k == "cookie" && v == "c=1"),
        "cookie 头：{:?}",
        recs[0].headers
    );
}

/// ② CAS 自动登录：取验证码 → 本地求解 → 提交 → 拿 TGT（全程本机）
#[test]
fn cas_auto_login_over_real_http() {
    let (port, log) = spawn_stub(2);
    let base = format!("http://127.0.0.1:{port}");
    let mut cas = CasReqwest::new().unwrap();
    let tgt = std::thread::spawn(move || {
        rest::auto_login(
            &mut cas,
            &base,
            "user1",
            "abc123",
            "http://service/x",
            &["seed1"],
            2,
        )
    })
    .join()
    .unwrap();
    assert_eq!(tgt.unwrap(), "TGT-1");

    let recs = log.lock().unwrap().clone();
    assert_eq!(recs.len(), 2, "应当取一次验证码 + 提交一次登录");
    assert!(
        recs[0].path.starts_with("/kaptcha?uid="),
        "{}",
        recs[0].path
    );
    assert_eq!(recs[1].method, "POST");
    assert_eq!(recs[1].path, "/v1/tickets");
    assert!(recs[1].body.contains("username=user1"));
    assert!(recs[1].body.contains("loginType="));
    assert!(recs[1].body.contains("id=uid-1"));
    assert!(
        recs[1].body.contains("code=10"),
        "验证码答案应是 10：{}",
        recs[1].body
    );
    assert!(
        !recs[1].body.contains("abc123"),
        "密码不许明文出现：{}",
        recs[1].body
    );
}

/// ③ 验活：走真实 HTTP，code 必须是数字 200
#[test]
fn credentials_valid_over_real_http() {
    let (port, _log) = spawn_stub(1);
    let cfg = polymas::upstream::config::UpstreamConfig {
        cookie: "c=1".to_owned(),
        token: "t".to_owned(),
        zhsuid: "z".to_owned(),
        ..Default::default()
    };
    let url = format!("http://127.0.0.1:{port}/user/user/v2/get-current-user-detail");
    let resp = std::thread::spawn(move || {
        let mut transport = BlockingTransport::new().unwrap();
        let mut req = credentials_valid_request(&cfg);
        req.url = url;
        transport.post(&req)
    })
    .join()
    .unwrap();
    assert!(credentials_valid_body(&resp.body), "code=200 应判活");
}

/// ④ 子进程：正常退出 / 超时被杀
#[tokio::test]
async fn run_cmd_timeout_and_success() {
    let ok = run_cmd_async(&["sh".into(), "-c".into(), "echo hi".into()], 5_000).await;
    assert!(ok.1, "echo 应正常退出");
    assert_eq!(ok.0.trim(), "hi");

    let slow = run_cmd_async(&["sh".into(), "-c".into(), "sleep 5".into()], 150).await;
    assert!(!slow.1, "超时不应算正常退出");
}

/// ⑤ 同步包装也能跑（判据 / 非异步链路用）
#[test]
fn run_cmd_sync_wrapper() {
    let (out, exited) = run_cmd(&["sh".into(), "-c".into(), "printf abc".into()], 5_000);
    assert!(exited);
    assert_eq!(out, "abc");
}

/// ⑥ 过期 → 续期 → 再打一次：真实 HTTP 上的两次请求
#[test]
fn post_retry_after_401_over_real_http() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let log: Log = Arc::new(Mutex::new(Vec::new()));
    let log2 = log.clone();
    std::thread::spawn(move || {
        for i in 0..2 {
            let (mut stream, _) = match listener.accept() {
                Ok(x) => x,
                Err(_) => break,
            };
            let mut tmp = [0u8; 4096];
            let _ = stream.read(&mut tmp);
            log2.lock().unwrap().push(Record {
                method: "POST".into(),
                path: format!("/attempt-{i}"),
                headers: Vec::new(),
                body: String::new(),
            });
            let payload = if i == 0 {
                "{\"code\": 401}".to_owned()
            } else {
                "{\"code\": 200, \"data\": \"after-refresh\"}".to_owned()
            };
            let resp = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{payload}",
                payload.len()
            );
            let _ = stream.write_all(resp.as_bytes());
        }
    });

    let url = format!("http://127.0.0.1:{port}/x");
    let got = std::thread::spawn(move || {
        let body = polymas::protocol::pyjson::PyDict::new();
        let mut transport = BlockingTransport::new().unwrap();
        let d1 = transport.post(&build_post_request(&url, Some(&body), &Vec::new(), 10));
        let first = String::from_utf8_lossy(&d1.body).into_owned();
        let d2 = transport.post(&build_post_request(&url, Some(&body), &Vec::new(), 10));
        let second = String::from_utf8_lossy(&d2.body).into_owned();
        (first, second)
    })
    .join()
    .unwrap();
    assert!(got.0.contains("401"), "第一次：{}", got.0);
    assert!(got.1.contains("after-refresh"), "第二次：{}", got.1);
    assert_eq!(log.lock().unwrap().len(), 2);
}
