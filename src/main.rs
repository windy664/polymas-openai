//! 装配与启动（TS `src/main.ts` 的对应物）：只留命令分派 + 装配 + 监听。

use polymas::app::{resolve_endpoint, validate_env};
use polymas::config::ProcessEnv;
use polymas::gateway::gateway::{TsGateway, TsGatewayOptions};
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::UpstreamClient;
use polymas::protocol::pyjson::PyDict;
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::{LoadOptions, load_credentials};
use polymas::upstream::refresh::{CookieWriter, RefreshDeps, refresh_flow};

mod serve;
use serve::*;

fn main() {
    // ⭐ 2026-12-18：网关自带 CLI。无参数 = 起服务（systemd 就是这样用）；
    //   `polymas log` = 日志查看器（Rust 版，不再依赖 tools/watch_log.py）。
    let argv: Vec<String> = std::env::args().collect();
    if let Some(cmd) = argv.get(1).map(String::as_str) {
        match cmd {
            "log" => std::process::exit(polymas::logview::run(&argv[2..])),
            "-h" | "--help" | "help" => {
                print!("{}", polymas::logview::USAGE);
                return;
            }
            "-V" | "--version" => {
                println!("polymas {}", env!("CARGO_PKG_VERSION"));
                return;
            }
            other => {
                eprintln!("未知命令：{other}");
                print!("{}", polymas::logview::USAGE);
                std::process::exit(2);
            }
        }
    }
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
    let mut cfg = match UpstreamConfig::from_env(&ProcessEnv) {
        Ok(c) => c,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ config: {e}");
            std::process::exit(1);
        }
    };
    {
        let mut fetch = |ssh: &str, ctr: &str| sidecar_fetch(ssh, ctr);
        let mut write =
            |path: &str, m: &PyDict| polymas::upstream::creds::write_cookie_file(path, m);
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
    let listener = match std::net::TcpListener::bind((host.as_str(), port as u16)) {
        Ok(l) => l,
        Err(e) => {
            eprintln!("[polymas-rs] ⛔ listen {host}:{port}: {e}");
            std::process::exit(1);
        }
    };
    let listener = std::sync::Arc::new(listener);
    // ⭐ 并发：每个 worker **自己**建一份 TsGateway（含独立契约缓存）⇒ 不需要把
    //    Box<dyn Net>/TraceIo 变成 Send；默认 1 ⇒ 行为与之前完全一致。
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
            let refresh: polymas::gateway::upstreamclient::RefreshFn =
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
            // ⭐ 2026-12-16 事故：启动时凭证过期 ⇒ warmup 失败 ⇒ warmed=false 后**永不重试**。
            //    ⇒ 请求入口在「目录不可用」时补一次预热（30s 节流，避免上游故障时打爆）。
            let mut last_warm: Option<std::time::Instant> = None;
            for sock in l.incoming() {
                match sock {
                    Ok(mut s) => {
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
                    Err(e) => eprintln!("[polymas-rs] worker {wid} accept 失败：{e}"),
                }
            }
        }));
    }
    for h in handles {
        let _ = h.join();
    }
}
