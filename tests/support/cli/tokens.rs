//! token 口径对拍（`cli` 拆分自 cli.rs，2026-12-18）。

use super::*;

fn opt_str(v: Option<&PyVal>) -> Option<String> {
    match v {
        Some(PyVal::Str(s)) => Some(s.clone()),
        _ => None,
    }
}

/// `--tokens-cases`：`{cases:[{id,kind,...}]}` ⇒ `{id:{value|dumped|error}}`。
pub fn tokens_cases(cases_json: &str) -> Result<String, CliError> {
    let parsed = py_loads(cases_json).map_err(|e| CliError::Build(format!("{e:?}")))?;
    let PyVal::Dict(root) = parsed else {
        return Err(CliError::Build("cases 不是 dict".to_owned()));
    };
    let mut out = PyDict::new();
    if let Some(PyVal::List(cases)) = root.get("cases") {
        for c in cases {
            let PyVal::Dict(d) = c else { continue };
            let id = py_str(d.get("id").unwrap_or(&PyVal::None));
            let kind = opt_str(d.get("kind")).unwrap_or_default();
            let mut rec = PyDict::new();
            match kind.as_str() {
                "estimate" => {
                    let t = opt_str(d.get("text"));
                    rec.set(
                        "value",
                        PyVal::Num(PyNum::new(estimate_tokens(t.as_deref()).to_string())),
                    );
                }
                "estimate_of" => {
                    let parts: Vec<Option<String>> = match d.get("parts") {
                        Some(PyVal::List(l)) => l.iter().map(|v| opt_str(Some(v))).collect(),
                        _ => Vec::new(),
                    };
                    let refs: Vec<Option<&str>> = parts.iter().map(|p| p.as_deref()).collect();
                    rec.set(
                        "value",
                        PyVal::Num(PyNum::new(estimate_tokens_of(&refs).to_string())),
                    );
                }
                "usage_for" => {
                    let p = opt_str(d.get("prompt"));
                    let comp = opt_str(d.get("completion"));
                    let dumped = py_dumps(&PyVal::Dict(usage_for(p.as_deref(), comp.as_deref())))
                        .map_err(|e| CliError::Build(format!("{e:?}")))?;
                    rec.set("dumped", PyVal::Str(dumped));
                }
                _ => {
                    rec.set("error", PyVal::Str(format!("Error: 未知用例 kind: {kind}")));
                }
            }
            out.set(id, PyVal::Dict(rec));
        }
    }
    Ok(py_dumps(&PyVal::Dict(out)).unwrap_or_default())
}

// ── 子命令驱动（纯函数：输入 JSON 文本 → stdout 文本）──────────────────
