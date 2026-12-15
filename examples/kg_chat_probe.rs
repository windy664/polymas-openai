//! 一次性探针：图谱课 AI 学伴路（会建会话）。只打印长度/前缀。
use polymas::config::ProcessEnv;
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::Net;
use polymas::protocol::pyjson::py_str;
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::load_cookie_file;
use polymas::upstream::kg::{assistant_chat, assistant_uid, map_info};
use polymas::upstream::kgcrypto::fetch_enc_blob;
use polymas::upstream::refresh::apply_cookies;

fn main() {
    let mut cfg = UpstreamConfig::from_env(&ProcessEnv).expect("cfg");
    if (cfg.cookie.is_empty() || cfg.token.is_empty())
        && let Ok(m) = load_cookie_file(&cfg.cookie_file)
    {
        apply_cookies(&mut cfg, &m, &mut None);
    }
    let mut net = HttpNet::new().expect("client");
    let mut get = |url: &str| -> Result<Vec<u8>, String> {
        match net.get(url, &Vec::new(), 20) {
            Ok(r) if r.status == 200 => Ok(r.body),
            Ok(r) => Err(format!("HTTP {}", r.status)),
            Err(e) => Err(format!("{e:?}")),
        }
    };
    let blob = fetch_enc_blob(&mut get, 6).expect("blob");
    let cid = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "2116067647779602432".to_owned());
    let info = map_info(&mut net, &cfg, &blob, &cid).expect("map info");
    let map_uid = py_str(info.get("mapUid").unwrap());
    let sc = py_str(info.get("scMapUid").unwrap());
    println!(
        "uid={} map_uid={}.. sc={}..",
        assistant_uid(&cfg),
        &map_uid[..4.min(map_uid.len())],
        &sc[..4.min(sc.len())]
    );
    let model = std::env::args().nth(2).unwrap_or_else(|| "KIMI".to_owned());
    let course_name = py_str(
        info.get("mapName")
            .unwrap_or(&polymas::protocol::pyjson::PyVal::None),
    );
    match assistant_chat(
        &mut net,
        &cfg,
        &map_uid,
        &sc,
        "用一句话说明你在正常工作",
        &model,
        &course_name,
    ) {
        Ok((ans, conv)) => println!(
            "OK conv_len={} answer_len={} prefix={}",
            conv.len(),
            ans.chars().count(),
            ans.chars().take(60).collect::<String>()
        ),
        Err(e) => println!("ERR {e}"),
    }
}
