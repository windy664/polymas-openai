//! 判据：Rust 的入口装配/分派（`rs/src/app.rs`）必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_app_vectors.mjs` 用 TS 的下层函数拼出（与 main.ts handle() 同序）。

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, VecDeque};

use polymas::app::{HttpRequest, handle_http, resolve_endpoint, validate_env};
use polymas::gateway::upstreamclient::UpstreamError;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::server::chat::ChatDeps;
use polymas::server::handler::{Deps, Freshness, HandlerGateway, Response};
use polymas::server::idle::IdleStore;
use polymas::server::stream::StreamDeps;
use polymas::server::{ChatGateway, StreamEvent, StreamGateway};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/app_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_app_vectors.mjs --write）")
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

enum Step {
    Event(String, PyVal),
}

struct StubGw {
    models: Vec<PyVal>,
    asks: RefCell<VecDeque<Result<(String, String), UpstreamError>>>,
    streams: RefCell<VecDeque<Vec<Step>>>,
    resolve_err: Option<String>,
    split: BTreeMap<String, (String, String)>,
    trace: RefCell<Vec<Value>>,
}

impl StubGw {
    fn of(cfg: &Value) -> Self {
        let models = cfg["models"]
            .as_array()
            .map(|a| a.iter().map(|x| load(&x.to_string())).collect())
            .unwrap_or_default();
        let mut asks = VecDeque::new();
        if let Some(list) = cfg["asks"].as_array() {
            for a in list {
                if let Some(m) = a["throw"].as_str() {
                    asks.push_back(Err(UpstreamError::Named(
                        "RuntimeError".into(),
                        m.to_owned(),
                    )));
                } else {
                    asks.push_back(Ok((
                        a["answer"].as_str().unwrap_or("").to_owned(),
                        a["reasoning"].as_str().unwrap_or("").to_owned(),
                    )));
                }
            }
        }
        let mut streams = VecDeque::new();
        if let Some(list) = cfg["streams"].as_array() {
            for script in list {
                let mut steps = Vec::new();
                for ev in script.as_array().unwrap() {
                    let kind = ev[0].as_str().unwrap().to_owned();
                    steps.push(Step::Event(kind, load(&ev[1].to_string())));
                }
                streams.push_back(steps);
            }
        }
        let mut split = BTreeMap::new();
        if let Some(m) = cfg["split"].as_object() {
            for (k, v) in m {
                let a = v.as_array().unwrap();
                split.insert(
                    k.clone(),
                    (
                        a[0].as_str().unwrap().to_owned(),
                        a[1].as_str().unwrap().to_owned(),
                    ),
                );
            }
        }
        Self {
            models,
            asks: RefCell::new(asks),
            streams: RefCell::new(streams),
            resolve_err: cfg["resolveErr"].as_str().map(str::to_owned),
            split,
            trace: RefCell::new(Vec::new()),
        }
    }
}

impl HandlerGateway for StubGw {
    fn api_key(&self) -> String {
        String::new()
    }
    fn upstream_models(&mut self, _c: &str) -> Result<Vec<PyVal>, String> {
        Ok(self.models.clone())
    }
}

impl ChatGateway for StubGw {
    fn api_key(&self) -> String {
        String::new()
    }
    fn split_model(&mut self, model: &str) -> Result<(String, String), UpstreamError> {
        Ok(self
            .split
            .get(model)
            .cloned()
            .unwrap_or_else(|| (String::new(), "glm-5.3".to_owned())))
    }
    fn is_auto(&self, _m: &str) -> bool {
        false
    }
    fn course_model_codes(&self, _c: &str) -> Vec<String> {
        Vec::new()
    }
    fn split_course_only(&self, _m: &str) -> String {
        String::new()
    }
    fn courses(&self) -> Vec<PyVal> {
        Vec::new()
    }
    fn resolve_auto(
        &self,
        _m: &str,
        _a: bool,
        _p: usize,
        _f: bool,
    ) -> Result<(String, String), UpstreamError> {
        Err(UpstreamError::Named("Error".into(), "no auto".into()))
    }
    fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError> {
        if let Some(e) = &self.resolve_err {
            return Err(UpstreamError::Named("Error".into(), e.clone()));
        }
        let mut d = PyDict::new();
        d.set("kind", PyVal::Str("hikeAiCourse".to_owned()));
        d.set("courseId", PyVal::Str(course.to_owned()));
        d.set("appCode", PyVal::Str("app".to_owned()));
        Ok(PyVal::Dict(d))
    }
    fn ask(&mut self, _c: &str, _q: &str, _m: &str) -> Result<(String, String), UpstreamError> {
        match self.asks.borrow_mut().pop_front() {
            Some(r) => r,
            None => Err(UpstreamError::Named("Error".into(), "no ask".into())),
        }
    }
    fn set_clean_time(&mut self, ct: &str) {
        self.trace
            .borrow_mut()
            .push(serde_json::json!(["setCleanTime", ct]));
    }
    fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>) {
        let ex = match extra {
            Some(d) => Value::String(dumps(&PyVal::Dict(d.clone()))),
            None => Value::Null,
        };
        self.trace
            .borrow_mut()
            .push(serde_json::json!(["trace", kind, text, ex]));
    }
}

