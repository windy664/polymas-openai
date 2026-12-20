//! 运行时（熔断/游标/trace）对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

struct RtCfg {
    mode: String,
    value: PyVal,
    cfg: ConfigLike,
}

impl GatewayCfg for RtCfg {
    fn timeout_for(&self, prompt_chars: &PyVal) -> PyVal {
        if self.mode == "ret" {
            return self.value.clone();
        }
        if self.mode == "raise" {
            // TS 抛 ⇒ gateway_timeout_for 里 int() 失败 ⇒ 120
            return PyVal::Dict(PyDict::new());
        }
        // TS：cfg.timeoutFor 抛 ⇒ gateway_timeout_for 的 except 兜成 120
        cfg_timeout_for(&self.cfg, prompt_chars).unwrap_or_else(|_| PyVal::Dict(PyDict::new()))
    }
    fn timeout_long_chars(&self) -> PyVal {
        self.cfg.timeout_long_chars.clone()
    }
}

struct RtFsIo;

impl TraceIo for RtFsIo {
    fn makedirs(&self, d: &str) -> Result<(), String> {
        if let Ok(m) = std::fs::metadata(d) {
            if m.is_dir() {
                return Ok(());
            }
            return Err(format!("FileExistsError: [Errno 17] File exists: '{d}'"));
        }
        std::fs::create_dir_all(d).map_err(|e| e.to_string())
    }
    fn exists(&self, p: &str) -> Result<bool, String> {
        Ok(std::path::Path::new(p).exists())
    }
    fn getsize(&self, p: &str) -> Result<i64, String> {
        let m = std::fs::metadata(p).map_err(|e| e.to_string())?;
        // ⚠️ 目录的 `len()` 在 POSIX 上约 4096、在 Windows 上是 0
        // ⇒ 判据里的 `tr_rotate_dir`（trace 路径本身是个目录）会在 Windows 走另一条分支。
        // 这里把目录归一成 POSIX 口径，让三平台跑同一条逻辑（生产只写普通文件，不受影响）。
        if m.is_dir() {
            return Ok(4096);
        }
        Ok(m.len() as i64)
    }
    fn replace(&self, a: &str, b: &str) -> Result<(), String> {
        std::fs::rename(a, b).map_err(|e| e.to_string())
    }
    fn append_utf8(&self, p: &str, t: &str) -> Result<(), String> {
        use std::io::Write;
        if let Some(parent) = std::path::Path::new(p).parent()
            && !parent.as_os_str().is_empty()
        {
            let _ = std::fs::create_dir_all(parent);
        }
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(p)
            .map_err(|e| e.to_string())?;
        f.write_all(t.as_bytes()).map_err(|e| e.to_string())
    }
}

fn rt_list_dir(root: &str) -> PyDict {
    let mut out = PyDict::new();
    let Ok(rd) = std::fs::read_dir(root) else {
        return out;
    };
    let mut names: Vec<String> = rd
        .filter_map(|e| e.ok())
        .map(|e| e.file_name().to_string_lossy().into_owned())
        .collect();
    names.sort();
    for n in names {
        let f = format!("{root}/{n}");
        let Ok(md) = std::fs::metadata(&f) else {
            continue;
        };
        if md.is_dir() {
            out.set(n, PyVal::Str("!DIR".to_owned()));
            continue;
        }
        let text = std::fs::read(&f)
            .map(|b| py_decode_utf8_replace(&b))
            .unwrap_or_else(|_| "!UNREADABLE".to_owned());
        out.set(n, PyVal::Str(text));
    }
    out
}

fn rt_num(v: &PyVal) -> f64 {
    match v {
        PyVal::Num(n) => n.raw.parse::<f64>().unwrap_or(0.0),
        PyVal::Bool(b) => {
            if *b {
                1.0
            } else {
                0.0
            }
        }
        PyVal::None => 0.0,
        other => py_str(other).parse::<f64>().unwrap_or(0.0),
    }
}

