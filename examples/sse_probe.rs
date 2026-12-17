//! 调研探针：把上游 SSE 的**原始事件序列**按时间打印出来（找「搜索/知识库」阶段）。
//!
//! 用法：`cargo run --release --example sse_probe -- <appCode> [问题]`
//! 只打印事件名 / 到达时刻 / 文本前缀，不落盘。
use std::time::Instant;

use polymas::config::ProcessEnv;
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::Net;
use polymas::gateway::upstreamclient::{StreamItem, UpstreamClient};
use polymas::protocol::pyjson::{PyDict, PyVal};
use polymas::upstream::body::{ChatBodyInput, build_chat_body};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::consts::{CHAT_PATH, CLOUD_API};
use polymas::upstream::creds::load_cookie_file;
use polymas::upstream::headers::build_headers;
use polymas::upstream::http::PostRequest;
use polymas::upstream::refresh::apply_cookies;

struct E;
impl polymas::config::Env for E {
    fn get(&self, _k: &str) -> Option<String> {
        None
    }
}

fn main() {
    let mut cfg = UpstreamConfig::from_env(&ProcessEnv).expect("cfg");
    if (cfg.cookie.is_empty() || cfg.token.is_empty())
        && let Ok(m) = load_cookie_file(&cfg.cookie_file)
    {
        apply_cookies(&mut cfg, &m, &mut None);
    }
    let app = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "YGDPffRC7I".to_owned());
    let q = std::env::args()
        .nth(2)
        .unwrap_or_else(|| "这门课的考核方式是什么？".to_owned());
    let user_nid = cfg.user_nid.clone();
    let model = "deepseek-v4.1-flash".to_owned();
    let mut up = UpstreamClient::new(cfg, Box::new(HttpNet::new().expect("net")), None);
    let built = build_chat_body(
        &ChatBodyInput {
            app_code: app.clone(),
            question: q.clone(),
            model: model.clone(),
            user_nid,
            clean_time: Some(String::new()),
            now: 1797600000,
            rand: "1234567890".to_owned(),
            file_ids: Vec::new(),
        },
        &E,
    );
    let body: PyDict = built.body;
    if std::env::args().nth(3).as_deref() == Some("raw") {
        let req = PostRequest {
            url: format!("{CLOUD_API}{CHAT_PATH}"),
            headers: build_headers(&cfg_for_raw(), true),
            body: Some(built.json.clone().into_bytes()),
            timeout: 180,
        };
        let mut net = HttpNet::new().expect("net");
        let t0 = Instant::now();
        match net.stream_reader(&req, 180) {
            Ok(mut start) => loop {
                match start.reader.next_chunk() {
                    Ok(Some(c)) => {
                        let t = String::from_utf8_lossy(&c);
                        println!(
                            "{:6}ms  chunk {}B {:?}",
                            t0.elapsed().as_millis(),
                            c.len(),
                            t.chars().take(300).collect::<String>()
                        );
                    }
                    Ok(None) => break,
                    Err(e) => {
                        println!("{:6}ms  ERR {:?}", t0.elapsed().as_millis(), e);
                        break;
                    }
                }
            },
            Err(e) => println!("send ERR {e:?}"),
        }
        println!("raw 总耗时 {}ms", t0.elapsed().as_millis());
        return;
    }

    let t0 = Instant::now();
    let mut kinds: Vec<String> = Vec::new();
    up.chat_events_stream(&body, 180, 180, &mut |item| {
        let ms = t0.elapsed().as_millis();
        match item {
            StreamItem::Idle => {
                println!("{ms:6}ms  <idle>");
            }
            StreamItem::Event((k, t)) => {
                kinds.push(k.clone());
                let head: String = t.chars().take(60).collect();
                println!("{ms:6}ms  {k:16} len={:5} {:?}", t.chars().count(), head);
            }
        }
        Ok(true)
    })
    .expect("stream");
    println!("--- 事件名顺序 ---");
    println!("{}", kinds.join(" → "));
    println!("总耗时 {}ms", t0.elapsed().as_millis());
    // 避免未使用告警
    let _ = PyVal::None;
}

fn cfg_for_raw() -> UpstreamConfig {
    let mut cfg = UpstreamConfig::from_env(&ProcessEnv).expect("cfg");
    if (cfg.cookie.is_empty() || cfg.token.is_empty())
        && let Ok(m) = load_cookie_file(&cfg.cookie_file)
    {
        apply_cookies(&mut cfg, &m, &mut None);
    }
    cfg
}
