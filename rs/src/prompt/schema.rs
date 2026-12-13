//! schema —— 工具 schema 压缩（TS `src/prompt/schema.ts`，174 行）。
//!
//! ⚠️ 语义坑（与 TS 文件头一致）：
//! ① JSON 键序必须保住（Python dict 插入序）⇒ 一切输入走 `py_loads` 的 [`PyDict`]；
//! ② `len()` / 切片数码点（enum 取值、参数截断）；
//! ③ dict 覆盖已有键时**位置不变**（[`PyDict`] 用 IndexMap）；
//! ④ `json.dumps(separators=(",", ":"))` 与默认分隔符不同 ⇒ 用 `py_dumps_compact`；
//! ⑤ `str(v)` 对非字符串取值（数字/列表/字典）按 Python repr（[`py_str`]）。

use crate::prompt::switches::{MAX_ENUM_VALUE_CHARS, MAX_ENUM_VALUES};
use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_dumps_compact, py_truthy};
use crate::protocol::pystr::{py_len, py_rstrip, py_slice, py_split_ws, py_str};

/// `_tool_fn`：容忍 OpenAI 形状与扁平形状。
pub fn tool_fn(t: &PyVal) -> PyDict {
    let PyVal::Dict(d) = t else {
        return PyDict::new();
    };
    match d.get("function") {
        Some(PyVal::Dict(f)) => f.clone(),
        _ => d.clone(),
    }
}

/// `declared_tool_names`：客户端声明过的工具名（白名单）。
pub fn declared_tool_names(tools: &PyVal) -> Vec<String> {
    let mut out = Vec::new();
    let PyVal::List(items) = tools else {
        return out;
    };
    for t in items.iter().take(64) {
        let f = tool_fn(t);
        if let Some(PyVal::Str(n)) = f.get("name")
            && !n.is_empty()
            && !out.iter().any(|x| x == n)
        {
            out.push(n.clone());
        }
    }
    out
}

const ENUM_UNSAFE: [char; 9] = ['|', '<', '>', ',', '"', '\'', '\n', '\r', '\t'];

/// `_enum_suffix` ⇒ `<a|b|c>`（脏值回退成空串：宁可少给，不给会被误抄的错取值）。
pub fn enum_suffix(prop: &PyVal) -> String {
    let PyVal::Dict(d) = prop else {
        return String::new();
    };
    let Some(PyVal::List(vals)) = d.get("enum") else {
        return String::new();
    };
    if vals.is_empty() {
        return String::new();
    }
    let mut out: Vec<String> = Vec::new();
    for v in vals {
        let s = match v {
            PyVal::Bool(true) => "true".to_owned(),
            PyVal::Bool(false) => "false".to_owned(),
            PyVal::None => "null".to_owned(),
            other => py_str(other),
        };
        if s.is_empty() || py_len(&s) > MAX_ENUM_VALUE_CHARS {
            return String::new();
        }
        if s.chars().any(|c| ENUM_UNSAFE.contains(&c)) {
            return String::new();
        }
        out.push(s);
    }
    let extra = out.len() as i64 - MAX_ENUM_VALUES as i64;
    if extra > 0 {
        out.truncate(MAX_ENUM_VALUES);
        out.push(format!("…+{extra}"));
    }
    format!("<{}>", out.join("|"))
}

/// `_prop_type`：类型名 + enum 合法取值。
pub fn prop_type(prop: &PyVal) -> String {
    let PyVal::Dict(d) = prop else {
        return "any".to_owned();
    };
    let es = enum_suffix(prop);
    if let Some(PyVal::Str(t)) = d.get("type")
        && !t.is_empty()
    {
        if t == "array" {
            let it = match d.get("items") {
                Some(items @ PyVal::Dict(_)) => prop_type(items),
                _ => String::new(),
            };
            let base = if !it.is_empty() && it != "any" {
                format!("array<{it}>")
            } else {
                "array".to_owned()
            };
            return format!("{base}{es}");
        }
        return format!("{t}{es}");
    }
    if d.has("enum") {
        return format!("enum{es}");
    }
    if d.has("properties") {
        return "object".to_owned();
    }
    if d.has("items") {
        return "array".to_owned();
    }
    "any".to_owned()
}

