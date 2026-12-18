//! parse/batch/env-facts 对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

/// `--batch`：`{allowed, items:[{id,file}], files:{file:text}}` ⇒ `{id: runOne}`。
pub fn batch(index_json: &str, files: &BTreeMap<String, String>) -> Result<String, CliError> {
    let parsed = py_loads(index_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(idx) = parsed else {
        return Err(CliError::Build("index 不是 dict".to_owned()));
    };
    let allowed: Vec<String> = match idx.get("allowed") {
        Some(PyVal::List(l)) => l.iter().map(py_str).collect(),
        _ => Vec::new(),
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
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错，不静默跳过
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            out.set(id, PyVal::Dict(run_one(&read_text(text), &allowed)));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

/// `--parse`：单条、默认工具白名单。
pub fn parse_file(text: &str) -> String {
    let allowed: Vec<String> = CLI_DEFAULT_ALLOWED
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    py_dumps(&PyVal::Dict(run_one(&read_text(text), &allowed))).unwrap_or_default()
}

/// `--env-facts`：`{cases:[{id,facts,extra}]}` ⇒ `{id:{text}}`。
pub fn env_facts(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let facts: Vec<(String, String)> = match d.get("facts") {
                Some(PyVal::Dict(f)) => py_dict_to_str_map(f).into_iter().collect(),
                _ => Vec::new(),
            };
            let extra = match d.get("extra") {
                Some(PyVal::Str(s)) => s.clone(),
                _ => String::new(),
            };
            let mut rec = PyDict::new();
            rec.set("text", PyVal::Str(format_env_facts(&facts, &extra)));
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

/// `--upstream-batch`：`{items:[{id,file}], files}` + env 参数 ⇒ `{id: requestShape}`。
#[allow(clippy::too_many_arguments)]
pub fn upstream_batch(
    env: &dyn Env,
    index_json: &str,
    files: &BTreeMap<String, String>,
    app_code: &str,
    model: &str,
    clean_time: &str,
    now: i64,
    rand_full: &str,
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
                // TS 是 readText(join(base, file)) ⇒ 缺文件会抛；这里同样报错，不静默跳过
                return Err(CliError::Io(format!("缺少文件 {file}")));
            };
            let parsed_rec =
                py_loads(&read_text(text)).map_err(|e| CliError::Build(format!("{e:?}")))?;
            let PyVal::Dict(rec) = parsed_rec else {
                return Err(CliError::Build("语料不是 dict".to_owned()));
            };
            let question = match rec.get("want") {
                Some(PyVal::Str(s)) => s.clone(),
                Some(v) => py_str(v),
                None => String::new(),
            };
            let shape = request_shape(
                env, app_code, &question, model, clean_time, now, rand_full, None, CHAT_PATH,
            )?;
            out.set(id, PyVal::Dict(shape));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}
