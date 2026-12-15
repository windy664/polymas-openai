//! 一次性探针：验证 `fetch_enc_blob`（RSA/PKCS1v15 方向）对真平台可用。
//! 只发一个 GET `has`，不建会话；输出只打印长度/前缀，不打印密钥包。
use polymas::gateway::net_http::HttpNet;
use polymas::gateway::upstreamclient::Net;
use polymas::upstream::kgcrypto::fetch_enc_blob;

fn main() {
    let mut net = HttpNet::new().expect("client");
    let mut get = |url: &str| -> Result<Vec<u8>, String> {
        match net.get(url, &Vec::new(), 20) {
            Ok(r) => {
                if r.status != 200 {
                    return Err(format!("HTTP {}", r.status));
                }
                Ok(r.body)
            }
            Err(e) => Err(format!("{e:?}")),
        }
    };
    match fetch_enc_blob(&mut get, 6) {
        Ok(sl) => println!(
            "OK sl_len={} sl_prefix={}",
            sl.len(),
            &sl[..sl.len().min(12)]
        ),
        Err(e) => println!("ERR {e}"),
    }
}
