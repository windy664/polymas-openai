//! auto 自适应对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

struct SpIo {
    env: BTreeMap<String, String>,
    now_seq: Vec<f64>,
    r_seq: Vec<f64>,
    i_seq: Vec<f64>,
    i: Cell<usize>,
    j: Cell<usize>,
    k: Cell<usize>,
    randint_calls: RefCell<Vec<PyVal>>,
    random_calls: Cell<i64>,
}

fn pick_seq(seq: &[f64], idx: usize) -> f64 {
    if seq.is_empty() {
        return 0.0;
    }
    seq[idx.min(seq.len() - 1)]
}

impl SpeedIo for SpIo {
    fn now(&self) -> f64 {
        let v = pick_seq(&self.now_seq, self.i.get());
        self.i.set(self.i.get() + 1);
        v
    }
    fn random(&self) -> f64 {
        self.random_calls.set(self.random_calls.get() + 1);
        let v = pick_seq(&self.r_seq, self.j.get());
        self.j.set(self.j.get() + 1);
        v
    }
    fn randint(&self, lo: i64, hi: i64) -> i64 {
        self.randint_calls.borrow_mut().push(PyVal::List(vec![
            PyVal::Num(PyNum::new(lo.to_string())),
            PyVal::Num(PyNum::new(hi.to_string())),
        ]));
        let raw = pick_seq(&self.i_seq, self.k.get()) as i64;
        self.k.set(self.k.get() + 1);
        let m = hi - lo + 1;
        // TS: a + (((v % m) + m) % m)
        lo + (((raw % m) + m) % m)
    }
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

fn speed_err(e: &polymas::catalog::speed::PyNamedError) -> PyVal {
    err_rec(&e.py_name, &e.message)
}

fn mk_speed(io: &SpIo, path: &str, ctor: &PyDict) -> SpeedRegistry {
    let num = |k: &str, d: f64| ctor.get(k).and_then(num_f64).unwrap_or(d);
    SpeedRegistry::new(
        io,
        &RealSpeedFs,
        Some(path),
        num("min_samples", 3.0) as i64,
        num("explore", 0.15),
        num("success_floor", 0.8),
        num("tool_floor", 0.0),
    )
}

/// `--speed-cases`：与 TS `runSpeedCase` 同序；输出用 pyDumps（NaN/Infinity 字面量）。
pub fn speed_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let fs = RealSpeedFs;
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let dir = format!("{tmp}/{id}");
            let _ = std::fs::remove_dir_all(&dir);
            std::fs::create_dir_all(&dir).map_err(|e| CliError::Io(e.to_string()))?;
            if let Some(PyVal::Dict(disk)) = d.get("disk") {
                for (name, text) in disk.iter() {
                    let fp = format!("{dir}/{name}");
                    if let Some(parent) = std::path::Path::new(&fp).parent() {
                        std::fs::create_dir_all(parent).map_err(|e| CliError::Io(e.to_string()))?;
                    }
                    std::fs::write(&fp, py_str(text)).map_err(|e| CliError::Io(e.to_string()))?;
                }
            }
            let ctor = match d.get("ctor") {
                Some(PyVal::Dict(v)) => v.clone(),
                _ => PyDict::new(),
            };
            let rel = get_str(&ctor, "path").unwrap_or_default();
            let path = format!(
                "{dir}/{}",
                if rel.is_empty() {
                    "speed.json".to_owned()
                } else {
                    rel
                }
            );
            let mut env = str_map(d.get("env"));
            // ⚠️ TS 把 process.env.HOME 指到用例目录（default_path 用 homedir()）
            env.insert("HOME".to_owned(), dir.clone());
            let seq_of = |k: &str| -> Vec<f64> {
                match d.get(k) {
                    Some(PyVal::List(l)) => l.iter().map(|v| num_f64(v).unwrap_or(0.0)).collect(),
                    _ => Vec::new(),
                }
            };
            let io = SpIo {
                env: env.clone(),
                now_seq: seq_of("now_seq"),
                r_seq: seq_of("random_seq"),
                i_seq: seq_of("randint_seq"),
                i: Cell::new(0),
                j: Cell::new(0),
                k: Cell::new(0),
                randint_calls: RefCell::new(Vec::new()),
                random_calls: Cell::new(0),
            };

            let mut reg = mk_speed(&io, &path, &ctor);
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
                            "bucket_of" => PyVal::Num(PyNum::new(bucket_of(&get(0)).to_string())),
                            "bucket_label" => PyVal::Str(bucket_label(&get(0))),
                            "enabled" => PyVal::Bool(enabled(&env)),
                            "default_path" => PyVal::Str(default_path(&env)),
                            "record" => {
                                reg.record(&io, &fs, &get(0), &get(1), &get(2), &get(3), &get(4))
                                    .map_err(|e| speed_err(&e))?;
                                PyVal::None
                            }
                            "rank" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let r = reg
                                    .rank(&codes, &stat, Some(&prompt))
                                    .map_err(|e| speed_err(&e))?;
                                str_list(r)
                            }
                            "pick" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let tf = get(3);
                                let r = reg
                                    .pick(&io, &codes, &stat, Some(&prompt), Some(&tf))
                                    .map_err(|e| speed_err(&e))?;
                                PyVal::Str(r)
                            }
                            "pick_module" => {
                                let codes = as_list(&get(0));
                                let stat = as_list(&get(1));
                                let prompt = get(2);
                                let tf = get(3);
                                let r = pick_with(
                                    &io,
                                    &mut reg,
                                    &env,
                                    &codes,
                                    &stat,
                                    Some(&prompt),
                                    Some(&tf),
                                )
                                .map_err(|e| speed_err(&e))?;
                                PyVal::Str(r)
                            }
                            "snapshot" => PyVal::Dict(reg.snapshot()),
                            "bucket_stats" => PyVal::Dict(reg.bucket_stats()),
                            "reload" => {
                                reg = mk_speed(&io, &path, &ctor);
                                PyVal::None
                            }
                            "write_disk" => {
                                let _ = fs.write(&path, &py_str(&get(0)));
                                PyVal::None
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
            res.set(
                "randint_calls",
                PyVal::List(io.randint_calls.borrow().clone()),
            );
            res.set(
                "random_calls",
                PyVal::Num(PyNum::new(io.random_calls.get().to_string())),
            );
            let exists = fs.exists(&path);
            res.set("file_exists", PyVal::Bool(exists));
            res.set(
                "file_text",
                if exists {
                    PyVal::Str(fs.read(&path).unwrap_or_default())
                } else {
                    PyVal::None
                },
            );
            res.set("tmp_left", PyVal::Bool(fs.exists(&format!("{path}.tmp"))));
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}
