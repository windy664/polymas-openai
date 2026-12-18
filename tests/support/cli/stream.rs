//! 流式 chat 对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

struct CapSink {
    chunks: Vec<u8>,
    flushes: i64,
    closed: bool,
    head_status: Option<i64>,
    head_headers: Vec<(String, String)>,
}

impl StreamSink for CapSink {
    fn send_head(&mut self, status: i64, headers: &[(String, String)]) {
        self.head_status = Some(status);
        self.head_headers = headers.to_vec();
    }
    fn write(&mut self, chunk: &[u8]) {
        self.chunks.extend_from_slice(chunk);
    }
    fn flush(&mut self) {
        self.flushes += 1;
    }
    fn close_connection(&mut self) {
        self.closed = true;
    }
}

fn cap_snapshot_stream(
    cap: &ChatCap,
    hb_calls: &RefCell<Vec<PyVal>>,
) -> (PyVal, PyVal, PyVal, PyVal, PyVal, PyVal, PyVal) {
    let gw_calls = {
        let mut d = PyDict::new();
        d.set("resolve_auto", PyVal::List(cap.ra.borrow().clone()));
        d.set("resolve", PyVal::List(cap.resolve.borrow().clone()));
        d.set("ask", PyVal::List(cap.ask.borrow().clone()));
        d.set("ask_stream", PyVal::List(cap.ask_stream.borrow().clone()));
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
        PyVal::List(hb_calls.borrow().clone()),
    )
}

/// `--stream-cases`：流式整链（handlePostEarly → handleChatStream + 假 sink）。
pub fn stream_cases(fixture_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fx_seq: Vec<f64> = match fx.get("now_seq") {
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
            // ask_stream 脚本：`{raise:{py,msg}}` ⇒ 立即抛；否则事件列表
            let mut ask_events: Vec<StreamEvent> = Vec::new();
            let mut ask_err: Option<(String, String)> = None;
            match d.get("ask_stream") {
                Some(PyVal::List(l)) => {
                    for ev in l {
                        if let PyVal::List(pair) = ev
                            && pair.len() >= 2
                        {
                            ask_events.push((py_str(&pair[0]), pair[1].clone()));
                        }
                    }
                }
                Some(PyVal::Dict(r)) if r.get("raise").is_some() => {
                    if let Some(PyVal::Dict(inner)) = r.get("raise") {
                        ask_err = Some((
                            get_str(inner, "py").unwrap_or_default(),
                            get_str(inner, "msg").unwrap_or_default(),
                        ));
                    }
                }
                _ => {}
            }
            let mut gw = ChatGw {
                api_key: get_str(d, "api_key").unwrap_or_default(),
                spec: match d.get("gw") {
                    Some(PyVal::Dict(s)) => s.clone(),
                    _ => PyDict::new(),
                },
                cap: cap.clone(),
                ask_stream_events: ask_events,
                ask_stream_err: ask_err,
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
            let hb_interval = {
                let raw = env.get("POLYMAS_HEARTBEAT").cloned().unwrap_or_default();
                raw.trim().parse::<i64>().unwrap_or(0)
            };
            let seq = match d.get("now_seq") {
                Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
                _ => fx_seq.clone(),
            };
            let deps = ChatDepsImpl {
                env,
                seq,
                idx: Cell::new(0),
                now_ns: now_ns.clone(),
                facts: facts.clone(),
                caps: caps.clone(),
                rendered: rendered.clone(),
                facts_raise: false,
                hb_interval,
                hb_calls: RefCell::new(Vec::new()),
                cap: cap.clone(),
                idle: RefCell::new(IdleStore::new()),
            };

            let mut sink = CapSink {
                chunks: Vec::new(),
                flushes: 0,
                closed: false,
                head_status: None,
                head_headers: Vec::new(),
            };
            let mut rec = PyDict::new();
            let early = handle_post_early(&gw, &req);
            let mut is_early = false;
            let mut pe_log: Option<PyDict> = None;
            let result: Result<Option<polymas::server::handler::Response>, ()> = match early {
                Err(_) => Err(()),
                Ok(pe) => match pe.resp {
                    Some(r) => {
                        is_early = true;
                        pe_log = pe.log_fields;
                        Ok(Some(r))
                    }
                    None => {
                        let body = pe.req.unwrap_or_else(PyDict::new);
                        match handle_chat_stream(&mut gw, &body, &deps, &mut sink) {
                            Ok(v) => Ok(v),
                            Err(_) => Err(()),
                        }
                    }
                },
            };
            match result {
                Err(()) => {
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    rec.set("hb_calls", hb);
                }
                Ok(Some(r)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set("status", PyVal::Num(PyNum::new(r.status.to_string())));
                    rec.set("headers", headers_py(&r.headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&r.body)));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    if is_early {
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
                    rec.set("hb_calls", hb);
                }
                Ok(None) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set(
                        "status",
                        match sink.head_status {
                            Some(s) => PyVal::Num(PyNum::new(s.to_string())),
                            None => PyVal::None,
                        },
                    );
                    rec.set("headers", headers_py(&sink.head_headers));
                    rec.set("body_hex", PyVal::Str(hex_of(&sink.chunks)));
                    rec.set("flushes", PyVal::Num(PyNum::new(sink.flushes.to_string())));
                    rec.set("closed", PyVal::Bool(sink.closed));
                    let (lf, inc, sp, tr, gwc, ec, hb) = cap_snapshot_stream(&cap, &deps.hb_calls);
                    rec.set("log_fields", lf);
                    rec.set("incoming", inc);
                    rec.set("speed", sp);
                    rec.set("traces", tr);
                    rec.set("gw_calls", gwc);
                    rec.set("env_calls", ec);
                    rec.set("hb_calls", hb);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --select-cases ────────────────────────────────────────────────────
