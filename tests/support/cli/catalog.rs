//! 课程目录对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

fn b64_decode(s: &str) -> Vec<u8> {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = Vec::new();
    let mut buf = 0u32;
    let mut bits = 0u32;
    for b in s.bytes() {
        if b == b'=' {
            break;
        }
        let Some(v) = T.iter().position(|&c| c == b) else {
            continue;
        };
        buf = (buf << 6) | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            out.push((buf >> bits) as u8);
            buf &= (1 << bits) - 1;
        }
    }
    out
}

struct CatVfsIo<'a> {
    vfs: &'a RefCell<HashMap<String, (f64, Vec<u8>)>>,
}

impl CatalogIo for CatVfsIo<'_> {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        match self.vfs.borrow().get(path) {
            Some((m, _)) => Ok(*m),
            None => Err(format!("OSError: No such file or directory: {path}")),
        }
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        let vfs = self.vfs.borrow();
        let Some((_, bytes)) = vfs.get(path) else {
            return Err(format!("OSError: No such file or directory: {path}"));
        };
        polymas::catalog::decode_utf8_strict(bytes)
            .map_err(|_| "TypeError: The encoded data was not valid for encoding utf-8".to_owned())
    }
}

struct CatRealIo;

impl CatalogIo for CatRealIo {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        let m = std::fs::metadata(path).map_err(|e| format!("OSError: {e}"))?;
        let t = m
            .modified()
            .map_err(|e| format!("OSError: {e}"))?
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        Ok(t)
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        let bytes = std::fs::read(path).map_err(|e| format!("OSError: {e}"))?;
        polymas::catalog::decode_utf8_strict(&bytes)
            .map_err(|_| "TypeError: The encoded data was not valid for encoding utf-8".to_owned())
    }
}

fn tier_cache_dump(cache: &CatTierCache) -> PyDict {
    let mut d = PyDict::new();
    d.set(
        "mtime",
        PyVal::Num(PyNum::new(polymas::protocol::pyjson::py_float_repr(
            cache.mtime,
        ))),
    );
    d.set(
        "smart",
        match &cache.smart {
            Some(v) => str_list(v.clone()),
            None => PyVal::None,
        },
    );
    d.set(
        "fast",
        match &cache.fast {
            Some(v) => str_list(v.clone()),
            None => PyVal::None,
        },
    );
    d
}

fn expand_units(v: &PyVal, units: &[PyVal]) -> PyVal {
    let PyVal::Str(s) = v else {
        return v.clone();
    };
    // `$uN`（字面反斜杠 + u + 数字）
    let Some(rest) = s.strip_prefix("\\u") else {
        return v.clone();
    };
    let Ok(idx) = rest.parse::<usize>() else {
        return v.clone();
    };
    let Some(PyVal::List(cps)) = units.get(idx) else {
        return v.clone();
    };
    let mut out = String::new();
    for cp in cps {
        if let Some(c) = num_f64(cp).and_then(|n| char::from_u32(n as u32)) {
            out.push(c);
        }
    }
    PyVal::Str(out)
}

