//! 帧/心跳对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

/// `runHeartbeatCase` 的同步版（队列与时钟都注入 ⇒ 不 sleep）。
fn heartbeat_case(d: &PyDict) -> Result<PyDict, CaseFail> {
    let items: Vec<String> = match d.get("items") {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
    };
    let raise_at = d.get("raise_at").and_then(num_f64).map(|x| x as usize);
    let raise_msg = get_str(d, "raise_msg").unwrap_or_else(|| "boom".to_owned());
    let interval = d.get("interval").and_then(num_f64).unwrap_or(0.0);
    let empties: Vec<i64> = match d.get("empties_before") {
        Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0) as i64).collect(),
        _ => Vec::new(),
    };
    let poll = d.get("poll").and_then(num_f64).unwrap_or(0.5);
    let hb_on = !matches!(d.get("on_heartbeat"), Some(PyVal::Bool(false)));
    let clock = Rc::new(Cell::new(d.get("t0").and_then(num_f64).unwrap_or(1000.0)));
    let trace = Rc::new(RefCell::new(Vec::<String>::new()));
    let yielded = Rc::new(RefCell::new(Vec::<String>::new()));
    let hb_count = Rc::new(Cell::new(0i64));

    // interval > 0：先把生产者结果全部塞进队列（等价于 Python 的 worker 线程）
    let puts: Rc<RefCell<Vec<Option<HbEvent<String>>>>> = Rc::new(RefCell::new(Vec::new()));
    if interval > 0.0 {
        let mut p = puts.borrow_mut();
        for (i, it) in items.iter().enumerate() {
            if Some(i) == raise_at {
                p.push(Some(HbEvent::Err(Box::new(CaseError::new(
                    "ValueError",
                    &raise_msg,
                )))));
            } else {
                p.push(Some(HbEvent::Item(it.clone())));
            }
        }
        p.push(Some(HbEvent::Eof));
    }

    // 直通分支（interval <= 0）
    let direct = {
        let items = items.clone();
        let raise_msg = raise_msg.clone();
        let idx = Cell::new(0usize);
        Box::new(move || -> Result<Option<String>, HbErr> {
            let i = idx.get();
            if i >= items.len() {
                return Ok(None);
            }
            idx.set(i + 1);
            if Some(i) == raise_at {
                return Err(Box::new(CaseError::new("ValueError", &raise_msg)));
            }
            Ok(Some(items[i].clone()))
        }) as Box<dyn FnMut() -> Result<Option<String>, HbErr>>
    };

    // 队列分支（interval > 0）：空转 poll 秒 ⇒ 返回 None（等价 queue.Empty）
    let queue = {
        let puts = puts.clone();
        let clock = clock.clone();
        let empties = empties.clone();
        let st = Rc::new(RefCell::new((0usize, None::<i64>)));
        Box::new(move |_timeout: f64| -> Option<HbEvent<String>> {
            let mut s = st.borrow_mut();
            let len = puts.borrow().len();
            if s.0 >= len {
                clock.set(clock.get() + poll);
                return None;
            }
            if s.1.is_none() {
                s.1 = Some(*empties.get(s.0).unwrap_or(&0));
            }
            if s.1.unwrap_or(0) > 0 {
                s.1 = Some(s.1.unwrap_or(0) - 1);
                clock.set(clock.get() + poll);
                return None;
            }
            s.1 = None;
            let ev = puts.borrow_mut()[s.0].take();
            s.0 += 1;
            ev
        }) as Box<dyn FnMut(f64) -> Option<HbEvent<String>>>
    };

    let on_hb: Option<Box<dyn FnMut()>> = if hb_on {
        let hb_count = hb_count.clone();
        let trace = trace.clone();
        Some(Box::new(move || {
            hb_count.set(hb_count.get() + 1);
            trace.borrow_mut().push("hb".to_owned());
        }))
    } else {
        None
    };
    let now = {
        let clock = clock.clone();
        Box::new(move || clock.get()) as Box<dyn Fn() -> f64>
    };

    let mut hb = Heartbeat::new(HbParts { direct, queue }, on_hb, interval, now).with_poll(poll);
    loop {
        match hb.next_item() {
            Ok(Some(v)) => {
                trace.borrow_mut().push(format!("i:{v}"));
                yielded.borrow_mut().push(v);
            }
            Ok(None) => break,
            Err(e) => {
                trace.borrow_mut().push(format!("e:{e}"));
                break;
            }
        }
    }

    let mut rec = PyDict::new();
    rec.set("trace", str_list(trace.borrow().clone()));
    rec.set("yielded", str_list(yielded.borrow().clone()));
    rec.set(
        "heartbeats",
        PyVal::Num(PyNum::new(hb_count.get().to_string())),
    );
    Ok(rec)
}

