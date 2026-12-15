//! 判据：图谱课（mapCourse）纯函数/协议层（离线）。
use base64::Engine as _;
use std::cell::RefCell;

use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, StreamReader, StreamStart, UpstreamError,
};
use polymas::protocol::pyjson::py_dumps;
use polymas::protocol::pyjson::{PyVal, py_loads, py_str};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;
use polymas::upstream::kg::{
    KgRoute, assistant_body, assistant_conversation, assistant_stream, assistant_uid,
    kg_model_value, kg_payload, kg_route, kg_stream_dify,
};
use polymas::upstream::kgcrypto::{SELF_TEST_BLOB_HEX, hex_decode};

struct StubNet {
    get_body: Option<Vec<u8>>,
    chunks: Vec<Vec<u8>>,
    urls: RefCell<Vec<String>>,
    reqs: RefCell<Vec<PostRequest>>,
}

impl Net for StubNet {
    fn post(&mut self, _req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        unreachable!()
    }
    fn get(
        &mut self,
        url: &str,
        _h: &Vec<(String, String)>,
        _t: i64,
    ) -> Result<NetResponse, UpstreamError> {
        self.urls.borrow_mut().push(url.to_owned());
        Ok(NetResponse {
            status: 200,
            headers: Vec::new(),
            body: self.get_body.clone().unwrap_or_default(),
        })
    }
    fn stream(&mut self, _r: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        unreachable!()
    }
    fn stream_reader(&mut self, r: &PostRequest, _t: i64) -> Result<StreamStart, UpstreamError> {
        self.reqs.borrow_mut().push(PostRequest {
            url: r.url.clone(),
            headers: r.headers.clone(),
            body: r.body.clone(),
            timeout: r.timeout,
        });
        let chunks = std::mem::take(&mut self.chunks);
        struct R(std::vec::IntoIter<Vec<u8>>);
        impl StreamReader for R {
            fn next_chunk(&mut self) -> Result<Option<Vec<u8>>, UpstreamError> {
                Ok(self.0.next())
            }
        }
        Ok(StreamStart {
            status: 200,
            headers: Vec::new(),
            reader: Box::new(R(chunks.into_iter())),
        })
    }
}

fn test_blob() -> String {
    base64::engine::general_purpose::STANDARD.encode(hex_decode(SELF_TEST_BLOB_HEX).expect("hex"))
}

fn net(get_body: Option<&str>, chunks: &[&str]) -> StubNet {
    StubNet {
        get_body: get_body.map(|s| s.as_bytes().to_vec()),
        chunks: chunks.iter().map(|s| s.as_bytes().to_vec()).collect(),
        urls: RefCell::new(Vec::new()),
        reqs: RefCell::new(Vec::new()),
    }
}

#[test]
fn model_values_are_whitelisted() {
    for (code, want) in [
        ("kg-kimi", "KIMI"),
        ("kg-doubao", "豆包"),
        ("kg-tongyi", "通义千问"),
        ("kg-wenxin", "文心一言"),
        ("kg-deepseek", "DeepSeek"),
        ("kg-damingbai", "DeepSeek"),
    ] {
        assert_eq!(kg_model_value(code), Some(want), "{code}");
    }
    assert_eq!(kg_model_value("glm-5.3"), None);
}

#[test]
fn uid_comes_from_caslogc_json() {
    let mut cfg = UpstreamConfig {
        cookie: format!(
            "a=1; CASLOGC={}; b=2",
            polymas::gateway::upstreamclient::encode_uri_component(
                "{\"userId\":904964285,\"name\":\"x\"}"
            )
        ),
        ..Default::default()
    };
    assert_eq!(assistant_uid(&cfg), "904964285");
    cfg.cookie = "a=1".to_owned();
    assert_eq!(assistant_uid(&cfg), "");
}

#[test]
fn conversation_parses_sse_wrapper() {
    let cfg = UpstreamConfig {
        cookie: "CASLOGC=%7B%22userId%22%3A1%7D".to_owned(),
        ..Default::default()
    };
    let mut n = net(Some("data:{\"code\":\"200\",\"data\":\"CONV1\"}\n\n"), &[]);
    assert_eq!(assistant_conversation(&mut n, &cfg).unwrap(), "CONV1");
    assert!(n.urls.borrow()[0].contains("conversationId?userId=1"));
}

