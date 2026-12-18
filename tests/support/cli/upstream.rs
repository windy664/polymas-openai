//! 上游传输对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

/// `--prompt-batch`：`{items:[{id,file}]}` + 语料 ⇒ `{id:{text}}`。
pub fn prompt_batch(
    env: &dyn Env,
    index_json: &str,
    files: &BTreeMap<String, String>,
) -> Result<String, CliError> {
    let parsed = py_loads(index_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(idx) = parsed else {
        return Err(CliError::Build("index 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(items)) = idx.get("items") {
        for it in items {
            let PyVal::Dict(d) = it else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let Some(PyVal::Str(file)) = d.get("file") else {
                continue;
            };
            let Some(text) = files.get(file) else {
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            let parsed_rec =
                py_loads(&read_text(text)).map_err(|e| CliError::Build(format!("{e:?}")))?;
            let PyVal::Dict(rec) = parsed_rec else {
                return Err(CliError::Build("语料不是 dict".to_owned()));
            };
            let messages = rec.get("messages").cloned().unwrap_or(PyVal::None);
            let tools = rec.get("tools").cloned().unwrap_or(PyVal::None);
            let compact = matches!(rec.get("compact_lite"), Some(PyVal::Bool(true)));
            let forward_system = matches!(rec.get("forward_system"), Some(PyVal::Bool(true)));
            let (_, quest) = pick_quest(env, &messages, "");
            let text = if compact {
                build_plain_question(env, &messages, &quest, forward_system, false)
            } else {
                let mut diag = JsonDiag::new();
                build_agent_question(
                    env,
                    &messages,
                    &tools,
                    &quest,
                    forward_system,
                    "",
                    ProtoFamily::Empty,
                    &AgentBuildOpts::default(),
                    &mut diag,
                )
            }
            .map_err(|e| CliError::Build(format!("{e:?}")))?;
            let mut r = PyDict::new();
            r.set("text", PyVal::Str(text));
            out.set(id, PyVal::Dict(r));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --upstream-cases ──────────────────────────────────────────────────

enum UpAbort {
    /// TS `isConfigError` ⇒ 整条 case 记 `{error: "config_error"}`
    Config,
    /// TS 抛出去 ⇒ 整个 --upstream-cases 进程非零退出
    Unknown(String),
}

fn up_config_err() -> PyDict {
    let mut r = PyDict::new();
    r.set("error", PyVal::Str("config_error".to_owned()));
    r
}

fn hex_vecs(v: Option<&PyVal>) -> Vec<Vec<u8>> {
    str_vec(v).iter().map(|h| hex_to_bytes(h)).collect()
}

struct QueueTransport {
    q: Vec<(i64, Vec<u8>)>,
    calls: usize,
}

impl Transport for QueueTransport {
    fn post(&mut self, _req: &PostRequest) -> HttpResponse {
        let resp = if self.q.is_empty() {
            HttpResponse {
                status: 0,
                headers: Vec::new(),
                body: Vec::new(),
            }
        } else {
            let i = self.calls.min(self.q.len() - 1);
            HttpResponse {
                status: self.q[i].0,
                headers: Vec::new(),
                body: self.q[i].1.clone(),
            }
        };
        self.calls += 1;
        resp
    }
}

fn run_upstream_case(env: &dyn Env, d: &PyDict, tmp: &str) -> Result<PyDict, UpAbort> {
    let kind = get_str(d, "kind").unwrap_or_default();
    match kind.as_str() {
        "body" => {
            let cfg_err = |_e| UpAbort::Config;
            let rec = request_shape(
                env,
                &get_str(d, "app_code").unwrap_or_default(),
                &get_str(d, "question").unwrap_or_default(),
                &get_str(d, "model").unwrap_or_else(|| DEFAULT_MODEL.to_owned()),
                &get_str(d, "clean_time").unwrap_or_default(),
                d.get("now").and_then(num_f64).unwrap_or(0.0) as i64,
                &get_str(d, "rand_full").unwrap_or_default(),
                d.get("timeout").and_then(num_f64).map(|x| x as i64),
                &get_str(d, "path").unwrap_or_else(|| CHAT_PATH.to_owned()),
            )
            .map_err(cfg_err)?;
            Ok(rec)
        }
        "sse" | "chat_once" => {
            let chunks = hex_vecs(d.get("chunks_hex"));
            let refs: Vec<&[u8]> = chunks.iter().map(|c| c.as_slice()).collect();
            let (events, error) = parse_sse_chunks(&refs);
            let mut r = PyDict::new();
            if let Some(e) = error {
                r.set("error", PyVal::Str(e));
                return Ok(r);
            }
            if kind == "sse" {
                r.set(
                    "events",
                    PyVal::List(
                        events
                            .iter()
                            .map(|(k, t)| {
                                PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(t.clone())])
                            })
                            .collect(),
                    ),
                );
            } else {
                let o = chat_once(&events);
                r.set("answer", PyVal::Str(o.answer));
                r.set("reasoning", PyVal::Str(o.reasoning));
                r.set("events", str_list(o.events));
            }
            Ok(r)
        }
        "decode" => {
            let bytes = hex_to_bytes(&get_str(d, "bytes_hex").unwrap_or_default());
            let mut r = PyDict::new();
            r.set("text", PyVal::Str(py_decode_utf8_replace(&bytes)));
            Ok(r)
        }
        "splitlines" => {
            let mut r = PyDict::new();
            r.set(
                "lines",
                str_list(py_splitlines(&get_str(d, "text").unwrap_or_default())),
            );
            Ok(r)
        }
        "unquote" => {
            let mut r = PyDict::new();
            r.set(
                "text",
                PyVal::Str(py_unquote(&get_str(d, "text").unwrap_or_default())),
            );
            Ok(r)
        }
        "sysprompt" => {
            let mut r = PyDict::new();
            r.set(
                "text",
                PyVal::Str(polymas::upstream::body::system_prompt(env)),
            );
            Ok(r)
        }
        "timeout" => {
            let cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let ns: Vec<i64> = match d.get("prompt_chars") {
                Some(PyVal::List(l)) => {
                    l.iter().map(|v| num_f64(v).unwrap_or(0.0) as i64).collect()
                }
                _ => Vec::new(),
            };
            let mut r = PyDict::new();
            r.set(
                "timeouts",
                PyVal::List(
                    ns.iter()
                        .map(|n| PyVal::Num(PyNum::new(cfg.timeout_for(Some(*n)).to_string())))
                        .collect(),
                ),
            );
            Ok(r)
        }
        "cookie_file" => {
            let name = get_str(d, "cookie_file").unwrap_or_default();
            let path = format!("{tmp}/{name}");
            let m = load_cookie_file(&path).map_err(|_| UpAbort::Config)?;
            let mut r = PyDict::new();
            r.set(
                "mapping",
                PyVal::Str(py_dumps(&PyVal::Dict(m)).unwrap_or_default()),
            );
            Ok(r)
        }
        "cookie_value" => {
            let mut r = PyDict::new();
            r.set(
                "value",
                PyVal::Str(cookie_value(
                    &get_str(d, "cookie").unwrap_or_default(),
                    &get_str(d, "name").unwrap_or_default(),
                )),
            );
            Ok(r)
        }
        "jwt_field" => {
            let mut r = PyDict::new();
            r.set(
                "value",
                PyVal::Str(jwt_field(
                    &get_str(d, "token").unwrap_or_default(),
                    &get_str(d, "field").unwrap_or_default(),
                )),
            );
            Ok(r)
        }
        "uinfo_field" => {
            let mut r = PyDict::new();
            match uinfo_field(
                &get_str(d, "uinfo").unwrap_or_default(),
                &get_str(d, "field").unwrap_or_default(),
            ) {
                Ok(v) => r.set("value", PyVal::Str(v)),
                Err(CredsError::NonDictPayload) => {
                    r.set("error", PyVal::Str("non_dict_payload".to_owned()))
                }
                Err(_) => r.set("error", PyVal::Str("non_dict_payload".to_owned())),
            }
            Ok(r)
        }
        "auth_expired" => {
            let mut r = PyDict::new();
            match py_loads(&get_str(d, "obj_json").unwrap_or_default()) {
                Ok(v) => r.set("expired", PyVal::Bool(is_auth_expired(&v))),
                Err(_) => r.set("error", PyVal::Str("bad_json".to_owned())),
            }
            Ok(r)
        }
        "json_or_sse" => {
            let raw: Option<Vec<u8>> = match get_str(d, "raw_hex") {
                Some(h) => Some(hex_to_bytes(&h)),
                None => get_str(d, "raw").map(|s| s.into_bytes()),
            };
            let d2 = json_or_sse(raw.as_deref());
            let mut r = PyDict::new();
            r.set(
                "obj",
                PyVal::Str(py_dumps(&PyVal::Dict(d2)).unwrap_or_default()),
            );
            Ok(r)
        }
        "post_json" => {
            let cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let mut r = PyDict::new();
            let body = match py_loads(&get_str(d, "body_json").unwrap_or_default()) {
                Ok(PyVal::Dict(b)) => b,
                _ => {
                    r.set("error", PyVal::Str("bad_body_json".to_owned()));
                    return Ok(r);
                }
            };
            let q: Vec<(i64, Vec<u8>)> = match d.get("responses") {
                Some(PyVal::List(l)) => l
                    .iter()
                    .map(|x| {
                        let PyVal::Dict(rd) = x else {
                            return (0, Vec::new());
                        };
                        (
                            rd.get("status").and_then(num_f64).unwrap_or(0.0) as i64,
                            hex_to_bytes(&get_str(rd, "raw_hex").unwrap_or_default()),
                        )
                    })
                    .collect(),
                _ => Vec::new(),
            };
            let refresh_flag = matches!(d.get("refresh"), Some(v) if py_truthy(v));
            let mut transport = QueueTransport { q, calls: 0 };
            let mut refresh_calls = 0i64;
            let mut refresh = || {
                refresh_calls += 1;
                refresh_flag
            };
            let out = post_json(
                &cfg,
                &get_str(d, "path").unwrap_or_default(),
                &body,
                &mut transport,
                Some(&mut refresh),
            );
            let calls = transport.calls as i64;
            r.set("result", PyVal::Str(py_dumps(&out).unwrap_or_default()));
            r.set("calls", PyVal::Num(PyNum::new(calls.to_string())));
            r.set(
                "refresh_calls",
                PyVal::Num(PyNum::new(refresh_calls.to_string())),
            );
            Ok(r)
        }
        "creds" => {
            let mut cfg = UpstreamConfig::from_env(env).map_err(|_| UpAbort::Config)?;
            let sidecar: Option<PyDict> = match d.get("sidecar") {
                Some(PyVal::Dict(sm)) => Some(sm.clone()),
                _ => None,
            };
            let args: Rc<RefCell<Vec<String>>> = Rc::new(RefCell::new(Vec::new()));
            let mut fetch = |ssh: &str, ctr: &str| -> Option<PyDict> {
                let mut a = args.borrow_mut();
                a.clear();
                a.push(ssh.to_owned());
                a.push(ctr.to_owned());
                sidecar.clone()
            };
            let allow_write = matches!(d.get("write_cookie_file"), Some(v) if py_truthy(v))
                && !tmp.is_empty()
                && cfg.cookie_file.starts_with(tmp);
            let mut write = |path: &str, m: &PyDict| write_cookie_file(path, m);
            let school = get_str(d, "fetch_school_id");
            let mut school_cb = || school.clone().unwrap_or_default();
            let opts = LoadOptions {
                fetch_sidecar: Some(&mut fetch),
                write_cookie_file: if allow_write { Some(&mut write) } else { None },
                fetch_school_id: if school.is_some() {
                    Some(&mut school_cb)
                } else {
                    None
                },
            };
            let mut r = PyDict::new();
            match load_credentials(&mut cfg, opts) {
                Ok((message, src)) => {
                    r.set("message", PyVal::Str(message));
                    r.set("cred_source", PyVal::Str(src));
                    r.set("cookie", PyVal::Str(cfg.cookie));
                    r.set("token", PyVal::Str(cfg.token));
                    r.set("zhsuid", PyVal::Str(cfg.zhsuid));
                    r.set("user_nid", PyVal::Str(cfg.user_nid));
                    r.set("cas_token", PyVal::Str(cfg.cas_token));
                    r.set("school_id", PyVal::Str(cfg.school_id));
                    r.set("sidecar_args", str_list(args.borrow().clone()));
                }
                Err(CredsError::NonDictPayload) => {
                    r.set("error", PyVal::Str("non_dict_payload".to_owned()));
                }
                Err(e) => {
                    r.set("error", PyVal::Str(e.to_string()));
                    r.set("error_kind", PyVal::Str("credentials_missing".to_owned()));
                }
            }
            Ok(r)
        }
        _ => Err(UpAbort::Unknown(kind)),
    }
}

/// `--upstream-cases`：16 种 kind（body / sse / chat_once / … / creds）。
pub fn upstream_cases(env: &dyn Env, cases_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let rec = match run_upstream_case(env, d, tmp) {
                Ok(r) => r,
                Err(UpAbort::Config) => up_config_err(),
                Err(UpAbort::Unknown(k)) => {
                    return Err(CliError::Build(format!("Error: 未知用例 kind: {k}")));
                }
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --chat-cases ──────────────────────────────────────────────────────
