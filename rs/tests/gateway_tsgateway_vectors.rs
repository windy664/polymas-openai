//! 判据：Rust 的 `gateway` 装配层必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_tsgateway_vectors.mjs` 直接 import
//! `src/gateway/gateway.ts` 产出；上游与 trace io 全部脚本化（按 URL 路由）。

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::rc::Rc;

use polymas::gateway::gateway::{TsGateway, TsGatewayOptions};
use polymas::gateway::runtime::TraceIo;
use polymas::gateway::upstreamclient::{
    Net, NetResponse, NetStreamResponse, UpstreamClient, UpstreamError,
};
use polymas::protocol::pyjson::{PyVal, py_dumps};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::http::PostRequest;
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/gateway_tsgateway_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_gateway_tsgateway_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

type ReqLog = (String, String, i64, Option<String>);

fn dumps(v: &PyVal) -> String {
    py_dumps(v).expect("dumps 不该失败")
}

fn cfg() -> UpstreamConfig {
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
        api_key: Some("key".into()),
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

fn obj(body: &str) -> Value {
    serde_json::from_str(body).expect("桩响应应是 JSON")
}

fn resp(v: &Value) -> NetResponse {
    NetResponse {
        status: 200,
        headers: Vec::new(),
        body: serde_json::to_string(v).unwrap().into_bytes(),
    }
}

#[derive(Default)]
struct TraceState {
    files: BTreeMap<String, String>,
    dirs: Vec<String>,
}

struct MockTraceIo(Rc<RefCell<TraceState>>);

impl TraceIo for MockTraceIo {
    fn makedirs(&self, d: &str) -> Result<(), String> {
        self.0.borrow_mut().dirs.push(d.to_owned());
        Ok(())
    }
    fn exists(&self, p: &str) -> Result<bool, String> {
        Ok(self.0.borrow().files.contains_key(p))
    }
    fn getsize(&self, p: &str) -> Result<i64, String> {
        Ok(self
            .0
            .borrow()
            .files
            .get(p)
            .map(|v| v.len() as i64)
            .unwrap_or(0))
    }
    fn replace(&self, a: &str, b: &str) -> Result<(), String> {
        let old = self.0.borrow_mut().files.remove(a);
        if let Some(v) = old {
            self.0.borrow_mut().files.insert(b.to_owned(), v);
        }
        Ok(())
    }
    fn append_utf8(&self, p: &str, t: &str) -> Result<(), String> {
        self.0
            .borrow_mut()
            .files
            .entry(p.to_owned())
            .or_default()
            .push_str(t);
        Ok(())
    }
}

#[derive(Default)]
struct Counters {
    chat: usize,
}

struct GatewayNet {
    log: Rc<RefCell<Vec<ReqLog>>>,
    counters: Rc<RefCell<Counters>>,
    chat_mode: String,
    stream_timeout: bool,
}

fn courses_json() -> Value {
    serde_json::json!([
      {"courseId": "c1", "courseName": "网络空间安全导论", "courseType": "hikeAiCourse",
       "termList": [{"termId": "t1"}]},
      {"courseId": "c2", "courseName": "程序设计基础", "courseType": "hikeAiCourse",
       "termList": []},
      {"courseId": "c3", "courseName": "高等数学I(理)", "courseType": "mapCourse"},
      {"courseId": "c4", "courseName": "翻转课", "courseType": "spocCourse", "linkUrl": "u"},
      {"courseId": "c5", "courseName": "共享学伴课", "courseType": "hikeAiCourse", "termList": []}
    ])
}

fn agents_json(cid: &str) -> Value {
    if cid == "c1" {
        serde_json::json!({"appName": "助教A", "appType": "TA", "appCategory": "C", "isV5": 1})
    } else {
        serde_json::json!({"appName": "助教B", "appType": "TA2", "appCategory": "C2"})
    }
}

fn models_json(app: &str) -> Value {
    if app == "app1" {
        serde_json::json!([{"modelCode": "glm-5.3"}, {"modelCode": "qwen3.8-max"}])
    } else {
        serde_json::json!([{"modelCode": "glm-5.3"}])
    }
}

impl Net for GatewayNet {
    fn post(&mut self, req: &PostRequest) -> Result<NetResponse, UpstreamError> {
        let body_text = req
            .body
            .as_ref()
            .map(|b| String::from_utf8_lossy(b).into_owned());
        self.log.borrow_mut().push((
            "post".into(),
            req.url.clone(),
            req.timeout,
            body_text.clone(),
        ));
        let url = &req.url;
        if url.ends_with("/queryStudentCourse") {
            return Ok(resp(
                &serde_json::json!({"code": 200, "data": {"list": courses_json()}}),
            ));
        }
        if url.ends_with("/queryAgentDetail") {
            let v = obj(body_text.as_deref().unwrap_or("{}"));
            let app = v["appsCode"].as_str().unwrap_or("");
            let cid = if app == "app1" { "c1" } else { "c2" };
            return Ok(resp(&serde_json::json!({"data": agents_json(cid)})));
        }
        if url.ends_with("/agent/list") {
            return Ok(resp(&serde_json::json!({"data": [{
                "appType": "AUTO_SMART_ROBOT", "friendNid": "f1", "friendNickName": "n1"
            }]})));
        }
        Err(UpstreamError::Transport(format!("unexpected post {url}")))
    }
    fn get(
        &mut self,
        url: &str,
        _headers: &Vec<(String, String)>,
        timeout: i64,
    ) -> Result<NetResponse, UpstreamError> {
        self.log
            .borrow_mut()
            .push(("get".into(), url.to_owned(), timeout, None));
        if let Some(rest) = url.split("courseId=").nth(1) {
            let app = match rest {
                "c1" => Some("app1"),
                "c2" | "c5" => Some("app2"),
                _ => None,
            };
            return Ok(resp(&match app {
                Some(a) => serde_json::json!({"data": {"code": a}}),
                None => serde_json::json!({"data": {}}),
            }));
        }
        if let Some(rest) = url.split("appCode=").nth(1) {
            return Ok(resp(
                &serde_json::json!({"data": {"models": models_json(rest)}}),
            ));
        }
        Err(UpstreamError::Transport(format!("unexpected get {url}")))
    }
    fn stream(&mut self, req: &PostRequest) -> Result<NetStreamResponse, UpstreamError> {
        let body_text = req
            .body
            .as_ref()
            .map(|b| String::from_utf8_lossy(b).into_owned());
        self.log
            .borrow_mut()
            .push(("stream".into(), req.url.clone(), req.timeout, body_text));
        let mut c = self.counters.borrow_mut();
        c.chat += 1;
        let n = c.chat;
        if self.stream_timeout {
            return Err(UpstreamError::Timeout("timeout".into()));
        }
        let body = match self.chat_mode.as_str() {
            "badThenGood" => {
                if n == 1 {
                    "event: ANSWER\ndata: {\"text\": \"!!!\"}\n\n"
                } else {
                    "event: ANSWER\ndata: {\"text\": \"好答案\"}\n\n"
                }
            }
            "errorThenGood" => {
                if n == 1 {
                    "event: ERROR\ndata: {\"text\": \"boom\"}\n\n"
                } else {
                    "event: ANSWER\ndata: {\"text\": \"好答案\"}\n\n"
                }
            }
            "outcomplete" => "event: OUT_COMPLETE\ndata: {\"text\": \"全量答案\"}\n\n",
            "alwaysBad" => "event: ANSWER\ndata: {\"text\": \"!!!\"}\n\n",
            "eventsOnly" => {
                "event: ERROR\ndata: {\"text\": \"e1\"}\n\n\
                 event: OTHER\ndata: {\"text\": \"o\"}\n\n"
            }
            _ => {
                "event: REASONING\ndata: {\"text\": \"想\"}\n\n\
                 event: ANSWER\ndata: {\"text\": \"答\"}\n\n"
            }
        };
        Ok(NetStreamResponse {
            status: 200,
            headers: Vec::new(),
            chunks: vec![body.as_bytes().to_vec()],
        })
    }
}

fn check_err(got: &UpstreamError, want: &Value, ctx: &str) {
    let name = want["pyName"].as_str().unwrap();
    if name != "?" {
        assert_eq!(got.py_name(), name, "{ctx}（类名）");
    }
    assert_eq!(
        got.message(),
        want["message"].as_str().unwrap(),
        "{ctx}（消息）"
    );
}

#[test]
fn gateway_matches_ts() {
    let t = table();
    let scenarios = arr(&t, "scenarios");
    assert!(scenarios.len() >= 12, "场景被删了（应 ≥12）");
    for sc in scenarios {
        let label = sc["label"].as_str().unwrap();
        let log: Rc<RefCell<Vec<ReqLog>>> = Rc::new(RefCell::new(Vec::new()));
        let counters = Rc::new(RefCell::new(Counters::default()));
        let net = GatewayNet {
            log: log.clone(),
            counters: counters.clone(),
            chat_mode: sc["chatMode"].as_str().unwrap_or("").to_owned(),
            stream_timeout: sc["streamTimeout"].as_bool().unwrap(),
        };
        let up = UpstreamClient::new(cfg(), Box::new(net), None);
        let trace_state = Rc::new(RefCell::new(TraceState::default()));
        let env: BTreeMap<String, String> = sc["env"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        let mut opts = TsGatewayOptions::new(env);
        opts.now = Box::new(|| 1000.5);
        opts.rand = Box::new(|| "RND".to_owned());
        opts.trace_io = Box::new(MockTraceIo(trace_state.clone()));
        let mut gw = TsGateway::new(cfg(), up, opts);

        let results = sc["results"].as_array().unwrap();
        for (op, want) in sc["ops"].as_array().unwrap().iter().zip(results) {
            let kind = op["op"].as_str().unwrap();
            let ctx = format!("{label} / {kind}");
            match kind {
                "warmup" => match gw.warmup() {
                    Ok(()) => assert!(want["ok"].as_bool().unwrap(), "{ctx}"),
                    Err(e) => check_err(&e, want, &ctx),
                },
                "apiKey" => assert_eq!(
                    dumps(&PyVal::Str(gw.api_key())),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "splitModel" => {
                    let got = gw.split_model(op["arg"].as_str().unwrap());
                    match (got, want["ok"].as_bool().unwrap()) {
                        (Ok((a, b)), true) => {
                            let list = PyVal::List(vec![PyVal::Str(a), PyVal::Str(b)]);
                            assert_eq!(dumps(&list), want["expect"].as_str().unwrap(), "{ctx}");
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                "splitCourseOnly" => assert_eq!(
                    dumps(&PyVal::Str(
                        gw.split_course_only(op["arg"].as_str().unwrap())
                    )),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "courseModelCodes" => {
                    let list = PyVal::List(
                        gw.course_model_codes(op["arg"].as_str().unwrap())
                            .into_iter()
                            .map(PyVal::Str)
                            .collect(),
                    );
                    assert_eq!(dumps(&list), want["expect"].as_str().unwrap(), "{ctx}");
                }
                "courses" => assert_eq!(
                    dumps(&PyVal::List(gw.courses())),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "agentOfCourse" => assert_eq!(
                    dumps(&gw.agent_of_course(op["arg"].as_str().unwrap())),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "staticAliases" => assert_eq!(
                    dumps(&gw.static_aliases()),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "probedAliases" => {
                    let (aliases, codes) = gw.probed_aliases();
                    let parsed: Value =
                        serde_json::from_str(want["expect"].as_str().unwrap()).unwrap();
                    let w = &parsed;
                    assert_eq!(
                        dumps(&aliases),
                        w["aliases"].as_str().unwrap(),
                        "{ctx}（aliases）"
                    );
                    let want_codes: Vec<&str> = w["codes"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| x.as_str().unwrap())
                        .collect();
                    assert_eq!(codes, want_codes, "{ctx}（codes）");
                }
                "upstreamModels" => {
                    match (
                        gw.upstream_models(op["arg"].as_str().unwrap()),
                        want["ok"].as_bool().unwrap(),
                    ) {
                        (Ok(v), true) => {
                            assert_eq!(
                                dumps(&PyVal::List(v)),
                                want["expect"].as_str().unwrap(),
                                "{ctx}"
                            )
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                "resolve" => match (
                    gw.resolve(op["arg"].as_str().unwrap()),
                    want["ok"].as_bool().unwrap(),
                ) {
                    (Ok(v), true) => {
                        assert_eq!(dumps(&v), want["expect"].as_str().unwrap(), "{ctx}")
                    }
                    (Err(e), false) => check_err(&e, want, &ctx),
                    (Ok(_), false) => panic!("{ctx} 应失败"),
                    (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                },
                "mapInfo" => match gw.map_info(op["arg"].as_str().unwrap()) {
                    Ok(_) => panic!("{ctx} 应报未实现"),
                    Err(e) => check_err(&e, want, &ctx),
                },
                "isAuto" => assert_eq!(
                    dumps(&PyVal::Bool(gw.is_auto(op["arg"].as_str().unwrap()))),
                    want["expect"].as_str().unwrap(),
                    "{ctx}"
                ),
                "resolveAuto" => {
                    assert_eq!(want["ok"].as_bool(), Some(false), "{ctx}");
                    match gw.resolve_auto("m", false, 10, false) {
                        Ok(_) => panic!("{ctx} 应失败"),
                        Err(e) => check_err(&e, want, &ctx),
                    }
                }
                "setCleanTime" => gw.set_clean_time(op["arg"].as_str().unwrap()),
                "ask" => {
                    let got = gw.ask(
                        op["course"].as_str().unwrap(),
                        op["question"].as_str().unwrap(),
                        op["model"].as_str().unwrap(),
                    );
                    match (got, want["ok"].as_bool().unwrap()) {
                        (Ok((a, r)), true) => {
                            let list = PyVal::List(vec![PyVal::Str(a), PyVal::Str(r)]);
                            assert_eq!(dumps(&list), want["expect"].as_str().unwrap(), "{ctx}");
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                "askStream" => {
                    let got = gw.ask_stream(
                        op["course"].as_str().unwrap(),
                        op["question"].as_str().unwrap(),
                        op["model"].as_str().unwrap(),
                    );
                    match (got, want["ok"].as_bool().unwrap()) {
                        (Ok(evs), true) => {
                            let list = PyVal::List(
                                evs.into_iter()
                                    .map(|(k, t)| PyVal::List(vec![PyVal::Str(k), t]))
                                    .collect(),
                            );
                            assert_eq!(dumps(&list), want["expect"].as_str().unwrap(), "{ctx}");
                        }
                        (Err(e), false) => check_err(&e, want, &ctx),
                        (Ok(_), false) => panic!("{ctx} 应失败"),
                        (Err(e), true) => panic!("{ctx} 不该失败：{e}"),
                    }
                }
                other => panic!("未知 op {other}"),
            }
        }
        assert_eq!(
            counters.borrow().chat as u64,
            sc["chatCalls"].as_u64().unwrap(),
            "{label}（chat 调用次数）"
        );
        // 请求日志（method/url/timeout/body）逐条对拍
        let want_reqs = sc["requests"].as_array().unwrap();
        let got = log.borrow();
        assert_eq!(got.len(), want_reqs.len(), "{label}（请求条数）");
        for (g, w) in got.iter().zip(want_reqs) {
            assert_eq!(g.0, w["method"].as_str().unwrap(), "{label}（method）");
            assert_eq!(g.1, w["url"].as_str().unwrap(), "{label}（url）");
            assert_eq!(g.2, w["timeout"].as_i64().unwrap(), "{label}（timeout）");
            assert_eq!(
                g.3,
                w["body"].as_str().map(str::to_owned),
                "{label}（body）"
            );
        }
        // trace 落盘结果
        let ts = trace_state.borrow();
        let want_files: BTreeMap<String, String> = sc["trace"]["files"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        assert_eq!(ts.files, want_files, "{label}（trace files）");
        let want_dirs: Vec<&str> = sc["trace"]["dirs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(ts.dirs, want_dirs, "{label}（trace dirs）");
    }
}