impl StreamGateway for StubGw {
    fn ask_stream(
        &mut self,
        _c: &str,
        _q: &str,
        _m: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        match self.streams.borrow_mut().pop_front() {
            Some(steps) => Ok(steps.into_iter().map(|Step::Event(k, v)| (k, v)).collect()),
            None => Err(UpstreamError::Named("Error".into(), "no stream".into())),
        }
    }
}

struct StubDeps {
    env: BTreeMap<String, String>,
    now: Cell<i64>,
    idle: RefCell<IdleStore>,
}

impl StubDeps {
    fn new(env: BTreeMap<String, String>) -> Self {
        Self {
            env,
            now: Cell::new(999),
            idle: RefCell::new(IdleStore::new()),
        }
    }
}

impl Deps for StubDeps {
    fn freshness(&self) -> Freshness {
        Freshness {
            fresh: None,
            started_at_iso: String::new(),
            source_newest_iso: String::new(),
            stale_files: Vec::new(),
        }
    }
    fn env_report(&self) -> Result<PyVal, String> {
        let mut d = PyDict::new();
        d.set("runtime", PyVal::Str("stub".to_owned()));
        Ok(PyVal::Dict(d))
    }
    fn env_map(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

impl ChatDeps for StubDeps {
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
    fn now(&self) -> f64 {
        self.now.set(self.now.get() + 1);
        self.now.get() as f64
    }
    fn now_ns(&self) -> String {
        "NS".to_owned()
    }
    fn log_request(&self, _f: &PyDict) {}
    fn log_incoming(&self, _r: &PyVal, _a: i64) {}
    fn speed_record(&self, _m: &str, _s: f64, _ok: bool, _t: Option<bool>, _p: Option<i64>) {}
    fn extract_client_facts(&self, _s: &str) -> PyVal {
        PyVal::Dict(PyDict::new())
    }
    fn render_env(&self, _f: &PyVal, _c: &PyVal) -> String {
        String::new()
    }
    fn detect_env(&self) -> PyVal {
        PyVal::Dict(PyDict::new())
    }
    fn idle_store(&self) -> &RefCell<IdleStore> {
        &self.idle
    }
}

impl StreamDeps for StubDeps {
    fn heartbeat_interval(&self) -> i64 {
        0
    }
    fn send_keepalive(&self) {}
}

fn resp_eq(got: &Response, want: &Value, ctx: &str) {
    assert_eq!(
        got.status,
        want["status"].as_i64().unwrap(),
        "{ctx}（status）"
    );
    let want_headers: Vec<(String, String)> = want["headers"]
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
    assert_eq!(got.headers, want_headers, "{ctx}（headers）");
    assert_eq!(
        String::from_utf8_lossy(&got.body),
        want["body"].as_str().unwrap(),
        "{ctx}（body）"
    );
}

fn headers_of(v: &Value) -> BTreeMap<String, String> {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, x)| (k.clone(), x.as_str().unwrap().to_owned()))
        .collect()
}

#[test]
fn dispatch_matches_ts() {
    let t = table();
    for c in arr(&t, "dispatch") {
        let cfg = &c["gw"];
        let mut gw = StubGw::of(cfg);
        let deps = StubDeps::new(BTreeMap::new());
        let body: Vec<u8> = c["body"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_u64().unwrap() as u8)
            .collect();
        let req = HttpRequest {
            method: c["method"].as_str().unwrap().to_owned(),
            path: c["path"].as_str().unwrap().to_owned(),
            headers: headers_of(&c["headers"]),
            body,
        };
        let got = handle_http(&mut gw, &req, &deps);
        resp_eq(&got, &c["out"], c["label"].as_str().unwrap());
    }
}

#[test]
fn env_and_endpoint_match_ts() {
    let t = table();
    for c in arr(&t, "envChecks") {
        let env = headers_of(&c["env"]);
        let want = &c["out"];
        match validate_env(&env) {
            Ok(()) => {
                assert!(want["ok"].as_bool().unwrap(), "{:?} 应通过", c["env"]);
                let (host, port) = resolve_endpoint(&env, Some("127.0.0.1"), Some(0)).unwrap();
                assert_eq!(host, want["host"].as_str().unwrap());
                assert_eq!(port, want["port"].as_i64().unwrap());
            }
            Err(e) => {
                assert!(!want["ok"].as_bool().unwrap(), "{:?} 应失败", c["env"]);
                assert_eq!(e, want["message"].as_str().unwrap(), "{:?}", c["env"]);
            }
        }
    }
    for c in arr(&t, "endpointChecks") {
        let env = headers_of(&c["env"]);
        let port = c["port"].as_i64();
        let host = c["host"].as_str();
        let got = resolve_endpoint(&env, host, port);
        let want = &c["out"];
        match got {
            Ok((h, p)) => {
                assert!(want["ok"].as_bool().unwrap(), "{:?} 应成功", c["env"]);
                assert_eq!(h, want["host"].as_str().unwrap());
                assert_eq!(p, want["port"].as_i64().unwrap());
            }
            Err(e) => {
                assert!(!want["ok"].as_bool().unwrap(), "{:?} 应失败", c["env"]);
                assert_eq!(e, want["message"].as_str().unwrap());
            }
        }
    }
}