fn run_frames_case(d: &PyDict, now: f64) -> Result<PyDict, CaseFail> {
    let kind = get_str(d, "kind").unwrap_or_default();
    let mut rec = PyDict::new();
    match kind.as_str() {
        "chunk" => {
            let piece = get_str(d, "piece").unwrap_or_default();
            let reasoning = matches!(d.get("reasoning"), Some(PyVal::Bool(true)));
            rec.set(
                "hex",
                PyVal::Str(hex_of(&openai_chunk(&piece, reasoning, now))),
            );
        }
        "done" => {
            rec.set("hex", PyVal::Str(hex_of(&openai_done(now))));
        }
        "finish" => {
            let reason = get_str(d, "reason").unwrap_or_default();
            rec.set("hex", PyVal::Str(hex_of(&openai_finish(&reason, now))));
        }
        "usage" => {
            let usage = must_load(d.get("value_json"))?;
            rec.set("hex", PyVal::Str(hex_of(&openai_usage_chunk(&usage, now))));
        }
        "tool_call" => {
            let index = d.get("index").and_then(num_f64).unwrap_or(0.0) as i64;
            let call_id = get_str(d, "call_id").unwrap_or_default();
            let name = get_str(d, "name").unwrap_or_default();
            let args = get_str(d, "arguments").unwrap_or_default();
            rec.set(
                "hex",
                PyVal::Str(hex_of(&openai_tool_call_chunk(
                    index, &call_id, &name, &args, now,
                ))),
            );
        }
        "stream" => {
            let answer = resolve_text(d)?;
            let frames = to_openai_stream(&answer, now);
            let found = chunk_by_code_points(&answer, STREAM_CHUNK_CHARS);
            let used = if found.is_empty() {
                vec![answer.clone()]
            } else {
                found
            };
            rec.set(
                "frames_hex",
                str_list(frames.iter().map(|f| hex_of(f)).collect()),
            );
            rec.set(
                "piece_count",
                PyVal::Num(PyNum::new(used.len().to_string())),
            );
            rec.set(
                "piece_lens",
                PyVal::List(
                    used.iter()
                        .map(|x| PyVal::Num(PyNum::new(py_len(x).to_string())))
                        .collect(),
                ),
            );
            rec.set(
                "input_len",
                PyVal::Num(PyNum::new(py_len(&answer).to_string())),
            );
        }
        "dump" => {
            let v = must_load(d.get("value_json"))?;
            let dumped = py_dumps(&v).map_err(|e| fail("ValueError", format!("{e:?}")))?;
            rec.set("dumped", PyVal::Str(dumped));
        }
        "encode" => {
            let text = get_str(d, "text").unwrap_or_default();
            rec.set("bytes_hex", PyVal::Str(hex_of(&encode_utf8_strict(&text))));
        }
        "heartbeat" => return heartbeat_case(d),
        _ => return Err(fail("Error", format!("未知用例 kind: {kind}"))),
    }
    Ok(rec)
}

/// `--frames-cases`：`{now?, cases:[{id,kind,...}]}` ⇒ `{id:{hex|frames_hex|…|error}}`。
pub fn frames_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let now = root.get("now").and_then(num_f64).unwrap_or(1_700_000_000.0);
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let rec = match run_frames_case(d, now) {
                Ok(r) => r,
                Err((name, msg)) => {
                    let mut r = PyDict::new();
                    r.set("error", PyVal::Str(format!("{name}: {msg}")));
                    r
                }
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --http-cases ──────────────────────────────────────────────────────
