//! 判据：Rust 的 `gateway/upstreamclient` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_upstreamclient_vectors.mjs` 直接 import
//! `src/gateway/upstreamclient.ts` 产出；传输全部脚本化（每步一个预置响应）。

use std::cell::RefCell;
use std::collections::VecDeque;
use std::rc::Rc;

use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, UpstreamClient, UpstreamError,
};
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;
use serde_json::Value;

const TABLE: &str = "tools/fixtures/gateway_upstreamclient_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!(
            "读不到 {TABLE}：{e}（跑 node tools/gen_gateway_upstreamclient_vectors.mjs --write）"
        )
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn load(text: &str) -> PyVal {
    py_loads(text).unwrap_or_else(|e| panic!("判据输入应能解析：{text:?}：{e:?}"))
}

fn dumps(v: &PyVal) -> String {
    py_dumps(v).expect("dumps 不该失败")
}

fn cfg_of(_v: &Value) -> UpstreamConfig {
    UpstreamConfig {
        cookie_file: "/c".into(),
        sidecar_ssh: "s".into(),
        sidecar_container: "k".into(),
        cookie: "ck".into(),
        token: "tk".into(),
        zhsuid: "z".into(),
        cas_token: "cas".into(),
        addr: "a".into(),
        model_name: "m".into(),
        api_key: None,
        timeout: 30,
        timeout_long: 60,
        timeout_long_chars: 5,
        kg_timeout: 20,
        user_nid: "u1".into(),
        trace_dir: "/tr".into(),
        school_id: "sch".into(),
        cred_source: "env".into(),
    }
}

#[derive(Debug, Clone, PartialEq)]
struct ReqLog {
    method: String,
    url: String,
    timeout: i64,
    body: Option<String>,
    headers: Vec<(String, String)>,
}

struct ScriptedNet {
    post: VecDeque<NetResponse>,
    get: VecDeque<NetResponse>,
    stream: VecDeque<NetStreamResponse>,
    log: Rc<RefCell<Vec<ReqLog>>>,
    transport_error: bool,
}