pub fn num_out(v: f64) -> PyVal {
    if v.is_finite() && v.fract() == 0.0 && v.abs() < 9e15 {
        PyVal::Num(PyNum::new((v as i64).to_string()))
    } else {
        PyVal::Num(PyNum::new(polymas::protocol::pyjson::py_float_repr(v)))
    }
}

/// `--runtime-cases`：83 个运行时用例（真文件系统写在固定 tmp 下）。
pub fn runtime_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fsio = RtFsIo;
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let cid = id.clone();
            let world = match d.get("world") {
                Some(PyVal::Dict(w)) => w.clone(),
                _ => PyDict::new(),
            };
            let case_root = format!("{tmp}/{cid}");
            // cfg
            let cfg_d = match world.get("cfg") {
                Some(PyVal::Dict(v)) => v.clone(),
                _ => PyDict::new(),
            };
            let cfg = RtCfg {
                mode: get_str(&cfg_d, "mode").unwrap_or_default(),
                value: cfg_d.get("value").cloned().unwrap_or(PyVal::None),
                cfg: ConfigLike {
                    timeout: cfg_d.get("timeout").cloned().unwrap_or(PyVal::None),
                    timeout_long: cfg_d.get("timeout_long").cloned().unwrap_or(PyVal::None),
                    timeout_long_chars: cfg_d
                        .get("timeout_long_chars")
                        .cloned()
                        .unwrap_or(PyVal::None),
                },
            };
            let mut box_ = if get_str(&world, "tls_init").as_deref() == Some("empty") {
                TlsBox {
                    tls: Some(Tls::default()),
                }
            } else {
                new_tls_box()
            };
            let setter = get_str(&world, "up_setter").unwrap_or_default();
            let calls: Rc<RefCell<Vec<PyVal>>> = Rc::new(RefCell::new(Vec::new()));
            let mut br: BreakerState = new_breaker();
            // trace 规格
            let tr = match world.get("trace") {
                Some(PyVal::Dict(t)) => t.clone(),
                _ => PyDict::new(),
            };
            let tr_dir = get_str(&tr, "dir").unwrap_or_default();
            let tr_root = format!("{case_root}/{tr_dir}");
            let max_bytes = tr
                .get("max_bytes")
                .and_then(num_f64)
                .unwrap_or(268_435_456.0);
            let seeded = Cell::new(false);
            let seed = || {
                if seeded.get() {
                    return;
                }
                seeded.set(true);
                let _ = std::fs::remove_dir_all(&case_root);
                let _ = std::fs::create_dir_all(&case_root);
                if matches!(tr.get("dir_is_file"), Some(v) if py_truthy(v)) {
                    let _ = std::fs::write(&tr_root, "我是个文件，不是目录");
                    return;
                }
                let sd = match tr.get("seed_dirs") {
                    Some(PyVal::List(l)) => l.clone(),
                    _ => Vec::new(),
                };
                let sf = match tr.get("seed") {
                    Some(PyVal::Dict(m)) => Some(m.clone()),
                    _ => None,
                };
                let has_files = sf
                    .as_ref()
                    .map(|m| m.keys().next().is_some())
                    .unwrap_or(false);
                if sd.is_empty() && !has_files {
                    return;
                }
                let _ = std::fs::create_dir_all(&tr_root);
                for n in sd {
                    let _ = std::fs::create_dir_all(format!("{tr_root}/{}", py_str(&n)));
                }
                if let Some(m) = sf {
                    for (k, v) in m.iter() {
                        let _ = std::fs::write(format!("{tr_root}/{k}"), py_str(v));
                    }
                }
            };

            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a: Vec<PyVal> = list.iter().skip(1).cloned().collect();
                    let get = |i: usize| a.get(i).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "breaker_fail" => {
                                let args = as_list(&get(0));
                                breaker_fail(
                                    &mut br,
                                    args.get(2).map(rt_num).unwrap_or(0.0),
                                    args.first().unwrap_or(&PyVal::None),
                                    args.get(1).unwrap_or(&PyVal::None),
                                );
                                PyVal::None
                            }
                            "breaker_open" => PyVal::Bool(breaker_open(&br, rt_num(&get(0)))),
                            "breaker_ok" => {
                                breaker_ok(&mut br);
                                PyVal::None
                            }
                            "breaker_error" => {
                                let mut r = PyDict::new();
                                r.set("cls", PyVal::Str("RuntimeError".to_owned()));
                                r.set("msg", PyVal::Str(breaker_error_msg(&br)));
                                PyVal::Dict(r)
                            }
                            "breaker_state" => {
                                let mut r = PyDict::new();
                                r.set("fails", num_out(br.up_fails as f64));
                                r.set("timeouts", num_out(br.up_timeouts as f64));
                                r.set(
                                    "fail_at",
                                    PyVal::Num(PyNum::new(
                                        polymas::protocol::pyjson::py_float_repr(br.up_fail_at),
                                    )),
                                );
                                PyVal::Dict(r)
                            }
                            "timeout_for" => gateway_timeout_for(&cfg, &get(0)),
                            "cfg_timeout_for" => match cfg.mode.as_str() {
                                "ret" => cfg.value.clone(),
                                "raise" => {
                                    return Err(err_rec("RuntimeError", "cfg 炸了"));
                                }
                                _ => cfg_timeout_for(&cfg.cfg, &get(0))
                                    .map_err(|e| catalog_err_of(&e))?,
                            },
                            "long_ctx" => PyVal::Bool(long_ctx(&cfg, &get(0))),
                            "trace_max_bytes" => {
                                let raw = match get(0) {
                                    PyVal::None => None,
                                    v => Some(py_str(&v)),
                                };
                                PyVal::Num(PyNum::new(
                                    trace_max_bytes(raw.as_deref())
                                        .map_err(|e| catalog_err_of(&e))?
                                        .to_string(),
                                ))
                            }
                            "set_clean_time" => {
                                set_clean_time(&mut box_, &get(0));
                                PyVal::None
                            }
                            "take_clean_time" => take_clean_time(&mut box_),
                            "forward_clean_time" => {
                                calls.borrow_mut().clear();
                                if setter == "ok" {
                                    let calls2 = calls.clone();
                                    forward_clean_time(
                                        Some(move |v: &PyVal| calls2.borrow_mut().push(v.clone())),
                                        &get(0),
                                    );
                                } else {
                                    forward_clean_time(None::<fn(&PyVal)>, &get(0));
                                }
                                PyVal::List(calls.borrow().clone())
                            }
                            "reset_stream_events" => {
                                reset_stream_events(&mut box_);
                                PyVal::None
                            }
                            "note_stream_event" => {
                                let args = as_list(&get(0));
                                note_stream_event(
                                    &mut box_,
                                    args.first().unwrap_or(&PyVal::None),
                                    args.get(1).unwrap_or(&PyVal::None),
                                )
                                .map_err(|e| catalog_err_of(&e))?;
                                PyVal::None
                            }
                            "take_stream_events" => PyVal::List(take_stream_events(&mut box_)),
                            "trace" => {
                                let args = as_list(&get(0));
                                seed();
                                let opts = TraceOpts {
                                    trace_dir: PyVal::Str(if tr_dir.is_empty() {
                                        String::new()
                                    } else {
                                        tr_root.clone()
                                    }),
                                    now: args.get(2).map(rt_num).unwrap_or(0.0),
                                    kind: args.first().cloned().unwrap_or(PyVal::None),
                                    text: args.get(1).cloned().unwrap_or(PyVal::None),
                                    extra: if args.len() > 3 {
                                        args[3].clone()
                                    } else {
                                        PyVal::None
                                    },
                                    max_bytes,
                                };
                                trace_write(&fsio, &opts);
                                PyVal::Dict(rt_list_dir(&tr_root))
                            }
                            _ => return Err(err_rec("Error", &format!("未知 op: {name}"))),
                        })
                    })();
                    match v {
                        Ok(val) => ops_out.push(val),
                        Err(e) => ops_out.push(e),
                    }
                }
            }
            let mut res = PyDict::new();
            res.set("ops", PyVal::List(ops_out));
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(dump_ascii(&PyVal::Dict(out)))
}

// ── --catalog-cases ───────────────────────────────────────────────────
