//! Python `_shape()` / `summarize_body()`（`polymas_log.py` 第 196~280 行）。
//!
//! ⭐⭐ 这是**零正文**的隐私摘要 ⇒ 判据必须断言「摘要里不出现任何消息正文」。
//! ⚠️ 输出的**键集与顺序**必须与 Python 逐字一致（机读契约）。

use crate::log::format::py_type_name;
use crate::log::paths::{Env, READ_KEYS, content_enabled};
use crate::protocol::pyjson::{
    PyDict, PyVal, py_dumps, py_len, py_slice, py_sorted, py_strip, py_truthy,
};
use crate::protocol::pystr::py_str;

fn py_or<'a>(v: &'a PyVal, dflt: &'a PyVal) -> &'a PyVal {
    if py_truthy(v) { v } else { dflt }
}

fn get<'a>(d: &'a PyDict, k: &str) -> &'a PyVal {
    static NONE: PyVal = PyVal::None;
    d.get(k).unwrap_or(&NONE)
}

/// Python `_shape(content)`
pub fn shape(content: &PyVal) -> String {
    match content {
        PyVal::Str(_) => "str".to_owned(),
        PyVal::List(items) => {
            let mut types: Vec<String> = Vec::new();
            for it in items {
                // ⚠️ 非 dict 元素直接跳过（Python: if not isinstance(it, dict): continue）
                if let PyVal::Dict(d) = it {
                    types.push(py_str(py_or(
                        get(d, "type"),
                        &PyVal::Str("text".to_owned()),
                    )));
                }
            }
            format!("list[{}]", types.join(","))
        }
        PyVal::None => "none".to_owned(),
        other => py_type_name(other).to_owned(),
    }
}

/// Python `summarize_body(body)`
pub fn summarize_body(body: &PyVal, env: &Env) -> PyDict {
    let empty = PyVal::List(Vec::new());
    let b = match body {
        PyVal::Dict(d) => d,
        _ => {
            static EMPTY_DICT: std::sync::OnceLock<PyDict> = std::sync::OnceLock::new();
            EMPTY_DICT.get_or_init(PyDict::new)
        }
    };

    let raw_msgs = py_or(get(b, "messages"), &empty);
    let msgs: Vec<&PyDict> = match raw_msgs {
        PyVal::List(items) => items
            .iter()
            .filter_map(|m| match m {
                PyVal::Dict(d) => Some(d),
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };

    let mut roles: Vec<String> = Vec::new();
    let mut shapes: Vec<String> = Vec::new();
    let mut chars: PyDict = PyDict::new();
    let mut tool_calls_in: u64 = 0;
    for m in &msgs {
        let role = py_str(py_or(get(m, "role"), &PyVal::Str("?".to_owned())));
        roles.push(role.clone());
        let c = get(m, "content");
        shapes.push(shape(c));
        let n: u64 = match c {
            PyVal::Str(s) => py_len(s) as u64, // ⚠️ 码点数
            other if py_truthy(other) => {
                py_dumps(other).map(|s| py_len(&s) as u64).unwrap_or(0) // ⚠️ dumps 后的码点长度
            }
            _ => 0,
        };
        let prev = chars
            .get(&role)
            .and_then(|v| v.as_num())
            .and_then(|n| n.raw.parse::<u64>().ok())
            .unwrap_or(0);
        chars.set(
            role,
            PyVal::Num(crate::protocol::pyjson::PyNum::from_i64((prev + n) as i64)),
        );
        if let PyVal::List(tc) = get(m, "tool_calls") {
            tool_calls_in += tc.len() as u64;
        }
    }

    let raw_tools = py_or(get(b, "tools"), &empty);
    let tools: Vec<&PyDict> = match raw_tools {
        PyVal::List(items) => items
            .iter()
            .filter_map(|t| match t {
                PyVal::Dict(d) => Some(d),
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };
    let mut names: Vec<PyVal> = Vec::new();
    for t in &tools {
        let fv = get(t, "function");
        let f = match fv {
            PyVal::Dict(d) => d,
            _ => {
                static EMPTY_DICT: std::sync::OnceLock<PyDict> = std::sync::OnceLock::new();
                EMPTY_DICT.get_or_init(PyDict::new)
            }
        };
        names.push(PyVal::Str(py_str(py_or(
            py_or(get(f, "name"), get(t, "name")),
            &PyVal::Str("?".to_owned()),
        ))));
    }

    let top: Vec<String> = py_sorted(&b.keys().map(|k| k.as_str()).collect::<Vec<_>>());
    let ignored: Vec<PyVal> = top
        .iter()
        .filter(|k| !READ_KEYS.contains(&k.as_str()))
        .map(|k| PyVal::Str(k.clone()))
        .collect();

    let tools_val = PyVal::List(tools.iter().map(|d| PyVal::Dict((*d).clone())).collect());

    let mut out = PyDict::new();
    out.set(
        "body_bytes",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(
            py_dumps(&PyVal::Dict(b.clone()))
                .map(|s| s.len() as i64)
                .unwrap_or(0),
        )),
    );
    out.set(
        "top_keys",
        PyVal::List(top.iter().map(|k| PyVal::Str(k.clone())).collect()),
    );
    out.set("ignored_keys", PyVal::List(ignored));
    out.set(
        "model",
        PyVal::Str(py_str(py_or(get(b, "model"), &PyVal::Str(String::new())))),
    );
    out.set(
        "max_completion_tokens",
        get(b, "max_completion_tokens").clone(),
    );
    out.set("max_tokens", get(b, "max_tokens").clone());
    out.set("stream", PyVal::Bool(py_truthy(get(b, "stream"))));
    out.set("agent", PyVal::Bool(!tools.is_empty()));
    out.set(
        "tools_count",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(tools.len() as i64)),
    );
    out.set("tools_names", PyVal::List(names));
    out.set(
        "tools_bytes",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(
            py_dumps(&tools_val).map(|s| s.len() as i64).unwrap_or(0),
        )),
    );
    out.set(
        "msgs_count",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(msgs.len() as i64)),
    );
    out.set(
        "roles",
        PyVal::List(roles.iter().map(|r| PyVal::Str(r.clone())).collect()),
    );
    out.set(
        "content_shapes",
        PyVal::List(shapes.iter().map(|s| PyVal::Str(s.clone())).collect()),
    );
    out.set("chars_by_role", PyVal::Dict(chars));
    out.set(
        "tool_calls_in",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(
            tool_calls_in as i64,
        )),
    );
    out.set(
        "tool_msgs",
        PyVal::Num(crate::protocol::pyjson::PyNum::from_i64(
            roles
                .iter()
                .filter(|r| *r == "tool" || *r == "function")
                .count() as i64,
        )),
    );

    if content_enabled(env) {
        for m in &msgs {
            // ⚠️ 这里没有 or "?" ⇒ role 为 None 时是 "None"
            let role = py_str(get(m, "role"));
            if ["system", "developer", "user"].contains(&role.as_str()) {
                let c = get(m, "content");
                if let PyVal::Str(s) = c {
                    let stripped = py_strip(s);
                    if !stripped.is_empty() {
                        out.set("preview", PyVal::Str(py_slice(stripped, 0, Some(200))));
                        break;
                    }
                }
            }
        }
    }
    out
}