fn headers_of(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            let a = p.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

fn resp_of(v: &Value) -> NetResponse {
    NetResponse {
        status: v["status"].as_i64().unwrap(),
        headers: match v.get("headers") {
            Some(h) if h.is_array() => headers_of(h),
            _ => Vec::new(),
        },
        body: v["body"].as_str().unwrap().as_bytes().to_vec(),
    }
}

impl Net for ScriptedNet {
    fn post(&mut self, req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        self.log.borrow_mut().push(ReqLog {
            method: "post".into(),
            url: req.url.clone(),
            timeout: req.timeout,
            body: req
                .body
                .as_ref()
                .map(|b| String::from_utf8_lossy(b).into_owned()),
            headers: req.headers.clone(),
        });
        if self.transport_error {
            return Err(UpstreamError::Transport("net down".into()));
        }
        self.post
            .pop_front()
            .ok_or_else(|| UpstreamError::Transport("no scripted post".into()))
    }
    fn get(
        &mut self,
        url: &str,
        headers: &Vec<(String, String)>,
        timeout: i64,
    ) -> Result<NetResponse, UpstreamError> {
        self.log.borrow_mut().push(ReqLog {
            method: "get".into(),
            url: url.to_owned(),
            timeout,
            body: None,
            headers: headers.clone(),
        });
        self.get
            .pop_front()
            .ok_or_else(|| UpstreamError::Transport("no scripted get".into()))
    }
    fn stream(&mut self, req: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        self.log.borrow_mut().push(ReqLog {
            method: "stream".into(),
            url: req.url.clone(),
            timeout: req.timeout,
            body: req
                .body
                .as_ref()
                .map(|b| String::from_utf8_lossy(b).into_owned()),
            headers: req.headers.clone(),
        });
        self.stream
            .pop_front()
            .ok_or_else(|| UpstreamError::Transport("no scripted stream".into()))
    }
}

fn check_err(got: &UpstreamError, want: &Value, ctx: &str) {
    let want_name = want["pyName"].as_str().unwrap();
    if want_name != "?" {
        assert_eq!(got.py_name(), want_name, "{ctx}（类名）");
    }
    assert_eq!(
        got.message(),
        want["message"].as_str().unwrap(),
        "{ctx}（消息）"
    );
}

#[test]
fn upstreamclient_matches_ts() {
    let t = table();
    let scenarios = arr(&t, "scenarios");
    assert!(scenarios.len() >= 18, "场景被删了（应 ≥18）");
    for sc in scenarios {
        let label = sc["label"].as_str().unwrap();
        let post: VecDeque<NetResponse> =
            sc["post"].as_array().unwrap().iter().map(resp_of).collect();
        let get: VecDeque<NetResponse> =
            sc["get"].as_array().unwrap().iter().map(resp_of).collect();
        let stream: VecDeque<NetStreamResponse> = sc["stream"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| NetStreamResponse {
                status: v["status"].as_i64().unwrap(),
                headers: match v.get("headers") {
                    Some(h) if h.is_array() => headers_of(h),
                    _ => Vec::new(),
                },
                chunks: vec![v["body"].as_str().unwrap().as_bytes().to_vec()],
            })
            .collect();
        let net = ScriptedNet {
            post,
            get,
            stream,
            log: Rc::new(RefCell::new(Vec::new())),
            transport_error: !sc["transportError"].is_null(),
        };
        let log = net.log.clone();
        let refresh_count = Rc::new(RefCell::new(0usize));
        let refresh = if sc["refresh"].is_null() {
            None
        } else {
            let want = sc["refresh"].as_bool().unwrap();
            let cnt = refresh_count.clone();
            Some(Box::new(move |_cfg: &mut UpstreamConfig| {
                *cnt.borrow_mut() += 1;
                want
            })
                as Box<dyn FnMut(&mut UpstreamConfig) -> bool>)
        };
        let mut client = UpstreamClient::new(cfg_of(&sc["cfg"]), Box::new(net), refresh);
        let results = sc["results"].as_array().unwrap();
        for (op, want) in sc["ops"].as_array().unwrap().iter().zip(results) {
            let kind = op["op"].as_str().unwrap();
            let ctx = format!("{label} / {kind}");
            match kind {
                "listCourses" => match (client.list_courses(), want["ok"].as_bool().unwrap()) {
                    (Ok(v), true) => assert_eq!(
                        dumps(&PyVal::List(v)),
                        want["expect"].as_str().unwrap(),
                        "{ctx}"
                    ),
                    (Err(e), false) => check_err(&e, want, &ctx),
                    (Ok(_), false) => panic!("{ctx} 应失败"),
                    (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                },
                "agentOfCourse" => {
                    match (
                        client.agent_of_course(op["arg"].as_str().unwrap()),
                        want["ok"].as_bool().unwrap(),
                    ) {
                        (Ok(v), true) => {
                            let got = dumps(&v);
                            match want["expect"].as_str() {
                                Some(w) => assert_eq!(got, w, "{ctx}"),
                                None => assert_eq!(got, "null", "{ctx}"),
                            }
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                "models" => {
                    match (
                        client.models(&load(&op["arg"].to_string())),
                        want["ok"].as_bool().unwrap(),
                    ) {
                        (Ok(v), true) => {
                            assert_eq!(dumps(&v), want["expect"].as_str().unwrap(), "{ctx}")
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                "chatEvents" => {
                    let body = match load(&op["body"].to_string()) {
                        PyVal::Dict(d) => d,
                        _ => panic!("body 应是 dict"),
                    };
                    let got = client.chat_events(&body, op["timeout"].as_i64().unwrap());
                    match got {
                        Ok(evs) => {
                            let list = PyVal::List(
                                evs.into_iter()
                                    .map(|(k, t)| PyVal::List(vec![PyVal::Str(k), PyVal::Str(t)]))
                                    .collect(),
                            );
                            assert_eq!(dumps(&list), want["expect"].as_str().unwrap(), "{ctx}");
                        }
                        Err(e) => check_err(&e, want, &ctx),
                    }
                }
                "chatOnce" => {
                    let body = match load(&op["body"].to_string()) {
                        PyVal::Dict(d) => d,
                        _ => panic!("body 应是 dict"),
                    };
                    match client.chat_once(&body, op["timeout"].as_i64().unwrap()) {
                        Ok(r) => {
                            let mut d = PyDict::new();
                            d.set("answer", PyVal::Str(r.answer));
                            d.set("reasoning", PyVal::Str(r.reasoning));
                            d.set(
                                "events",
                                PyVal::List(r.events.into_iter().map(PyVal::Str).collect()),
                            );
                            assert_eq!(
                                dumps(&PyVal::Dict(d)),
                                want["expect"].as_str().unwrap(),
                                "{ctx}"
                            );
                        }
                        Err(e) => check_err(&e, want, &ctx),
                    }
                }
                "mapInfo" => {
                    // 图谱课 map_info 已迁到 gateway::kg（需要 Net）；这里保持旧签名语义
                    let e = UpstreamError::Named(
                        "NotImplementedError".into(),
                        "TS 侧尚未移植：图谱课 MapCourse 客户端".into(),
                    );
                    check_err(&e, want, &ctx);
                }
                "setCleanTime" => client.set_clean_time(op["arg"].as_str().unwrap()),
                "takeCleanTime" => {
                    let got = PyVal::Str(client.take_clean_time());
                    assert_eq!(dumps(&got), want["expect"].as_str().unwrap(), "{ctx}");
                }
                other => panic!("未知 op {other}"),
            }
        }
        assert_eq!(
            *refresh_count.borrow() as u64,
            sc["refreshCount"].as_u64().unwrap(),
            "{label}（refresh 次数）"
        );
        // 请求日志逐条对拍（Rc 共享，client 装箱后仍能取到）
        let want_reqs = sc["requests"].as_array().unwrap();
        let got = log.borrow();
        assert_eq!(got.len(), want_reqs.len(), "{label}（请求条数）");
        for (g, w) in got.iter().zip(want_reqs) {
            assert_eq!(g.method, w["method"].as_str().unwrap(), "{label}（method）");
            assert_eq!(g.url, w["url"].as_str().unwrap(), "{label}（url）");
            assert_eq!(
                g.timeout,
                w["timeout"].as_i64().unwrap(),
                "{label}（timeout）"
            );
            let want_body = w["body"].as_str().map(str::to_owned);
            assert_eq!(g.body, want_body, "{label}（body）");
            assert_eq!(g.headers, headers_of(&w["headers"]), "{label}（headers）");
        }
    }
}
