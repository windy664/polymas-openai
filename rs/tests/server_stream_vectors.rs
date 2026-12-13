//! 判据：Rust 的 `server/stream` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_server_stream_vectors.mjs` 直接 import `src/server/stream.ts` 产出。

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, VecDeque};

use polymas::gateway::upstreamclient::UpstreamError;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::server::chat::ChatDeps;
use polymas::server::handler::Response;
use polymas::server::idle::IdleStore;
use polymas::server::stream::{StreamDeps, StreamSink, handle_chat_stream};
use polymas::server::{ChatGateway, StreamEvent, StreamGateway};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/server_stream_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_server_stream_vectors.mjs --write）")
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
    Throw(UpstreamError),
}

struct StubGw {
    split: BTreeMap<String, (String, String)>,
    split_default: (String, String),
    resolve_err: Option<String>,
    streams: RefCell<VecDeque<Vec<Step>>>,
    trace: RefCell<Vec<Value>>,
}

impl StubGw {
    fn of(cfg: &Value) -> Self {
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
        let split_default = cfg["splitDefault"]
            .as_array()
            .map(|a| {
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .unwrap_or_else(|| (String::new(), String::new()));
        let mut streams = VecDeque::new();
        if let Some(list) = cfg["streams"].as_array() {
            for script in list {
                let mut steps = Vec::new();
                for ev in script.as_array().unwrap() {
                    let kind = ev[0].as_str().unwrap().to_owned();
                    let v = &ev[1];
                    if let Some(m) = v.get("throw").and_then(Value::as_str) {
                        steps.push(Step::Throw(UpstreamError::Named(
                            v["pyName"].as_str().unwrap_or("RuntimeError").to_owned(),
                            m.to_owned(),
                        )));
                    } else {
                        // v 是 serde Value（字符串/数组）⇒ 用 to_string 保留 JSON 形态
                        steps.push(Step::Event(kind, load(&v.to_string())));
                    }
                }
                streams.push_back(steps);
            }
        }
        Self {
            split,
            split_default,
            resolve_err: cfg["resolveErr"].as_str().map(str::to_owned),
            streams: RefCell::new(streams),
            trace: RefCell::new(Vec::new()),
        }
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
            .unwrap_or_else(|| self.split_default.clone()))
    }
    fn is_auto(&self, model: &str) -> bool {
        model == "auto"
    }
    fn course_model_codes(&self, _c: &str) -> Vec<String> {
        Vec::new()
    }
    fn split_course_only(&self, model: &str) -> String {
        self.split
            .get(model)
            .map(|(c, _)| c.clone())
            .unwrap_or_default()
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
        Err(UpstreamError::Named(
            "Error".into(),
            "no scripted resolveAuto".into(),
        ))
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
        Ok((String::new(), String::new()))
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
        _course: &str,
        _question: &str,
        _model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        let steps = self.streams.borrow_mut().pop_front();
        let Some(steps) = steps else {
            return Err(UpstreamError::Named(
                "Error".into(),
                "no scripted askStream".into(),
            ));
        };
        let mut out = Vec::new();
        for step in steps {
            match step {
                Step::Event(k, v) => out.push((k, v)),
                Step::Throw(e) => return Err(e),
            }
        }
        Ok(out)
    }
}

#[derive(Default)]
struct SpeedRec {
    model: String,
    secs: f64,
    ok: bool,
    tool_ok: Option<bool>,
    prompt: Option<i64>,
}

struct StubDeps {
    env: BTreeMap<String, String>,
    now: Cell<i64>,
    logs: RefCell<Vec<String>>,
    speed: RefCell<Vec<SpeedRec>>,
    idle: RefCell<IdleStore>,
}

impl StubDeps {
    fn of(cfg: &Value) -> Self {
        let env = cfg["env"]
            .as_object()
            .map(|o| {
                o.iter()
                    .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
                    .collect()
            })
            .unwrap_or_default();
        Self {
            env,
            now: Cell::new(999),
            logs: RefCell::new(Vec::new()),
            speed: RefCell::new(Vec::new()),
            idle: RefCell::new(IdleStore::new()),
        }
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
    fn log_request(&self, fields: &PyDict) {
        self.logs
            .borrow_mut()
            .push(dumps(&PyVal::Dict(fields.clone())));
    }
    fn log_incoming(&self, _req: &PyVal, _agent: i64) {}
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    ) {
        self.speed.borrow_mut().push(SpeedRec {
            model: model.to_owned(),
            secs,
            ok,
            tool_ok,
            prompt: prompt_chars,
        });
    }
    fn extract_client_facts(&self, sys_text: &str) -> PyVal {
        let mut d = PyDict::new();
        d.set("sys", PyVal::Str(sys_text.to_owned()));
        PyVal::Dict(d)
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

#[derive(Default)]
struct SinkState {
    head: Option<(i64, Vec<(String, String)>)>,
    frames: Vec<String>,
    flushes: usize,
    closed: bool,
}

#[derive(Clone)]
struct FakeSink(std::rc::Rc<RefCell<SinkState>>);

impl StreamSink for FakeSink {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]) {
        self.0.borrow_mut().head = Some((status, headers.to_vec()));
    }
    fn write(&mut self, chunk: &[u8]) {
        self.0
            .borrow_mut()
            .frames
            .push(String::from_utf8_lossy(chunk).into_owned());
    }
    fn flush(&mut self) {
        self.0.borrow_mut().flushes += 1;
    }
    fn close_connection(&mut self) {
        self.0.borrow_mut().closed = true;
    }
}

fn resp_eq(got: &Response, want: &Value, ctx: &str) {
    assert_eq!(
        got.status,
        want["status"].as_i64().unwrap(),
        "{ctx}（status）"
    );
    assert_eq!(
        String::from_utf8_lossy(&got.body),
        want["body"].as_str().unwrap(),
        "{ctx}（body）"
    );
}

#[test]
fn stream_matches_ts() {
    let t = table();
    let cases = arr(&t, "cases");
    assert!(cases.len() >= 14);
    for c in cases {
        let label = c["label"].as_str().unwrap();
        let cfg: Value = serde_json::from_str(c["cfg"].as_str().unwrap()).unwrap();
        let mut gw = StubGw::of(&cfg);
        let md = StubDeps::of(&cfg);
        let sink = FakeSink(std::rc::Rc::new(RefCell::new(SinkState::default())));
        let body = match load(c["body"].as_str().unwrap()) {
            PyVal::Dict(d) => d,
            _ => panic!("body 应是 dict"),
        };
        let mut sink2 = sink.clone();
        let got = handle_chat_stream(&mut gw, &body, &md, &mut sink2);
        if let Some(th) = c.get("thrown").filter(|v| v.is_object()) {
            match got {
                Ok(_) => panic!("{label} 应抛异常"),
                Err(e) => {
                    let name = th["pyName"].as_str().unwrap();
                    if name != "?" {
                        assert_eq!(e.py_name(), name, "{label}");
                    }
                    assert_eq!(e.message(), th["message"].as_str().unwrap(), "{label}");
                }
            }
            continue;
        }
        let early = got.expect("不该抛异常");
        match c["early"].as_object() {
            None => assert!(early.is_none(), "{label}（不该早退）"),
            Some(_) => resp_eq(early.as_ref().unwrap(), &c["early"], label),
        }
        let st = sink.0.borrow();
        match c["head"].as_object() {
            None => assert!(st.head.is_none(), "{label}（head 不该有）"),
            Some(_) => {
                let (status, headers) = st.head.as_ref().unwrap();
                assert_eq!(*status, c["head"]["status"].as_i64().unwrap(), "{label}");
                let want: Vec<(String, String)> = c["head"]["headers"]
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
                assert_eq!(headers, &want, "{label}（head headers）");
            }
        }
        let want_frames: Vec<&str> = c["frames"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(st.frames, want_frames, "{label}（frames）");
        assert_eq!(
            st.flushes as u64,
            c["flushes"].as_u64().unwrap(),
            "{label}（flushes）"
        );
        assert_eq!(
            st.closed,
            c["closed"].as_bool().unwrap(),
            "{label}（closed）"
        );
        drop(st);
        // trace
        let want_trace = c["trace"].as_array().unwrap();
        let got_trace = gw.trace.borrow();
        assert_eq!(got_trace.len(), want_trace.len(), "{label}（trace 条数）");
        for (g, w) in got_trace.iter().zip(want_trace) {
            assert_eq!(g, w, "{label}（trace）");
        }
        // logs
        let want_logs = c["logs"].as_array().unwrap();
        let got_logs = md.logs.borrow();
        assert_eq!(got_logs.len(), want_logs.len(), "{label}（logs 条数）");
        for (g, w) in got_logs.iter().zip(want_logs) {
            assert_eq!(g, w.as_str().unwrap(), "{label}（log）");
        }
        // speed
        let want_speed = c["speed"].as_array().unwrap();
        let got_speed = md.speed.borrow();
        assert_eq!(got_speed.len(), want_speed.len(), "{label}（speed 条数）");
        for (g, w) in got_speed.iter().zip(want_speed) {
            let a = w.as_array().unwrap();
            assert_eq!(g.model, a[0].as_str().unwrap(), "{label}");
            assert_eq!(g.secs, a[1].as_f64().unwrap(), "{label}");
            assert_eq!(g.ok, a[2].as_bool().unwrap(), "{label}");
            assert_eq!(g.tool_ok, a[3].as_bool(), "{label}");
            assert_eq!(g.prompt, a[4].as_i64(), "{label}");
        }
        assert_eq!(
            (md.now.get() - 999) as u64,
            c["nowCalls"].as_u64().unwrap(),
            "{label}（now 调用次数）"
        );
    }
}