/// `_param_desc`：必填参数的语义摘要（≤ `limit` 字）。
pub fn param_desc(v: &PyVal, limit: usize) -> String {
    let PyVal::Dict(d) = v else {
        return String::new();
    };
    let Some(PyVal::Str(desc)) = d.get("description") else {
        return String::new();
    };
    let s = py_split_ws(desc).join(" ");
    if s.is_empty() {
        return String::new();
    }
    if py_len(&s) > limit {
        return format!("{}…", py_rstrip(&py_slice(&s, 0, Some(limit as i64))));
    }
    s
}

/// `_prop_type_deep`：带子字段名 + 必填的类型（治「嵌套结构被压成 array<object>」）。
pub fn prop_type_deep(v: &PyVal, depth: usize) -> String {
    let PyVal::Dict(d) = v else {
        return "object".to_owned();
    };
    let is_array = matches!(d.get("type"), Some(PyVal::Str(t)) if t == "array");
    if is_array {
        if let Some(PyVal::Dict(item_d)) = d.get("items")
            && let Some(PyVal::Dict(sub)) = item_d.get("properties")
            && !sub.is_empty()
            && depth < 2
        {
            let parts: Vec<String> = sub
                .iter()
                .map(|(k, val)| format!("{k}:{}", prop_type_deep(val, depth + 1)))
                .collect();
            let mut inner = parts.join(",");
            // ⚠️ 必填列表在**元素对象**的 schema 上（= items），不在数组 schema 自己身上
            if let Some(PyVal::List(req)) = item_d.get("required") {
                let names: Vec<String> = req
                    .iter()
                    .filter_map(|r| match r {
                        PyVal::Str(s) => Some(s.clone()),
                        _ => None,
                    })
                    .collect();
                if !names.is_empty() {
                    inner.push('|');
                    inner.push_str(&names.join(","));
                }
            }
            return format!("array<{{{inner}}}>");
        }
        return prop_type(v);
    }
    prop_type(v)
}

/// `json.dumps(v, ensure_ascii=False, separators=(",", ":"))` 的薄封装。
fn py_dumps_compact_str(v: &PyVal) -> String {
    py_dumps_compact(v).unwrap_or_default()
}

/// `compact_params`：把 JSON Schema 压成一行摘要。
pub fn compact_params(params: &PyVal, with_semantics: bool) -> String {
    let PyVal::Dict(p) = params else {
        return String::new();
    };
    let Some(PyVal::Dict(props)) = p.get("properties") else {
        return String::new();
    };
    if props.is_empty() {
        return String::new();
    }
    let mut items = PyDict::new();
    for (k, val) in props.iter() {
        items.set(k.clone(), PyVal::Str(prop_type_deep(val, 0)));
    }
    if items.is_empty() {
        return String::new();
    }
    let req_s: Vec<String> = match p.get("required") {
        Some(PyVal::List(req)) => req
            .iter()
            .filter_map(|r| match r {
                PyVal::Str(s) if items.has(s) => Some(s.clone()),
                _ => None,
            })
            .collect(),
        _ => Vec::new(),
    };
    let mut out = PyDict::new();
    for (k, val) in items.iter() {
        out.set(k.clone(), val.clone());
    }
    // ⭐⭐ 必填参数补语义锚点（只在压缩路径补）
    if with_semantics {
        for r in &req_s {
            let d = param_desc(props.get(r).unwrap_or(&PyVal::None), 40);
            if !d.is_empty() {
                let base = match items.get(r) {
                    Some(PyVal::Str(s)) => s.clone(),
                    _ => String::new(),
                };
                out.set(r.clone(), PyVal::Str(format!("{base} | {d}")));
            }
        }
    }
    if !req_s.is_empty() {
        // ⚠️ 保留字撞名：万一真有个参数就叫 `required` ⇒ 改挂 `*required`
        let rk = if items.has("required") {
            "*required"
        } else {
            "required"
        };
        out.set(rk, PyVal::List(req_s.into_iter().map(PyVal::Str).collect()));
    }
    py_dumps_compact_str(&PyVal::Dict(out))
}

/// `tool_instructions` 里「没有 schema 形状可用」时的兜底：`json.dumps(params)` 或 `""`。
pub fn dump_params_fallback(params: &PyVal) -> String {
    if !py_truthy(params) {
        return String::new();
    }
    py_dumps(params).unwrap_or_default()
}