/// `--catalog-cases`：72 个目录/档位用例（输出 dumpAscii 文本）。
pub fn catalog_cases(fixture_json: &str, tmp: &str) -> Result<String, CliError> {
    let parsed = py_loads(fixture_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(fx) = parsed else {
        return Err(CliError::Build("fixture 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = fx.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            // env
            let mut env: BTreeMap<String, String> = BTreeMap::new();
            if let Some(PyVal::Dict(e)) = d.get("env") {
                for (k, v) in e.iter() {
                    env.insert(k.clone(), py_str(v).replace("$TMP", tmp));
                }
            }
            let mut menv = polymas::config::MapEnv::new();
            for (k, v) in &env {
                menv = menv.with(k, v);
            }
            // vfs
            let vfs_cell: RefCell<HashMap<String, (f64, Vec<u8>)>> = RefCell::new(HashMap::new());
            let vfs = &vfs_cell;
            if let Some(PyVal::Dict(v)) = d.get("vfs") {
                for (path, ent) in v.iter() {
                    let PyVal::Dict(e) = ent else { continue };
                    let mtime = e.get("mtime").and_then(num_f64).unwrap_or(0.0);
                    let bytes = match e.get("b64") {
                        Some(PyVal::Str(b)) => b64_decode(b),
                        _ => py_str(e.get("text").unwrap_or(&PyVal::None)).into_bytes(),
                    };
                    vfs.borrow_mut().insert(path.clone(), (mtime, bytes));
                }
            }
            let io = CatVfsIo { vfs };
            let units: Vec<PyVal> = match d.get("units") {
                Some(PyVal::List(l)) => l.clone(),
                _ => Vec::new(),
            };
            let mut cache = new_tier_cache();
            let mut ops_out: Vec<PyVal> = Vec::new();
            if let Some(PyVal::List(ops)) = d.get("ops") {
                for op in ops {
                    let PyVal::List(list) = op else {
                        ops_out.push(err_rec("Error", "未知 op"));
                        continue;
                    };
                    let name = list.first().map(py_str).unwrap_or_default();
                    let a: Vec<PyVal> = list
                        .iter()
                        .skip(1)
                        .map(|x| expand_units(x, &units))
                        .collect();
                    let get = |i: usize| a.get(i).cloned().unwrap_or(PyVal::None);
                    let v: Result<PyVal, PyVal> = (|| {
                        Ok(match name.as_str() {
                            "gb_code" => match gb_code_str(&py_str(&get(0))) {
                                Some(code) => num_out(code as f64),
                                None => PyVal::None,
                            },
                            "gb_table_dump" => PyVal::List(
                                gb_table_dump()
                                    .into_iter()
                                    .map(|(ch, code)| {
                                        PyVal::List(vec![
                                            PyVal::Str(ch.to_string()),
                                            num_out(code as f64),
                                        ])
                                    })
                                    .collect(),
                            ),
                            "gb_scan" => {
                                let from = num_f64(&get(0)).unwrap_or(0.0) as i64;
                                let to = num_f64(&get(1)).unwrap_or(0.0) as i64;
                                let mut rows: Vec<PyVal> = Vec::new();
                                for cp in from..to {
                                    let Some(ch) = char::from_u32(cp as u32) else {
                                        continue;
                                    };
                                    if let Some(code) = polymas::catalog::gb_code(ch) {
                                        rows.push(PyVal::List(vec![
                                            num_out(cp as f64),
                                            num_out(code as f64),
                                        ]));
                                    }
                                }
                                PyVal::List(rows)
                            }
                            "pinyin_initial" => {
                                // ⚠️ TS 对 **ASCII 整串**做 upper（"ab" ⇒ "AB"）；
                                //    非 ASCII 只有单字能查表（多字 ⇒ gbCode 返回 null ⇒ ""）
                                let s = py_str(&get(0));
                                let r = if s.is_ascii() {
                                    if !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric())
                                    {
                                        s.to_ascii_uppercase()
                                    } else {
                                        String::new()
                                    }
                                } else if s.chars().count() == 1 {
                                    s.chars().next().map(pinyin_initial).unwrap_or_default()
                                } else {
                                    String::new()
                                };
                                PyVal::Str(r)
                            }
                            "bool_of_num" => {
                                // ⚠️ JS/TS：number 的 truthy 是 `v !== 0` ⇒ NaN **是** true
                                let n = py_str(&get(0)).parse::<f64>().unwrap_or(f64::NAN);
                                PyVal::Bool(n != 0.0)
                            }
                            "pinyin_initials" => PyVal::Str(pinyin_initials(&py_str(&get(0)))),
                            "strip_term" => PyVal::Str(strip_term(&get(0))),
                            "course_stable_key" => PyVal::Str(course_stable_key(&get(0))),
                            "course_items" => PyVal::List(
                                course_items(&get(0))
                                    .map_err(|e| catalog_err_of(&e))?
                                    .into_iter()
                                    .map(|it| {
                                        PyVal::List(vec![
                                            PyVal::Str(it.key),
                                            PyVal::Str(it.name),
                                            PyVal::Str(it.cid),
                                        ])
                                    })
                                    .collect(),
                            ),
                            "build_course_aliases" => PyVal::Dict(
                                build_course_aliases(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "build_course_index" => PyVal::Dict(
                                build_course_index(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "split_model_code" => {
                                let (a0, a1, a2) = split_model_code(&get(0));
                                PyVal::List(vec![PyVal::Str(a0), PyVal::Str(a1), PyVal::Str(a2)])
                            }
                            "build_model_aliases" => PyVal::Dict(
                                build_model_aliases(&get(0)).map_err(|e| catalog_err_of(&e))?,
                            ),
                            "build_combined_aliases" => PyVal::Dict(
                                build_combined_aliases(&get(0), &get(1))
                                    .map_err(|e| catalog_err_of(&e))?,
                            ),
                            "tier_file_path" => PyVal::Str(tier_file_path(&menv)),
                            "load_tiers" => {
                                let (s, f) = load_tiers(&mut cache, &menv, &io);
                                PyVal::List(vec![str_list(s), str_list(f)])
                            }
                            "model_tier" => PyVal::Str(model_tier(&get(0), &mut cache, &menv, &io)),
                            "split_by_tier" => {
                                let (s, f) = split_by_tier(&get(0), &mut cache, &menv, &io)
                                    .map_err(|e| catalog_err_of(&e))?;
                                PyVal::List(vec![PyVal::List(s), PyVal::List(f)])
                            }
                            "pick_model" => {
                                let p = get(1);
                                let pri = if matches!(p, PyVal::None) {
                                    None
                                } else {
                                    Some(&p)
                                };
                                pick_model(&get(0), pri).map_err(|e| catalog_err_of(&e))?
                            }
                            "pick_flagship" => {
                                pick_flagship(&get(0)).map_err(|e| catalog_err_of(&e))?
                            }
                            "py_isdigit" => PyVal::Bool(py_is_digit(&py_str(&get(0)))),
                            "vfs_set" => {
                                let p = py_str(&get(0));
                                let m = num_f64(&get(1)).unwrap_or(0.0);
                                let bytes = py_str(&get(2)).into_bytes();
                                vfs.borrow_mut().insert(p, (m, bytes));
                                PyVal::None
                            }
                            "vfs_del" => {
                                vfs.borrow_mut().remove(&py_str(&get(0)));
                                PyVal::None
                            }
                            "reset_tier_cache" => {
                                cache = new_tier_cache();
                                PyVal::None
                            }
                            "real_load_tiers" => {
                                let (s, f) = load_tiers(&mut cache, &menv, &CatRealIo);
                                PyVal::List(vec![str_list(s), str_list(f)])
                            }
                            "real_tier_cache" => PyVal::Dict(tier_cache_dump(&cache)),
                            "tier_cache" => PyVal::Dict(tier_cache_dump(&cache)),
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
            res.set("tier_cache", PyVal::Dict(tier_cache_dump(&cache)));
            res.set(
                "tier_swallowed",
                PyVal::Num(PyNum::new(cache.swallowed.to_string())),
            );
            out.set(id, PyVal::Dict(res));
        }
    }
    Ok(dump_ascii(&PyVal::Dict(out)))
}
