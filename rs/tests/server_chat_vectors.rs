//! 判据：Rust 的 `server/chat` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_server_chat_vectors.mjs` 直接 import `src/server/chat.ts` 产出。

use std::cell::{Cell, RefCell};
use std::collections::{BTreeMap, VecDeque};

use polymas::gateway::upstreamclient::UpstreamError;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::server::ChatGateway;
use polymas::server::chat::{ChatDeps, ChatPrepResult, handle_chat_non_stream, prepare_chat};
use polymas::server::handler::Response;
use polymas::server::idle::IdleStore;
use serde_json::{Value, json};

const TABLE: &str = "../tools/fixtures/server_chat_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_server_chat_vectors.mjs --write）")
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

type AutoResult = Result<(String, String), (String, String)>;

struct AskReply {
    answer: String,
    reasoning: String,
    throw: Option<(String, String)>,
}

struct StubGw {
    split: BTreeMap<String, (String, String)>,
    split_default: (String, String),
    course_codes: Vec<String>,
    courses: Vec<PyVal>,
    resolve_err: Option<String>,
    asks: RefCell<VecDeque<AskReply>>,
    autos: RefCell<VecDeque<AutoResult>>,
    trace: RefCell<Vec<Value>>,
    file_ids: RefCell<Vec<Vec<String>>>,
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
        let mut asks = VecDeque::new();
        if let Some(list) = cfg["asks"].as_array() {
            for a in list {
                asks.push_back(AskReply {
                    answer: a["answer"].as_str().unwrap_or("").to_owned(),
                    reasoning: a["reasoning"].as_str().unwrap_or("").to_owned(),
                    throw: a["throw"].as_str().map(|m| {
                        (
                            a["pyName"].as_str().unwrap_or("RuntimeError").to_owned(),
                            m.to_owned(),
                        )
                    }),
                });
            }
        }
        let mut autos = VecDeque::new();
        if let Some(list) = cfg["autos"].as_array() {
            for a in list {
                if let Some(m) = a["throw"].as_str() {
                    autos.push_back(Err(("Error".to_owned(), m.to_owned())));
                } else {
                    let v = a["value"].as_array().unwrap();
                    autos.push_back(Ok((
                        v[0].as_str().unwrap().to_owned(),
                        v[1].as_str().unwrap().to_owned(),
                    )));
                }
            }
        }
        let courses = cfg["courses"]
            .as_array()
            .map(|l| l.iter().map(|x| load(&x.to_string())).collect())
            .unwrap_or_default();
        Self {
            split,
            split_default,
            course_codes: cfg["courseCodes"]
                .as_array()
                .map(|l| l.iter().map(|x| x.as_str().unwrap().to_owned()).collect())
                .unwrap_or_default(),
            courses,
            resolve_err: cfg["resolveErr"].as_str().map(str::to_owned),
            asks: RefCell::new(asks),
            autos: RefCell::new(autos),
            trace: RefCell::new(Vec::new()),
            file_ids: RefCell::new(Vec::new()),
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
    fn course_model_codes(&self, _course: &str) -> Vec<String> {
        self.course_codes.clone()
    }
    fn split_course_only(&self, model: &str) -> String {
        self.split
            .get(model)
            .map(|(c, _)| c.clone())
            .unwrap_or_default()
    }
    fn courses(&self) -> Vec<PyVal> {
        self.courses.clone()
    }
    fn resolve_auto(
        &self,
        _model: &str,
        _agent_mode: bool,
        _prompt_chars: usize,
        _force_lane: bool,
    ) -> Result<(String, String), UpstreamError> {
        match self.autos.borrow_mut().pop_front() {
            Some(Ok(v)) => Ok(v),
            Some(Err((name, msg))) => Err(UpstreamError::Named(name, msg)),
            None => Err(UpstreamError::Named(
                "Error".into(),
                "no scripted resolveAuto".into(),
            )),
        }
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
    fn ask(
        &mut self,
        _course: &str,
        _question: &str,
        _model: &str,
    ) -> Result<(String, String), UpstreamError> {
        match self.asks.borrow_mut().pop_front() {
            Some(a) => match a.throw {
                Some((name, msg)) => Err(UpstreamError::Named(name, msg)),
                None => Ok((a.answer, a.reasoning)),
            },
            None => Err(UpstreamError::Named(
                "Error".into(),
                "no scripted ask".into(),
            )),
        }
    }
    fn set_clean_time(&mut self, ct: &str) {
        self.trace
            .borrow_mut()
            .push(serde_json::json!(["setCleanTime", ct]));
    }
    fn set_file_ids(&mut self, ids: Vec<String>) {
        self.file_ids.borrow_mut().push(ids);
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
    incoming: RefCell<Vec<Value>>,
    speed: RefCell<Vec<SpeedRec>>,
    idle: RefCell<IdleStore>,
    upload_mode: String,
    uploads: RefCell<Vec<String>>,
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
            incoming: RefCell::new(Vec::new()),
            speed: RefCell::new(Vec::new()),
            idle: RefCell::new(IdleStore::new()),
            upload_mode: cfg["upload"].as_str().unwrap_or("none").to_owned(),
            uploads: RefCell::new(Vec::new()),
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
    fn log_incoming(&self, req: &PyVal, agent: i64) {
        self.incoming
            .borrow_mut()
            .push(serde_json::json!([dumps(req), agent]));
    }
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
    fn upload_inline_image(&self, payload: &str) -> Result<Option<String>, String> {
        self.uploads.borrow_mut().push(payload.to_owned());
        match self.upload_mode.as_str() {
            "ok" => Ok(Some("F1".to_owned())),
            "err" => Err("boom".to_owned()),
            _ => Ok(None),
        }
    }
    fn extract_client_facts(&self, sys_text: &str) -> PyVal {
        let mut d = PyDict::new();
        d.set("sys", PyVal::Str(sys_text.to_owned()));
        PyVal::Dict(d)
    }
    fn render_env(&self, facts: &PyVal, _caps: &PyVal) -> String {
        format!("ENV:{}", dumps(facts))
    }
    fn detect_env(&self) -> PyVal {
        let mut d = PyDict::new();
        d.set(
            "caps",
            PyVal::Num(polymas::protocol::pyjson::PyNum::new("1")),
        );
        PyVal::Dict(d)
    }
    fn idle_store(&self) -> &RefCell<IdleStore> {
        &self.idle
    }
    fn now_stamp(&self, now: f64) -> String {
        // ⚠️ 期望表用 TZ=UTC 生成 ⇒ 判据也固定 UTC 偏移（生产走默认 localtime）
        polymas::server::chat::stamp_with_offset(now, 0)
    }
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

fn check_common(label: &str, gw: &StubGw, md: &StubDeps, c: &Value) {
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
    // incoming
    let want_inc = c["incoming"].as_array().unwrap();
    let got_inc = md.incoming.borrow();
    assert_eq!(got_inc.len(), want_inc.len(), "{label}（incoming 条数）");
    for (g, w) in got_inc.iter().zip(want_inc) {
        assert_eq!(g, w, "{label}（incoming）");
    }
    // speed
    let want_speed = c["speed"].as_array().unwrap();
    let got_speed = md.speed.borrow();
    assert_eq!(got_speed.len(), want_speed.len(), "{label}（speed 条数）");
    for (g, w) in got_speed.iter().zip(want_speed) {
        let arr = w.as_array().unwrap();
        assert_eq!(g.model, arr[0].as_str().unwrap(), "{label}（speed.model）");
        assert_eq!(g.secs, arr[1].as_f64().unwrap(), "{label}（speed.secs）");
        assert_eq!(g.ok, arr[2].as_bool().unwrap(), "{label}（speed.ok）");
        assert_eq!(g.tool_ok, arr[3].as_bool(), "{label}（speed.toolOk）");
        assert_eq!(g.prompt, arr[4].as_i64(), "{label}（speed.promptChars）");
    }
    assert_eq!(
        (md.now.get() - 999) as u64,
        c["nowCalls"].as_u64().unwrap(),
        "{label}（now 调用次数）"
    );
}

fn check_throw(got: &UpstreamError, want: &Value, ctx: &str) {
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
fn prepare_matches_ts() {
    let t = table();
    let cases = arr(&t, "prep");
    assert!(cases.len() >= 13);
    for c in cases {
        let label = c["label"].as_str().unwrap();
        let cfg: Value = serde_json::from_str(c["cfg"].as_str().unwrap()).unwrap();
        let mut gw = StubGw::of(&cfg);
        let md = StubDeps::of(&cfg);
        let body = match load(c["body"].as_str().unwrap()) {
            PyVal::Dict(d) => d,
            _ => panic!("body 应是 dict"),
        };
        let got = prepare_chat(&mut gw, &body, &md);
        if let Some(th) = c.get("throw") {
            match got {
                Ok(_) => panic!("{label} 应抛异常"),
                Err(e) => check_throw(&e, th, label),
            }
            continue;
        }
        match got.unwrap() {
            ChatPrepResult::Early(resp) => {
                resp_eq(&resp, &c["out"]["early"], label);
            }
            ChatPrepResult::Prep(p) => {
                let w = &c["out"]["prep"];
                assert_eq!(
                    dumps(&PyVal::List(p.msgs.clone())),
                    w["msgs"].as_str().unwrap(),
                    "{label}（msgs）"
                );
                assert_eq!(
                    dumps(&p.raw_tools),
                    w["raw_tools"].as_str().unwrap(),
                    "{label}（raw_tools）"
                );
                assert_eq!(
                    p.agent_mode,
                    w["agent_mode"].as_bool().unwrap(),
                    "{label}（agent）"
                );
                assert_eq!(
                    p.clean_time,
                    w["clean_time"].as_str().unwrap(),
                    "{label}（cleanTime）"
                );
                assert_eq!(
                    p.compact_lite,
                    w["compact_lite"].as_bool().unwrap(),
                    "{label}（compact）"
                );
                assert_eq!(
                    p.proto_mode,
                    w["proto_mode"].as_bool().unwrap(),
                    "{label}（proto）"
                );
                assert_eq!(
                    p.allowed,
                    {
                        let v: Vec<&str> = w["allowed"]
                            .as_array()
                            .unwrap()
                            .iter()
                            .map(|x| x.as_str().unwrap())
                            .collect();
                        v.iter().map(|s| s.to_string()).collect::<Vec<_>>()
                    },
                    "{label}（allowed）"
                );
                assert_eq!(
                    p.question,
                    w["question"].as_str().unwrap(),
                    "{label}（question）"
                );
                assert_eq!(p.model, w["model"].as_str().unwrap(), "{label}（model）");
                assert_eq!(p.course, w["course"].as_str().unwrap(), "{label}（course）");
                assert_eq!(
                    p.up_model,
                    w["up_model"].as_str().unwrap(),
                    "{label}（upModel）"
                );
                assert_eq!(
                    p.auto_flag,
                    w["auto_flag"].as_i64().unwrap(),
                    "{label}（autoFlag）"
                );
                assert_eq!(p.up, w["up"].as_str().unwrap(), "{label}（up）");
                assert_eq!(
                    p.old_proto_stripped as u64,
                    w["old_proto_stripped"].as_u64().unwrap(),
                    "{label}"
                );
                assert_eq!(
                    p.native_stripped as u64,
                    w["native_stripped"].as_u64().unwrap(),
                    "{label}"
                );
                assert_eq!(
                    p.family.as_str(),
                    w["family"].as_str().unwrap(),
                    "{label}（family）"
                );
                assert_eq!(
                    p.kimi_hist,
                    w["kimi_hist"].as_str().unwrap(),
                    "{label}（kimiHist）"
                );
                assert_eq!(
                    dumps(&PyVal::Dict(p.kimi_hist_diag.clone())),
                    w["kimi_hist_diag"].as_str().unwrap(),
                    "{label}（kimiHistDiag）"
                );
                assert_eq!(
                    p.proto_repair,
                    w["proto_repair"].as_str().unwrap(),
                    "{label}"
                );
                assert_eq!(
                    p.idle_reset,
                    w["idle_reset"].as_bool().unwrap(),
                    "{label}（idleReset）"
                );
                assert_eq!(
                    p.idle_gap_sec,
                    w["idle_gap_sec"].as_f64(),
                    "{label}（idleGap）"
                );
            }
        }
        check_common(label, &gw, &md, c);
    }
}

#[test]
fn non_stream_matches_ts() {
    let t = table();
    let cases = arr(&t, "chat");
    assert!(cases.len() >= 8);
    for c in cases {
        let label = c["label"].as_str().unwrap();
        let cfg: Value = serde_json::from_str(c["cfg"].as_str().unwrap()).unwrap();
        let mut gw = StubGw::of(&cfg);
        let md = StubDeps::of(&cfg);
        let body = match load(c["body"].as_str().unwrap()) {
            PyVal::Dict(d) => d,
            _ => panic!("body 应是 dict"),
        };
        let got = handle_chat_non_stream(&mut gw, &body, &md);
        if let Some(th) = c.get("throw") {
            match got {
                Ok(_) => panic!("{label} 应抛异常"),
                Err(e) => check_throw(&e, th, label),
            }
            continue;
        }
        resp_eq(&got.unwrap(), &c["out"], label);
        check_common(label, &gw, &md, c);
    }
}

#[test]
fn image_parts_are_uploaded_and_ids_passed_to_gateway() {
    let mut gw = StubGw::of(&json!({
        "splitDefault": ["", ""],
        "asks": [{"answer": "ok"}],
    }));
    let deps = StubDeps::of(&json!({"env": {}, "upload": "ok"}));
    let body = load(
        r#"{"model": "m", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
        ]}]}"#,
    );
    let PyVal::Dict(d) = body else { panic!("body") };
    let resp = handle_chat_non_stream(&mut gw, &d, &deps).expect("应成功");
    assert_eq!(resp.status, 200);
    assert_eq!(deps.uploads.borrow().len(), 1, "应上传一张图");
    assert_eq!(
        gw.file_ids.borrow().clone(),
        vec![vec!["F1".to_owned()]],
        "file_ids 应传给网关一次"
    );
}

#[test]
fn image_upload_error_is_not_silent() {
    let mut gw = StubGw::of(&json!({
        "splitDefault": ["", ""],
        "asks": [{"answer": "ok"}],
    }));
    let deps = StubDeps::of(&json!({"env": {}, "upload": "err"}));
    let body = load(
        r#"{"model": "m", "messages": [{"role": "user", "content": [
            {"type": "input_image", "image_url": "data:image/png;base64,AA=="}
        ]}]}"#,
    );
    let PyVal::Dict(d) = body else { panic!("body") };
    let e = handle_chat_non_stream(&mut gw, &d, &deps).expect_err("应报错");
    assert_eq!(e.py_name(), "RuntimeError");

    // 没有上传能力（None）则保持 TS 现状：忽略图片、正常回答
    let mut gw2 = StubGw::of(&json!({
        "splitDefault": ["", ""],
        "asks": [{"answer": "ok"}],
    }));
    let deps2 = StubDeps::of(&json!({"env": {}, "upload": "none"}));
    let resp2 = handle_chat_non_stream(&mut gw2, &d, &deps2).expect("None 不报错");
    assert_eq!(resp2.status, 200);
    assert_eq!(gw2.file_ids.borrow().clone(), vec![Vec::<String>::new()]);
}
