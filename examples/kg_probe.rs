//! 一次性探针：验证 `fetch_enc_blob`（RSA/PKCS1v15 方向）对真平台可用。
//! 只发一个 GET `has`，不建会话；不打印密钥包，只打印响应结构摘要。
use base64::Engine as _;
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::Net;
use polymas::upstream::kgcrypto::{KEY_URL_HAS, rsa_encrypt_b64};

fn main() {
    let mut net = HttpNet::new().expect("client");
    let base = std::env::var("POLYMAS_KG_HAS_URL").unwrap_or_else(|_| KEY_URL_HAS.to_owned());
    let uid = rsa_encrypt_b64("{\"module\":6}").expect("encrypt");
    let raw = base64::engine::general_purpose::STANDARD
        .decode(&uid)
        .unwrap();
    println!("uid_len={} ct_len={}", uid.len(), raw.len());
    let url = format!(
        "{}?uid={}",
        base,
        polymas::gateway::upstreamclient::encode_uri_component(&uid)
    );
    match net.get(&url, &Vec::new(), 20) {
        Ok(r) => {
            let text = String::from_utf8_lossy(&r.body);
            println!(
                "status={} body_prefix={}",
                r.status,
                &text[..text.len().min(300)]
            );
        }
        Err(e) => println!("ERR {e:?}"),
    }
}
