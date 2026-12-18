//! 日志层对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

pub fn as_list(v: &PyVal) -> Vec<PyVal> {
    match v {
        PyVal::List(l) => l.clone(),
        _ => Vec::new(),
    }
}

// ── --log-cases ───────────────────────────────────────────────────────

fn log_env(fx: &PyDict, d: &PyDict, dir: &str) -> LogEnv {
    let mut out: LogEnv = HashMap::new();
    if let Some(PyVal::Dict(base)) = fx.get("base_env") {
        for (k, v) in base.iter() {
            out.insert(k.clone(), py_str(v));
        }
    }
    if let Some(PyVal::Dict(own)) = d.get("env") {
        for (k, v) in own.iter() {
            out.insert(k.clone(), py_str(v));
        }
    }
    out.into_iter()
        .map(|(k, v)| (k, v.replace("__DIR__", dir)))
        .collect()
}

fn read_hex_if_exists(p: &str) -> PyVal {
    match std::fs::read(p) {
        Ok(b) => PyVal::Str(hex_of(&b)),
        Err(_) => PyVal::None,
    }
}

fn log_err(e: PyError) -> String {
    format!("{}: {}", e.py_name, e.msg)
}

fn apply_cap(c: Option<&PyVal>) {
    match c {
        None | Some(PyVal::None) => reset_reasoning_cap_provider(),
        Some(v) => {
            let n = num_f64(v).unwrap_or(0.0);
            set_reasoning_cap_provider(Box::new(move || n));
        }
    }
}

/// `--log-cases`：54 个日志用例（真文件系统写在固定 tmp 下）。
pub fn log_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = get_str(d, "kind").unwrap_or_default();
            let dir = format!("{tmp}/{id}");
            let now = d.get("now").and_then(num_f64).unwrap_or(1_700_000_000.0);
            let env = log_env(&fx, d, &dir);
            let hms = py_strftime_hms(now, 0);

            let rec: Result<PyVal, String> = (|| -> Result<PyVal, String> {
                let mut r = PyDict::new();
                match kind.as_str() {
                    "default_path" => {
                        r.set("path", PyVal::Str(log_default_path(&env)));
                    }
                    "content_enabled" => {
                        r.set("value", PyVal::Bool(content_enabled(&env)));
                    }
                    "full_enabled" => {
                        r.set("value", PyVal::Bool(full_enabled(&env)));
                    }
                    "incoming_path" => {
                        r.set("path", PyVal::Str(incoming_path(&env)));
                    }
                    "scale" => {
                        let v = must_load(d.get("value_json")).map_err(fail_str)?;
                        r.set("text", PyVal::Str(py_scale(&v).map_err(log_err)?));
                    }
                    "shape" => {
                        let v = must_load(d.get("value_json")).map_err(fail_str)?;
                        r.set("text", PyVal::Str(shape(&v)));
                    }
                    "human" => {
                        apply_cap(d.get("cap"));
                        let rec_v = must_load(d.get("rec_json")).map_err(fail_str)?;
                        let PyVal::Dict(rec_d) = rec_v else {
                            return Err("Error: rec 必须是 dict".to_owned());
                        };
                        let mut capfn = || reasoning_cap();
                        r.set(
                            "line",
                            PyVal::Str(human(&rec_d, &hms, &mut capfn).map_err(log_err)?),
                        );
                    }
                    "rotate" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        if let Some(PyVal::Dict(files)) = d.get("files") {
                            for (name, content) in files.iter() {
                                std::fs::write(format!("{dir}/{name}"), py_str(content))
                                    .map_err(|e| e.to_string())?;
                            }
                        }
                        let target = get_str(d, "target").unwrap_or_default();
                        let max_bytes = d.get("max_bytes").and_then(num_f64).unwrap_or(0.0);
                        let keep = d.get("keep").and_then(num_f64).unwrap_or(0.0);
                        rotate(&format!("{dir}/{target}"), max_bytes as u64, keep as u32);
                        let mut names: Vec<String> = std::fs::read_dir(&dir)
                            .map_err(|e| e.to_string())?
                            .filter_map(|e| e.ok())
                            .map(|e| e.file_name().to_string_lossy().into_owned())
                            .collect();
                        names.sort();
                        let mut listing = PyDict::new();
                        for n in names {
                            let size = std::fs::metadata(format!("{dir}/{n}"))
                                .map(|m| m.len())
                                .unwrap_or(0);
                            listing.set(n, PyVal::Num(PyNum::new(size.to_string())));
                        }
                        r.set("listing", PyVal::Dict(listing));
                    }
                    "event" | "request" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        apply_cap(d.get("cap"));
                        let fields = match d.get("fields_json") {
                            Some(v) if !matches!(v, PyVal::None) => {
                                let parsed = must_load(Some(v)).map_err(fail_str)?;
                                match parsed {
                                    PyVal::Dict(x) => Some(x),
                                    _ => return Err("Error: fields 必须是 dict".to_owned()),
                                }
                            }
                            _ => None,
                        };
                        let mut lines: Vec<String> = Vec::new();
                        let ctx = LogCtx {
                            env: &env,
                            now,
                            hms: &hms,
                        };
                        {
                            let mut sink = |l: &str| lines.push(l.to_owned());
                            let res = if kind == "request" {
                                request(&ctx, fields.as_ref(), Some(&mut sink))
                            } else {
                                event(
                                    &ctx,
                                    &get_str(d, "name").unwrap_or_default(),
                                    fields.as_ref(),
                                    Some(&mut sink),
                                )
                            };
                            res.map_err(log_err)?;
                        }
                        let p = log_default_path(&env);
                        r.set("stdout", str_list(lines));
                        r.set(
                            "file_hex",
                            if p.is_empty() {
                                PyVal::None
                            } else {
                                read_hex_if_exists(&p)
                            },
                        );
                    }
                    "summarize" => {
                        let body = must_load(d.get("body_json")).map_err(fail_str)?;
                        let dumped = summarize_body(&body, &env);
                        r.set(
                            "dumped",
                            PyVal::Str(py_dumps(&PyVal::Dict(dumped)).unwrap_or_default()),
                        );
                    }
                    "incoming" => {
                        let _ = std::fs::remove_dir_all(&dir);
                        std::fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
                        let extra = match d.get("extra_json") {
                            Some(v) if !matches!(v, PyVal::None) => {
                                let parsed = must_load(Some(v)).map_err(fail_str)?;
                                match parsed {
                                    PyVal::Dict(x) => Some(x),
                                    _ => return Err("Error: extra 必须是 dict".to_owned()),
                                }
                            }
                            _ => None,
                        };
                        let body = must_load(d.get("body_json")).map_err(fail_str)?;
                        let ctx = LogCtx {
                            env: &env,
                            now,
                            hms: &hms,
                        };
                        incoming(&ctx, Some(&body), extra.as_ref());
                        r.set(
                            "in_hex",
                            read_hex_if_exists(&format!("{dir}/requests_in.jsonl")),
                        );
                        r.set(
                            "full_hex",
                            read_hex_if_exists(&format!("{dir}/requests_full.jsonl")),
                        );
                    }
                    _ => return Err(format!("Error: 未知用例 kind: {kind}")),
                }
                Ok(PyVal::Dict(r))
            })();
            reset_reasoning_cap_provider();
            match rec {
                Ok(v) => out.set(id, v),
                Err(msg) => {
                    let mut r = PyDict::new();
                    r.set("error", PyVal::Str(msg));
                    out.set(id, PyVal::Dict(r));
                }
            }
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --runtime-cases ───────────────────────────────────────────────────