#[test]
fn body_carries_relation_model_and_conversation() {
    let b = assistant_body("M1", "S1", "问", "KIMI", "课名", "C1", "9");
    let v = py_loads(&py_dumps(&PyVal::Dict(b)).unwrap()).unwrap();
    let PyVal::Dict(d) = v else { panic!("dict") };
    assert_eq!(py_str(d.get("model").unwrap()), "KIMI");
    assert_eq!(py_str(d.get("conversationId").unwrap()), "C1");
    assert_eq!(py_str(d.get("user_id").unwrap()), "9");
    assert_eq!(py_str(d.get("courseId").unwrap()), "S1");
    let di = py_str(d.get("data_info").unwrap());
    assert!(di.contains("\"map_uid\": \"M1\""), "{di}");
    assert!(di.contains("\"sc_map_uid\": \"S1\""));
    assert!(di.contains("\"history_recores\": \"\""));
}

#[test]
fn stream_emits_text_until_end() {
    let cfg = UpstreamConfig {
        cookie: "CASLOGC=%7B%22userId%22%3A1%7D".to_owned(),
        ..Default::default()
    };
    let mut n = net(
        None,
        &[
            "event:TEXT\ndata:{\"text\":\"你\"}\n\n",
            "event:TEXT\ndata:{\"text\":\"好\"}\n\n",
            "event:END\ndata:{}\n\n",
            "event:TEXT\ndata:{\"text\":\"不该出现\"}\n\n",
        ],
    );
    let mut got = String::new();
    assistant_stream(
        &mut n,
        &cfg,
        "M1",
        "S1",
        "问",
        "KIMI",
        "课",
        "C1",
        &mut |t| {
            got.push_str(t);
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(got, "你好");
}

#[test]
fn route_defaults_to_dify_and_kg_codes_to_assistant() {
    assert!(matches!(kg_route("").unwrap(), KgRoute::Dify));
    match kg_route("kg-kimi").unwrap() {
        KgRoute::Assistant(v) => assert_eq!(v, "KIMI"),
        _ => panic!("应走 AI 学伴"),
    }
    assert!(kg_route("glm-5.3").is_err());
}

#[test]
fn dify_payload_is_kg_qa_deepseek_r1() {
    let p = kg_payload("M1", "S1", "问", "C9");
    assert_eq!(py_str(p.get("taskName").unwrap()), "kg-qa-deepseek-R1");
    assert_eq!(py_str(p.get("conversation_id").unwrap()), "C9");
    let PyVal::Dict(inputs) = p.get("inputs").unwrap() else {
        panic!("inputs")
    };
    let di = py_str(inputs.get("data_info").unwrap());
    assert!(di.contains("\"map_uid\": \"M1\""), "{di}");
    assert!(di.contains("\"top_k\": 5"));
}

#[test]
fn dify_stream_parses_events_and_returns_conversation() {
    let cfg = UpstreamConfig::default();
    let mut n = net(
        None,
        &[
            "data: {\"event\":\"workflow_started\",\"conversation_id\":\"C1\"}\n\n",
            "data: {\"event\":\"message\",\"answer\":\"你\"}\n\n",
            "data: {\"event\":\"message\",\"answer\":\"好\"}\n\n",
        ],
    );
    let mut got = String::new();
    let conv = kg_stream_dify(
        &mut n,
        &cfg,
        &test_blob(),
        "M1",
        "S1",
        "问",
        "",
        &mut |k, t| {
            assert_eq!(k, "answer");
            got.push_str(t);
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(got, "你好");
    assert_eq!(conv, "C1");
    // 请求体：secretStr + date（不是明文 payload）
    let body = String::from_utf8_lossy(n.reqs.borrow()[0].body.as_ref().unwrap()).into_owned();
    assert!(body.contains("\"secretStr\": \""));
    assert!(body.contains("\"date\": "));
    assert!(!body.contains("kg-qa-deepseek-R1"), "payload 必须整体加密");
    assert!(n.reqs.borrow()[0].url.contains("/dify/gateway/t/dify/v1"));
}

#[test]
fn dify_error_event_is_raised() {
    let cfg = UpstreamConfig::default();
    let mut n = net(
        None,
        &["data: {\"event\":\"error\",\"message\":\"boom\"}\n\n"],
    );
    let e = kg_stream_dify(
        &mut n,
        &cfg,
        &test_blob(),
        "M",
        "S",
        "q",
        "",
        &mut |_k, _t| Ok(()),
    )
    .unwrap_err();
    assert!(e.to_string().contains("boom"), "{e}");
}
