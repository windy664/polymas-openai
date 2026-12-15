//! 一次性探针：图谱课 labc(6) → mapUid（不建会话）。
//! 只打印字段名与长度，不打印 cookie/密钥包。
use polymas::config::ProcessEnv;
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::Net;
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::load_cookie_file;
use polymas::upstream::kg::map_info;
use polymas::upstream::kgcrypto::fetch_enc_blob;
use polymas::upstream::refresh::apply_cookies;

fn main() {
    let mut cfg = UpstreamConfig::from_env(&ProcessEnv).expect("cfg");
    if (cfg.cookie.is_empty() || cfg.token.is_empty())
        && let Ok(m) = load_cookie_file(&cfg.cookie_file)
    {
        apply_cookies(&mut cfg, &m, &mut None);
    }
    println!(
        "cookie_len={} cas_len={} course_file={}",
        cfg.cookie.len(),
        cfg.cas_token.len(),
        cfg.cookie_file
    );
    let mut net = HttpNet::new().expect("client");
    let mut get = |url: &str| -> Result<Vec<u8>, String> {
        match net.get(url, &Vec::new(), 20) {
            Ok(r) if r.status == 200 => Ok(r.body),
            Ok(r) => Err(format!("HTTP {}", r.status)),
            Err(e) => Err(format!("{e:?}")),
        }
    };
    let blob = fetch_enc_blob(&mut get, 6).expect("blob");
    println!("blob_len={}", blob.len());
    let cid = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "2116067647779602432".to_owned());
    match map_info(&mut net, &cfg, &blob, &cid) {
        Ok(d) => {
            let mut keys: Vec<&String> = d.keys().collect();
            keys.sort();
            println!("map_info_keys={keys:?}");
            let get_len = |k: &str| {
                d.get(k)
                    .map(|v| polymas::protocol::pyjson::py_str(v).len())
                    .unwrap_or(0)
            };
            println!(
                "mapUid_len={} sc_map_uid_len={}",
                get_len("mapUid"),
                get_len("scMapUid")
            );
        }
        Err(e) => println!("ERR {e}"),
    }
}
