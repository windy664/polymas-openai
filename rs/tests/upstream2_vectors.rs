//! 判据：Rust 的 http / creds 必须与 **TS 实现**逐条一致。

use base64::Engine as _;
use polymas::protocol::pyjson::{PyNum, PyVal, py_dumps, py_loads};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::creds::{
    CredsError, LoadOptions, cookie_value, fill_from_mapping, join_cookie_string, jwt_field,
    load_credentials, parse_cookie_file, uinfo_field,
};
use polymas::upstream::headers::build_headers;
use polymas::upstream::http::{
    HttpResponse, PostRequest, Transport, build_post_request, is_auth_expired, json_or_sse,
    post_json,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/upstream2_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_upstream2_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn hex_decode(s: &str) -> Vec<u8> {
    let mut out = Vec::new();
    let b = s.as_bytes();
    let mut i = 0;
    while i + 1 < b.len() {
        let hi = (b[i] as char).to_digit(16).unwrap() as u8;
        let lo = (b[i + 1] as char).to_digit(16).unwrap() as u8;
        out.push((hi << 4) | lo);
        i += 2;
    }
    out
}

fn cfg_from(v: &Value) -> UpstreamConfig {
    let s = |k: &str| v.get(k).and_then(|x| x.as_str()).unwrap_or("").to_owned();
    UpstreamConfig {
        cookie_file: s("cookieFile"),
        sidecar_ssh: s("sidecarSsh"),
        sidecar_container: s("sidecarContainer"),
        cookie: s("cookie"),
        token: s("token"),
        zhsuid: s("zhsuid"),
        cas_token: s("casToken"),
        addr: s("addr"),
        model_name: s("modelName"),
        api_key: v
            .get("apiKey")
            .and_then(|x| x.as_str())
            .map(|x| x.to_owned()),
        timeout: v.get("timeout").and_then(|x| x.as_i64()).unwrap_or(120),
        timeout_long: v.get("timeoutLong").and_then(|x| x.as_i64()).unwrap_or(600),
        timeout_long_chars: v
            .get("timeoutLongChars")
            .and_then(|x| x.as_i64())
            .unwrap_or(60000),
        kg_timeout: v.get("kgTimeout").and_then(|x| x.as_i64()).unwrap_or(600),
        user_nid: s("userNid"),
        trace_dir: s("traceDir"),
        school_id: s("schoolId"),
        cred_source: s("credSource"),
    }
}

fn cfg_dump(c: &UpstreamConfig) -> Value {
    serde_json::json!({
        "cookie": c.cookie,
        "token": c.token,
        "zhsuid": c.zhsuid,
        "casToken": c.cas_token,
        "userNid": c.user_nid,
        "schoolId": c.school_id,
        "credSource": c.cred_source,
    })
}

fn dump_val(v: &PyVal) -> String {
    py_dumps(v).unwrap()
}

// ── http ────────────────────────────────────────────────────────────────

#[test]
fn post_request_matches_ts() {
    let t = table();
    for c in t["posts"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let cfg = cfg_from(&c["cfg"]);
        let sse = c["sse"].as_bool().unwrap();
        let headers = build_headers(&cfg, sse);
        let body = c["body_json"].as_str().map(|j| py_loads(j).unwrap());
        let body_dict = body.as_ref().and_then(|v| v.as_dict().cloned());
        let req: PostRequest = build_post_request(
            c["url"].as_str().unwrap(),
            body_dict.as_ref(),
            &headers,
            c["timeout"].as_i64().unwrap(),
        );
        assert_eq!(req.url, c["expect"]["url"].as_str().unwrap(), "{id}：url");
        let want_headers: Vec<(String, String)> = c["expect"]["headers"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let a = p.as_array().unwrap();
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        assert_eq!(req.headers, want_headers, "{id}：headers");
        match (req.body.as_deref(), c["expect"]["body_hex"].as_str()) {
            (Some(got), Some(want)) => assert_eq!(got, &hex_decode(want)[..], "{id}：body"),
            (None, None) => {}
            _ => panic!("{id}：body 有无不一致"),
        }
        assert_eq!(
            req.timeout,
            c["expect"]["timeout"].as_i64().unwrap(),
            "{id}：timeout"
        );
    }
}

#[test]
fn is_auth_expired_matches_ts() {
    let t = table();
    for c in t["expired"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let v = py_loads(c["input"].as_str().unwrap()).unwrap();
        assert_eq!(is_auth_expired(&v), c["expired"].as_bool().unwrap(), "{id}");
    }
}

#[test]
fn json_or_sse_matches_ts() {
    let t = table();
    for c in t["sse_inputs"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let raw = c["raw"].as_str().unwrap();
        let got = json_or_sse(Some(raw.as_bytes()));
        assert_eq!(
            dump_val(&PyVal::Dict(got)),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

struct Stub {
    bodies: Vec<Vec<u8>>,
    calls: usize,
}

impl Transport for Stub {
    fn post(&mut self, _req: &PostRequest) -> HttpResponse {
        let i = self.calls.min(self.bodies.len() - 1);
        self.calls += 1;
        HttpResponse {
            status: 200,
            headers: Vec::new(),
            body: self.bodies[i].clone(),
        }
    }
}

#[test]
fn post_json_matches_ts() {
    let t = table();
    for c in t["post_json"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let bodies: Vec<Vec<u8>> = c["bodies"]
            .as_array()
            .unwrap()
            .iter()
            .map(|b| b.as_str().unwrap().as_bytes().to_vec())
            .collect();
        let mut stub = Stub { bodies, calls: 0 };
        let cfg = UpstreamConfig::default();
        let body = polymas::protocol::pyjson::PyDict::new();
        let refresh_flag = c["refresh"].as_bool().unwrap();
        let mut refresh = || refresh_flag;
        let got = post_json(
            &cfg,
            "/user/x",
            &body,
            &mut stub,
            if refresh_flag {
                Some(&mut refresh)
            } else {
                None
            },
        );
        assert_eq!(dump_val(&got), c["expect"].as_str().unwrap(), "{id}");
    }
}

// ── creds ───────────────────────────────────────────────────────────────

#[test]
fn cookie_value_matches_ts() {
    let t = table();
    for c in t["cookies"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        assert_eq!(
            cookie_value(c["cookie"].as_str().unwrap(), c["name"].as_str().unwrap()),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

/// 表里只存 payload ⇒ 这里自己拼 token（base64url(payload) 与 TS 的拼法一致）
fn jwt_from_payload(payload_json: &str, dots: usize) -> String {
    let b64 = base64::engine::general_purpose::STANDARD.encode(payload_json.as_bytes());
    let p = b64
        .replace('+', "-")
        .replace('/', "_")
        .trim_end_matches('=')
        .to_owned();
    ["hdr", p.as_str(), "sig"][..=dots.min(2)].join(".")
}

#[test]
fn jwt_field_matches_ts() {
    let t = table();
    for c in t["jwt"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let token = match c["payload"].as_str() {
            Some(p) => jwt_from_payload(p, 2),
            None => c["literal"].as_str().unwrap().to_owned(),
        };
        assert_eq!(
            jwt_field(&token, c["field"].as_str().unwrap()),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

#[test]
fn uinfo_field_matches_ts() {
    let t = table();
    for c in t["uinfo"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let got = uinfo_field(c["uinfo"].as_str().unwrap(), c["field"].as_str().unwrap());
        match c["err"].as_str() {
            Some("non_dict_payload") => {
                assert_eq!(got, Err(CredsError::NonDictPayload), "{id}：应抛非 dict")
            }
            _ => assert_eq!(got.unwrap(), c["out"].as_str().unwrap(), "{id}"),
        }
    }
}

#[test]
fn parse_cookie_file_matches_ts() {
    let t = table();
    for c in t["cookie_files"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let bytes: Vec<u8> = match c["raw"].as_str() {
            Some(s) => s.as_bytes().to_vec(),
            None => vec![0xff, 0xfe],
        };
        let got = parse_cookie_file(&bytes);
        match c["err"].as_str() {
            Some("unhashable") => {
                assert_eq!(got, Err(CredsError::UnhashableName), "{id}：应抛 TypeError");
            }
            _ => {
                let d = got.expect("不该报错");
                assert_eq!(
                    dump_val(&PyVal::Dict(d)),
                    c["expect"].as_str().unwrap(),
                    "{id}"
                );
            }
        }
    }
}

#[test]
fn join_cookie_string_matches_ts() {
    let t = table();
    for c in t["join"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let m = py_loads(&serde_json::to_string(&c["input"]).unwrap()).unwrap();
        assert_eq!(
            join_cookie_string(m.as_dict().unwrap()),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

#[test]
fn fill_from_mapping_matches_ts() {
    let t = table();
    for c in t["fill"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let mut cfg = cfg_from(&c["cfg"]);
        // ⚠️ mapping 存的是 pyDumps 字符串（经 serde_json 会丢插入序 ⇒ cookie 串顺序会变）
        let m = py_loads(c["mapping_json"].as_str().unwrap()).unwrap();
        let mut school = || "school-1".to_owned();
        fill_from_mapping(&mut cfg, m.as_dict().unwrap(), Some(&mut school));
        // 表里是 TS 的 JSON 字符串 ⇒ 解析成 Value 再比（键序无关）
        let want: Value = serde_json::from_str(c["expect"].as_str().unwrap()).unwrap();
        assert_eq!(cfg_dump(&cfg), want, "{id}：cfg 不一致");
    }
}

#[test]
fn load_credentials_matches_ts() {
    let t = table();
    for c in t["load"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let mut cfg = cfg_from(&c["cfg"]);
        let stub = c["stub"].as_str().unwrap();
        // 用临时文件模拟「本地 cookie 文件」这一层
        let tmp = std::env::temp_dir().join(format!("polymas-creds-{id}.json"));
        if stub == "file" {
            std::fs::write(&tmp, br#"{"ai-poly": "tf", "aic-zhs-u": "zf"}"#).unwrap();
            cfg.cookie_file = tmp.to_string_lossy().into_owned();
        } else {
            cfg.cookie_file = format!("/nonexistent/{id}.json");
        }
        let mut sidecar = |_: &str, _: &str| -> Option<polymas::protocol::pyjson::PyDict> {
            let m = py_loads(r#"{"ai-poly": "ts", "aic-zhs-u": "zs"}"#).unwrap();
            m.as_dict().cloned()
        };
        let mut write_cb = |_: &str, _: &polymas::protocol::pyjson::PyDict| {};
        let mut school = || "school-1".to_owned();
        let opts = match stub {
            "sidecar" => LoadOptions {
                fetch_sidecar: Some(&mut sidecar),
                write_cookie_file: Some(&mut write_cb),
                fetch_school_id: Some(&mut school),
            },
            "none" => LoadOptions {
                fetch_sidecar: None,
                write_cookie_file: None,
                fetch_school_id: Some(&mut school),
            },
            _ => LoadOptions {
                fetch_sidecar: None,
                write_cookie_file: None,
                fetch_school_id: Some(&mut school),
            },
        };
        let got = load_credentials(&mut cfg, opts);
        // 三级都拿不到 ⇒ 期望是 Err（文案逐字比）
        if c["expect_cfg"].is_null() {
            let want_msg = c["message"].as_str().unwrap();
            match got {
                Err(CredsError::Missing(m)) => {
                    // 文案里带的是**本机临时路径**，只比固定段落
                    assert!(m.starts_with("拿不到 polymas 凭证"), "{id}：失败文案开头");
                    assert!(m.contains("三条路任选其一"), "{id}：失败文案内容");
                    assert!(
                        m.contains("sidecar@host:ct"),
                        "{id}：失败文案要带 sidecar 目标"
                    );
                    let _ = want_msg;
                }
                other => panic!("{id}：应失败，实得 {other:?}"),
            }
            let _ = std::fs::remove_file(&tmp);
            continue;
        }
        match c["message"].as_str() {
            Some(want_msg) => {
                let (msg, src) = got.expect("应当成功");
                // 失败文案里含临时路径 ⇒ 只比固定部分
                if id == "missing" {
                    assert_eq!(msg, want_msg, "{id}：失败文案");
                } else {
                    // ⚠️ 按**字符**取前缀：message 里有中文，按字节切会 panic
                    let head: String = want_msg.chars().take(8).collect();
                    assert!(msg.starts_with(&head), "{id}：message 前缀");
                }
                if let Some(src_want) = c["credSource"].as_str() {
                    // ⚠️ file 这一层的 credSource 里带临时路径（两边路径必然不同）⇒ 只比前缀
                    if src_want.starts_with("file:") {
                        assert!(src.starts_with("file:"), "{id}：credSource 前缀（{src}）");
                    } else {
                        assert_eq!(src, src_want, "{id}：credSource");
                    }
                }
                if let Some(exp) = c["expect_cfg"].as_object() {
                    let got_cfg = cfg_dump(&cfg);
                    for (k, v) in exp {
                        assert_eq!(&got_cfg[k], v, "{id}：cfg.{k}");
                    }
                }
            }
            None => panic!("{id}：表里缺 message"),
        }
        let _ = std::fs::remove_file(&tmp);
    }
}

/// 数值与字符串的 401 都算过期，且 401.0 也命中（Python == 语义）
#[test]
fn auth_expired_numeric_semantics() {
    let d = |code: &str| {
        let mut m = polymas::protocol::pyjson::PyDict::new();
        m.set("code", PyVal::Num(PyNum::new(code)));
        PyVal::Dict(m)
    };
    assert!(is_auth_expired(&d("401")));
    assert!(is_auth_expired(&d("401.0")), "Python 的 == 让 401.0 也命中");
    assert!(!is_auth_expired(&d("4010")));
    assert!(
        !is_auth_expired(&PyVal::Num(PyNum::new("401"))),
        "非 dict 一律 false"
    );
}
