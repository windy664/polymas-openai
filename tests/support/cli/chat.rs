//! 非流式 chat 对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

#[derive(Default)]
pub struct ChatCap {
    pub log_fields: RefCell<Vec<PyVal>>,
    pub incoming: RefCell<Vec<PyVal>>,
    pub speed: RefCell<Vec<PyVal>>,
    pub traces: RefCell<Vec<PyVal>>,
    pub ra: RefCell<Vec<PyVal>>,
    pub resolve: RefCell<Vec<PyVal>>,
    pub ask: RefCell<Vec<PyVal>>,
    pub ask_stream: RefCell<Vec<PyVal>>,
    pub clean: RefCell<Vec<PyVal>>,
    pub env_calls: RefCell<Vec<PyVal>>,
}

fn must(spec: &PyDict, name: &str) -> Result<PyVal, String> {
    match spec.get(name) {
        None | Some(PyVal::None) => Err(format!("未配置的 gw 方法: {name}")),
        Some(PyVal::Dict(d)) if d.get("raise").is_some() => Err(py_str(d.get("raise").unwrap())),
        Some(v) => Ok(v.clone()),
    }
}

fn as_pair(v: &PyVal) -> (String, String) {
    match v {
        PyVal::List(l) => (
            l.first().map(py_str).unwrap_or_default(),
            l.get(1).map(py_str).unwrap_or_default(),
        ),
        _ => (String::new(), String::new()),
    }
}

pub struct ChatGw {
    pub api_key: String,
    pub spec: PyDict,
    pub cap: Rc<ChatCap>,
    pub ask_stream_events: Vec<StreamEvent>,
    pub ask_stream_err: Option<(String, String)>,
}

impl HandlerGateway for ChatGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn upstream_models(&mut self, _course: &str) -> Result<Vec<PyVal>, String> {
        Ok(Vec::new())
    }
}

impl ChatGateway for ChatGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn split_model(&mut self, _model: &str) -> Result<(String, String), UpstreamError> {
        must(&self.spec, "split_model")
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn is_auto(&self, _model: &str) -> bool {
        must(&self.spec, "is_auto")
            .map(|v| py_truthy(&v))
            .unwrap_or(false)
    }
    fn course_model_codes(&self, _course: &str) -> Vec<String> {
        match must(&self.spec, "course_model_codes") {
            Ok(PyVal::List(l)) => l.iter().map(py_str).collect(),
            _ => Vec::new(),
        }
    }
    fn split_course_only(&self, _model: &str) -> String {
        must(&self.spec, "split_course_only")
            .map(|v| py_str(&v))
            .unwrap_or_default()
    }
    fn courses(&self) -> Vec<PyVal> {
        match must(&self.spec, "courses") {
            Ok(PyVal::List(l)) => l,
            _ => Vec::new(),
        }
    }
    fn resolve_auto(
        &self,
        model: &str,
        agent_mode: bool,
        prompt_chars: usize,
        force_lane: bool,
    ) -> Result<(String, String), UpstreamError> {
        self.cap.ra.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(model.to_owned()),
            PyVal::Bool(agent_mode),
            PyVal::Num(PyNum::new(prompt_chars.to_string())),
            PyVal::Bool(force_lane),
        ]));
        let name = if force_lane {
            "resolve_auto_lane"
        } else {
            "resolve_auto"
        };
        must(&self.spec, name)
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError> {
        self.cap
            .resolve
            .borrow_mut()
            .push(PyVal::Str(course.to_owned()));
        must(&self.spec, "resolve")
            .map(|_| PyVal::Dict(PyDict::new()))
            .map_err(UpstreamError::Transport)
    }
    fn ask(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError> {
        self.cap.ask.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(course.to_owned()),
            PyVal::Str(question.to_owned()),
            PyVal::Str(model.to_owned()),
        ]));
        must(&self.spec, "ask")
            .map(|v| as_pair(&v))
            .map_err(UpstreamError::Transport)
    }
    fn set_clean_time(&mut self, ct: &str) {
        self.cap.clean.borrow_mut().push(PyVal::Str(ct.to_owned()));
        let _ = must(&self.spec, "set_clean_time");
    }
    fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>) {
        let mut d = PyDict::new();
        d.set("kind", PyVal::Str(kind.to_owned()));
        d.set("text", PyVal::Str(text.to_owned()));
        d.set(
            "extra",
            PyVal::Str(match extra {
                Some(x) => py_dumps(&PyVal::Dict(x.clone())).unwrap_or_default(),
                None => "null".to_owned(),
            }),
        );
        self.cap.traces.borrow_mut().push(PyVal::Dict(d));
    }
}

