//! 思考链闸门对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

fn cap_of(v: Option<&PyVal>) -> Option<i64> {
    match v {
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().ok().map(|x| x.trunc() as i64),
        _ => None,
    }
}

pub fn str_vec(v: Option<&PyVal>) -> Vec<String> {
    match v {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
    }
}

/// `--reasoning-cases`：strip / sanitize / gate / tool_calls。
pub fn reasoning_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = get_str(d, "kind").unwrap_or_default();
            let rec = match kind.as_str() {
                "strip" => {
                    let (o, n) = strip_reasoning_drafts(&get_str(d, "text").unwrap_or_default());
                    let mut r = PyDict::new();
                    r.set("out", PyVal::Str(o));
                    r.set("n", PyVal::Num(PyNum::new(n.to_string())));
                    r
                }
                "sanitize" => {
                    let text = get_str(d, "text").unwrap_or_default();
                    let cap = cap_of(d.get("cap"));
                    let want = matches!(d.get("want_info"), Some(PyVal::Bool(true)));
                    let mut info = PyDict::new();
                    let o =
                        sanitize_reasoning(&text, cap, if want { Some(&mut info) } else { None });
                    let mut r = PyDict::new();
                    r.set("out", PyVal::Str(o));
                    r.set("info", if want { PyVal::Dict(info) } else { PyVal::None });
                    r
                }
                "gate" => {
                    let mut g = ReasoningGate::new(cap_of(d.get("cap")));
                    let outs: Vec<String> =
                        str_vec(d.get("chunks")).iter().map(|x| g.feed(x)).collect();
                    let flush = g.flush();
                    let (cut, shown, total) = g.cut_info(cap_of(d.get("total")));
                    let mut ci = PyDict::new();
                    ci.set("cut", PyVal::Bool(cut));
                    ci.set("shown", PyVal::Num(PyNum::new(shown.to_string())));
                    ci.set("total", PyVal::Num(PyNum::new(total.to_string())));
                    let mut r = PyDict::new();
                    r.set("outs", str_list(outs));
                    r.set("flush", PyVal::Str(flush));
                    r.set("drafts", PyVal::Num(PyNum::new(g.drafts.to_string())));
                    r.set("sent", PyVal::Num(PyNum::new(g.sent.to_string())));
                    r.set("cut", PyVal::Bool(g.cut));
                    r.set("cut_info", PyVal::Dict(ci));
                    r
                }
                "tool_calls" => {
                    let calls: Vec<(String, String)> = match d.get("calls") {
                        Some(PyVal::List(l)) => l
                            .iter()
                            .map(|x| match x {
                                PyVal::List(p) => (
                                    p.first().map(py_str).unwrap_or_default(),
                                    p.get(1).map(py_str).unwrap_or_default(),
                                ),
                                _ => (String::new(), String::new()),
                            })
                            .collect(),
                        _ => Vec::new(),
                    };
                    let stamp = get_str(d, "stamp").unwrap_or_default();
                    let list: Vec<PyVal> = tool_calls_of(&calls, &stamp)
                        .into_iter()
                        .map(PyVal::Dict)
                        .collect();
                    let dumped = py_dumps(&PyVal::List(list))
                        .map_err(|e| CliError::Build(format!("{e:?}")))?;
                    let mut r = PyDict::new();
                    r.set("dumped", PyVal::Str(dumped));
                    r
                }
                // ⚠️ 与 TS 一致：runReasoningCase **不 catch** ⇒ 未知 kind 让整批中止
                _ => return Err(CliError::Build(format!("Error: 未知用例 kind: {kind}"))),
            };
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── --prompt-batch ────────────────────────────────────────────────────
