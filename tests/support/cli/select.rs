//! 选路对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

pub fn err_rec(py: &str, msg: &str) -> PyVal {
    let mut inner = PyDict::new();
    inner.set("py", PyVal::Str(py.to_owned()));
    inner.set("msg", PyVal::Str(msg.to_owned()));
    let mut d = PyDict::new();
    d.set("__err__", PyVal::Dict(inner));
    PyVal::Dict(d)
}

struct SelIo<'a> {
    agents: Option<&'a PyVal>,
    mapinfo: Option<&'a PyVal>,
    models: Option<&'a PyVal>,
    agent_calls: Cell<i64>,
    map_calls: Cell<i64>,
    models_calls: Cell<i64>,
}

impl SelectIo for SelIo<'_> {
    fn agent_of_course(&self, cid: &str) -> PyVal {
        self.agent_calls.set(self.agent_calls.get() + 1);
        match self.agents.and_then(|v| match v {
            PyVal::Dict(d) => d.get(cid),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => deep_copy(v),
            _ => PyVal::None,
        }
    }
    fn map_info(&self, cid: &str) -> Result<PyVal, CatalogPyError> {
        self.map_calls.set(self.map_calls.get() + 1);
        match self.mapinfo.and_then(|v| match v {
            PyVal::Dict(d) => d.get(cid),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => Ok(deep_copy(v)),
            _ => Ok(PyVal::Dict(PyDict::new())),
        }
    }
    fn models(&self, app_code: &PyVal) -> PyVal {
        self.models_calls.set(self.models_calls.get() + 1);
        let key = py_str(app_code);
        match self.models.and_then(|v| match v {
            PyVal::Dict(d) => d.get(&key),
            _ => None,
        }) {
            Some(v) if !matches!(v, PyVal::None) => deep_copy(v),
            _ => PyVal::List(Vec::new()),
        }
    }
}

pub fn catalog_err_of(e: &CatalogPyError) -> PyVal {
    err_rec(&e.py_name, &e.message)
}

/// `--select-cases`：44 个纯选路用例；输出用 **dumpAscii**（ensure_ascii=True）。
pub fn select_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let world = match d.get("world") {
                Some(PyVal::Dict(w)) => w.clone(),
                _ => PyDict::new(),
            };
            let courses = world.get("courses").cloned().unwrap_or(PyVal::None);
            let agents_v = world.get("agents").cloned();
            let map_v = world.get("mapinfo").cloned();
            let models_v = world.get("models").cloned();
            let cat_ret = world.get("catalog_ret").cloned();
            let codes: Option<BTreeSet<String>> = match world.get("codes") {
                Some(PyVal::List(l)) => Some(l.iter().map(py_str).collect()),
                _ => None,
            };
            let now = world.get("now").and_then(num_f64).unwrap_or(0.0);

            let base = build_static_aliases();
            let cat_aliases: Option<PyVal> = match &cat_ret {
                Some(PyVal::Dict(cr)) => Some(
                    cr.get("aliases")
                        .cloned()
                        .unwrap_or(PyVal::Dict(PyDict::new())),
                ),
                _ => None,
            };
            let tbl = alias_table(&base, cat_aliases.as_ref());

            let io = SelIo {
                agents: agents_v.as_ref(),
                mapinfo: map_v.as_ref(),
                models: models_v.as_ref(),
                agent_calls: Cell::new(0),
                map_calls: Cell::new(0),
                models_calls: Cell::new(0),
            };

            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a0 = list.get(1).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "static_aliases" => PyVal::Dict(base.clone()),
                            "kg_models" => PyVal::List(kg_assistant_models()),
                            "alias_table" => PyVal::Dict(tbl.clone()),
                            "match_model_code" => PyVal::Str(
                                match_model_code(&a0, codes.as_ref())
                                    .map_err(|e| catalog_err_of(&e))?,
                            ),
                            "split_model" => {
                                let (c0, m0) = split_model(&a0, &tbl, codes.as_ref())
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(vec![PyVal::Str(c0), PyVal::Str(m0)])
                            }
                            "resolve" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::Dict(r)
                            }
                            "resolve_cached" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r1 = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let r2 = resolve_target(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let mut o = PyDict::new();
                                o.set("r1", PyVal::Dict(r1));
                                o.set("r2", PyVal::Dict(r2));
                                o.set(
                                    "agent_calls",
                                    PyVal::Num(PyNum::new(io.agent_calls.get().to_string())),
                                );
                                o.set(
                                    "map_calls",
                                    PyVal::Num(PyNum::new(io.map_calls.get().to_string())),
                                );
                                o.set(
                                    "models_calls",
                                    PyVal::Num(PyNum::new(io.models_calls.get().to_string())),
                                );
                                PyVal::Dict(o)
                            }
                            "catalog" => {
                                let sorted: Option<Vec<String>> =
                                    codes.as_ref().map(|s| s.iter().cloned().collect());
                                PyVal::Dict(catalog_assemble(&courses, sorted.as_deref(), now))
                            }
                            "upstream_model_codes" => {
                                let r = upstream_model_codes(&courses, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                let mut sorted = r.out.clone();
                                sorted.sort();
                                let mut per = PyDict::new();
                                for (k, arr) in r.per.iter() {
                                    per.set(k.clone(), str_list(arr.clone()));
                                }
                                let mut o = PyDict::new();
                                o.set("out", str_list(sorted));
                                o.set("per", PyVal::Dict(per));
                                PyVal::Dict(o)
                            }
                            "upstream_models" => {
                                let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
                                let r = upstream_models(&a0, &courses, &mut agents, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(r)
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

// ── --speed-cases ─────────────────────────────────────────────────────
