//! HTTP 壳对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

struct HttpGw {
    api_key: String,
    models: Vec<PyVal>,
    throw_models: Option<String>,
}

impl HandlerGateway for HttpGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn upstream_models(&mut self, _course: &str) -> Result<Vec<PyVal>, String> {
        if let Some(m) = &self.throw_models {
            return Err(m.clone());
        }
        Ok(self.models.clone())
    }
}

struct HttpDeps {
    env: BTreeMap<String, String>,
    fresh: Freshness,
    env_report: PyVal,
    throw_env: Option<String>,
}

impl Deps for HttpDeps {
    fn freshness(&self) -> Freshness {
        self.fresh.clone()
    }
    fn env_report(&self) -> Result<PyVal, String> {
        if let Some(m) = &self.throw_env {
            return Err(m.clone());
        }
        Ok(self.env_report.clone())
    }
    fn env_map(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

pub fn str_map(v: Option<&PyVal>) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Some(PyVal::Dict(d)) = v {
        for (k, val) in d.iter() {
            out.insert(k.clone(), py_str(val));
        }
    }
    out
}

fn freshness_of(v: Option<&PyVal>) -> Freshness {
    let Some(PyVal::Dict(d)) = v else {
        return Freshness::default();
    };
    Freshness {
        fresh: match d.get("fresh") {
            Some(PyVal::Bool(b)) => Some(*b),
            _ => None,
        },
        started_at_iso: get_str(d, "started_at_iso").unwrap_or_default(),
        source_newest_iso: get_str(d, "source_newest_iso").unwrap_or_default(),
        stale_files: match d.get("stale_files") {
            Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
            _ => Vec::new(),
        },
    }
}

pub fn hex_to_bytes(s: &str) -> Vec<u8> {
    let b = s.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i + 1 < b.len() {
        let (Some(hi), Some(lo)) = ((b[i] as char).to_digit(16), (b[i + 1] as char).to_digit(16))
        else {
            break;
        };
        out.push((hi * 16 + lo) as u8);
        i += 2;
    }
    out
}

pub fn headers_py(h: &[(String, String)]) -> PyVal {
    PyVal::List(
        h.iter()
            .map(|(k, v)| PyVal::List(vec![PyVal::Str(k.clone()), PyVal::Str(v.clone())]))
            .collect(),
    )
}

/// `--http-cases`：`{api_key?, models?, freshness?, env_report?, cases:[…]}` ⇒
/// `{id:{raised,status,headers,body_hex,log_fields}}`。
pub fn http_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let models: Vec<PyVal> = match fx.get("models") {
        Some(PyVal::List(l)) => l.clone(),
        _ => Vec::new(),
    };
    let fx_api_key = get_str(&fx, "api_key").unwrap_or_default();
    let fx_throw_models = matches!(fx.get("throw_models"), Some(PyVal::Bool(true)));
    let fx_throw_env = matches!(fx.get("throw_env"), Some(PyVal::Bool(true)));
    let fx_models_msg = get_str(&fx, "throw_models_msg").unwrap_or_else(|| "boom".to_owned());
    let fx_env_msg = get_str(&fx, "throw_env_msg").unwrap_or_else(|| "env boom".to_owned());
    let fx_fresh = fx.get("freshness").cloned();
    let fx_report = fx.get("env_report").cloned().unwrap_or(PyVal::None);

    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let env = str_map(d.get("env"));
            let api_key = get_str(d, "api_key").unwrap_or_else(|| fx_api_key.clone());
            let throw_models = match d.get("throw_models") {
                Some(PyVal::Bool(b)) => *b,
                _ => fx_throw_models,
            };
            let throw_env = match d.get("throw_env") {
                Some(PyVal::Bool(b)) => *b,
                _ => fx_throw_env,
            };
            let mut gw = HttpGw {
                api_key,
                models: models.clone(),
                throw_models: if throw_models {
                    Some(fx_models_msg.clone())
                } else {
                    None
                },
            };
            let deps = HttpDeps {
                env: env.clone(),
                fresh: freshness_of(fx_fresh.as_ref()),
                env_report: fx_report.clone(),
                throw_env: if throw_env {
                    Some(fx_env_msg.clone())
                } else {
                    None
                },
            };
            let body = match get_str(d, "body_hex") {
                Some(h) => hex_to_bytes(&h),
                None => get_str(d, "body").unwrap_or_default().into_bytes(),
            };
            let req = Request {
                method: get_str(d, "method").unwrap_or_else(|| "GET".to_owned()),
                path: get_str(d, "path").unwrap_or_else(|| "/".to_owned()),
                headers: str_map(d.get("headers")),
                body,
            };

            let mut rec = PyDict::new();
            let early: Result<
                (Option<polymas::server::handler::Response>, Option<PyDict>),
                String,
            > = if req.method == "GET" {
                Ok((Some(handle_get(&mut gw, &req, &deps)), None))
            } else {
                handle_post_early(&gw, &req).map(|pe| (pe.resp, pe.log_fields))
            };
            match early {
                Ok((resp, log_fields)) => {
                    rec.set("raised", PyVal::Bool(false));
                    rec.set(
                        "status",
                        match &resp {
                            Some(r) => PyVal::Num(PyNum::new(r.status.to_string())),
                            None => PyVal::None,
                        },
                    );
                    rec.set(
                        "headers",
                        resp.as_ref()
                            .map(|r| headers_py(&r.headers))
                            .unwrap_or_else(|| PyVal::List(Vec::new())),
                    );
                    rec.set(
                        "body_hex",
                        PyVal::Str(resp.as_ref().map(|r| hex_of(&r.body)).unwrap_or_default()),
                    );
                    rec.set(
                        "log_fields",
                        match log_fields {
                            Some(d) => PyVal::Dict(d),
                            None => PyVal::None,
                        },
                    );
                }
                Err(_) => {
                    // Python 侧异常冒出去 ⇒ 连接被重置（runHttpCase 记 raised）
                    rec.set("raised", PyVal::Bool(true));
                    rec.set("status", PyVal::None);
                    rec.set("headers", PyVal::List(Vec::new()));
                    rec.set("body_hex", PyVal::Str(String::new()));
                    rec.set("log_fields", PyVal::None);
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --reasoning-cases ─────────────────────────────────────────────────