impl StreamGateway for ChatGw {
    fn ask_stream(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError> {
        self.cap.ask_stream.borrow_mut().push(PyVal::List(vec![
            PyVal::Str(course.to_owned()),
            PyVal::Str(question.to_owned()),
            PyVal::Str(model.to_owned()),
        ]));
        if let Some((py, msg)) = &self.ask_stream_err {
            return Err(UpstreamError::Named(py.clone(), msg.clone()));
        }
        Ok(self.ask_stream_events.clone())
    }
}

pub struct ChatDepsImpl {
    pub env: BTreeMap<String, String>,
    pub seq: Vec<f64>,
    pub idx: Cell<usize>,
    pub now_ns: String,
    pub facts: PyVal,
    pub caps: PyVal,
    pub rendered: String,
    /// TS 的 facts_raise：extractClientFacts 抛异常被 chat.ts **catch** ⇒ envExtra=""
    pub facts_raise: bool,
    pub hb_interval: i64,
    pub hb_calls: RefCell<Vec<PyVal>>,
    pub cap: Rc<ChatCap>,
    pub idle: RefCell<IdleStore>,
}

impl StreamDeps for ChatDepsImpl {
    fn heartbeat_interval(&self) -> i64 {
        self.hb_interval
    }
    fn send_keepalive(&self) {}
    fn with_heartbeat(&self, events: Vec<StreamEvent>, interval: i64) -> Vec<StreamEvent> {
        self.hb_calls
            .borrow_mut()
            .push(PyVal::Num(PyNum::new(interval.to_string())));
        events
    }
}

impl ChatDeps for ChatDepsImpl {
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
    fn now(&self) -> f64 {
        let i = self.idx.get();
        let v = self
            .seq
            .get(i.min(self.seq.len().saturating_sub(1)))
            .copied()
            .unwrap_or(0.0);
        self.idx.set(i + 1);
        v
    }
    fn now_ns(&self) -> String {
        self.now_ns.clone()
    }
    fn log_request(&self, fields: &PyDict) {
        let entries: Vec<PyVal> = fields
            .iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), v.clone()]))
            .collect();
        self.cap.log_fields.borrow_mut().push(PyVal::List(entries));
    }
    fn log_incoming(&self, req: &PyVal, agent: i64) {
        self.cap.incoming.borrow_mut().push(PyVal::List(vec![
            PyVal::Num(PyNum::new(agent.to_string())),
            PyVal::Str(py_dumps(req).unwrap_or_default()),
        ]));
    }
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    ) {
        let mut d = PyDict::new();
        d.set("model", PyVal::Str(model.to_owned()));
        d.set("seconds", PyVal::Num(PyNum::new(fmt_num(secs))));
        d.set("ok", PyVal::Bool(ok));
        d.set(
            "tool_ok",
            match tool_ok {
                Some(b) => PyVal::Bool(b),
                None => PyVal::None,
            },
        );
        d.set(
            "prompt_chars",
            PyVal::Num(PyNum::new(prompt_chars.unwrap_or(0).to_string())),
        );
        self.cap.speed.borrow_mut().push(PyVal::Dict(d));
    }
    fn extract_client_facts(&self, sys_text: &str) -> PyVal {
        let mut d = PyDict::new();
        d.set("sys_text", PyVal::Str(sys_text.to_owned()));
        self.cap.env_calls.borrow_mut().push(PyVal::Dict(d));
        self.facts.clone()
    }
    fn render_env(&self, _facts: &PyVal, _caps: &PyVal) -> String {
        if self.facts_raise {
            return String::new();
        }
        self.rendered.clone()
    }
    fn detect_env(&self) -> PyVal {
        self.caps.clone()
    }
    fn idle_store(&self) -> &RefCell<IdleStore> {
        &self.idle
    }
    fn now_stamp(&self, now: f64) -> String {
        // ⚠️ 生成器用 TZ=UTC 跑 TS ⇒ 这里固定 UTC，避免宿主机时区造成假红
        stamp_with_offset(now, 0)
    }
}

/// JS 数字的 JSON 形状（TS 侧 `seconds` 是 number ⇒ `1.0` 输出成 `1`）。
fn fmt_num(x: f64) -> String {
    if x == 0.0 {
        return "0".to_owned();
    }
    if x.is_finite() && x.fract() == 0.0 && x.abs() < 9e15 {
        return format!("{}", x as i64);
    }
    format!("{x}")
}

fn cap_snapshot(cap: &ChatCap) -> (PyVal, PyVal, PyVal, PyVal, PyVal, PyVal) {
    let gw_calls = {
        let mut d = PyDict::new();
        d.set("resolve_auto", PyVal::List(cap.ra.borrow().clone()));
        d.set("resolve", PyVal::List(cap.resolve.borrow().clone()));
        d.set("ask", PyVal::List(cap.ask.borrow().clone()));
        d.set("clean_time", PyVal::List(cap.clean.borrow().clone()));
        PyVal::Dict(d)
    };
    (
        PyVal::List(cap.log_fields.borrow().clone()),
        PyVal::List(cap.incoming.borrow().clone()),
        PyVal::List(cap.speed.borrow().clone()),
        PyVal::List(cap.traces.borrow().clone()),
        gw_calls,
        PyVal::List(cap.env_calls.borrow().clone()),
    )
}

/// `--chat-cases`：非流式整链（handlePostEarly → handleChatNonStream）+ 桩记录。
pub fn chat_cases(fixture_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let seq: Vec<f64> = match fx.get("now_seq") {
        Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
        _ => Vec::new(),
    };
    let now_ns = get_str(&fx, "now_ns").unwrap_or_default();
    let facts = fx.get("facts").cloned().unwrap_or(PyVal::None);
    let caps = fx.get("caps").cloned().unwrap_or(PyVal::None);
    let rendered = get_str(&fx, "rendered").unwrap_or_default();

    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let cap = Rc::new(ChatCap::default());
            let mut gw = ChatGw {
                api_key: get_str(d, "api_key").unwrap_or_default(),
                spec: match d.get("gw") {
                    Some(PyVal::Dict(s)) => s.clone(),
                    _ => PyDict::new(),
                },
                cap: cap.clone(),
                ask_stream_events: Vec::new(),
                ask_stream_err: None,
            };
            let body_text = get_str(d, "body").unwrap_or_default();
            let body_bytes = encode_utf8_strict(&body_text);
            let mut headers = BTreeMap::new();
            match d.get("headers") {
                Some(PyVal::Dict(h)) => {
                    for (k, v) in h.iter() {
                        headers.insert(k.clone(), py_str(v));
                    }
                }
                _ => {
                    headers.insert("Content-Length".to_owned(), body_bytes.len().to_string());
                }
            }
            let req = Request {
                method: "POST".to_owned(),
                path: get_str(d, "path").unwrap_or_else(|| "/v1/chat/completions".to_owned()),
                headers,
                body: body_bytes,
            };
            let env = str_map(d.get("env"));
            let deps = ChatDepsImpl {
                env,
                seq: seq.clone(),
                idx: Cell::new(0),
                now_ns: now_ns.clone(),
                facts: facts.clone(),
                caps: caps.clone(),
                rendered: rendered.clone(),
                facts_raise: matches!(d.get("facts_raise"), Some(v) if py_truthy(v)),
                hb_interval: 0,
                hb_calls: RefCell::new(Vec::new()),
                cap: cap.clone(),
                idle: RefCell::new(IdleStore::new()),
            };

            let mut rec = PyDict::new();
            let early = handle_post_early(&gw, &req);
            let mut is_early = false;
            let mut pe_log: Option<PyDict> = None;
            let (status, resp) = match early {
                Err(_) => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    out.set(id, PyVal::Dict(rec));
                    continue;
                }
                Ok(pe) => match pe.resp {
                    Some(r) => {
                        is_early = true;
                        pe_log = pe.log_fields;
                        (Some(r.status), Some(r))
                    }
                    None => {
                        let body = pe.req.unwrap_or_else(PyDict::new);
                        match handle_chat_non_stream(&mut gw, &body, &deps) {
                            Ok(r) => (Some(r.status), Some(r)),
                            Err(_) => (None, None),
                        }
                    }
                },
            };
            match (status, resp) {
                (Some(st), Some(r)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set("status", PyVal::Num(PyNum::new(st.to_string())));
                    rec.set("headers", headers_py(&r.headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&r.body)));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    if is_early {
                        // TS：`log_fields: pe.logFields ? [Object.entries(pe.logFields)] : []`
                        let v = match pe_log {
                            Some(p) => {
                                let entries: Vec<PyVal> = p
                                    .iter()
                                    .map(|(k, val)| {
                                        PyVal::List(vec![PyVal::Str(k.clone()), val.clone()])
                                    })
                                    .collect();
                                PyVal::List(vec![PyVal::List(entries)])
                            }
                            None => PyVal::List(Vec::new()),
                        };
                        rec.set("log_fields", v);
                    } else {
                        rec.set("log_fields", lf);
                    }
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                }
                _ => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    let (lf, inc, sp, tr, gwc, ec) = cap_snapshot(&cap);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --stream-cases ────────────────────────────────────────────────────
