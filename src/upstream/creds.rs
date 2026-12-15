//! creds —— 凭证三级来源（env → cookie 文件 → sidecar）+ 纯辅助函数。
//!
//! ⚠️ 全程**零网络**：sidecar 拉取与 schoolId 都做成**注入的回调**
//! （Python 侧 `_fetch_school_id` 会打上游，留给运行时那一刀）。
//! ⚠️ 键序要保（cookie 串按 dict 插入序拼）⇒ 一律走 `PyDict`。

use crate::protocol::pyjson::{
    PyDict, PyVal, py_dumps, py_loads, py_slice, py_str, py_strip, py_truthy,
};

use super::config::UpstreamConfig;
use super::pytext::{py_b64_url_decode, py_decode_utf8_strict, py_unquote};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CredsError {
    /// 载荷不是 dict（Python: AttributeError 向上抛）
    NonDictPayload,
    /// cookie 文件的 name 是 unhashable（Python: TypeError）
    UnhashableName,
    /// 三级来源都拿不到（Python: SystemExit(msg)）
    Missing(String),
}

impl std::fmt::Display for CredsError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NonDictPayload => write!(f, "AttributeError: 非 dict 载荷没有 .get"),
            Self::UnhashableName => write!(f, "TypeError: unhashable type（Python 会抛）"),
            Self::Missing(m) => write!(f, "{m}"),
        }
    }
}

impl std::error::Error for CredsError {}

/// Python `_cookie_value(cookie, name)`：按 `;` 切、strip、前缀命中
pub fn cookie_value(cookie: &str, name: &str) -> String {
    for part in cookie.split(';') {
        let p = py_strip(part);
        if let Some(rest) = p.strip_prefix(&format!("{name}=")) {
            let _ = rest;
            return py_slice(p, (name.chars().count() + 1) as i64, None);
        }
    }
    String::new()
}

/// Python `_jwt_field(token, field)`：不验签，只读 payload 字段。
///
/// ⚠️ `.get` 在 try **内** ⇒ 载荷不是 dict 时返回 `""`（与 `uinfo_field` 不同！）
pub fn jwt_field(token: &str, field: &str) -> String {
    if token.is_empty() || token.matches('.').count() != 2 {
        return String::new();
    }
    let payload = token.split('.').nth(1).unwrap_or("");
    // ⚠️ Python 的 % 对负数返回非负；这里 p 非空时 len%4 恒在 0..4 ⇒ 直接补
    let pad = (4 - payload.chars().count() % 4) % 4;
    let padded = format!("{payload}{}", "=".repeat(pad));
    let Some(bytes) = py_b64_url_decode(&padded) else {
        return String::new();
    };
    let Some(text) = py_decode_utf8_strict(&bytes) else {
        return String::new();
    };
    let Ok(PyVal::Dict(d)) = py_loads(&text) else {
        return String::new();
    };
    match d.get(field) {
        Some(v) if py_truthy(v) => py_str(v),
        _ => String::new(),
    }
}

/// Python `_uinfo_field(uinfo, field)`：AI-POLY-UINFO 是 URL-encoded JSON。
///
/// ⚠️⚠️ Python 的 `.get` 在 try **外** ⇒ 载荷不是 dict 时 AttributeError **向上抛**
/// （整个凭证装载会炸）。这里照搬。
pub fn uinfo_field(uinfo: &str, field: &str) -> Result<String, CredsError> {
    if uinfo.is_empty() {
        return Ok(String::new());
    }
    let decoded = py_unquote(uinfo);
    let Ok(v) = py_loads(&decoded) else {
        return Ok(String::new());
    };
    let PyVal::Dict(d) = v else {
        return Err(CredsError::NonDictPayload);
    };
    Ok(match d.get(field) {
        Some(x) if py_truthy(x) => py_str(x),
        _ => String::new(),
    })
}

/// Python `load_cookie_file(path)` 的**解析部分**（两种格式都吃：`{name: value}` / Playwright 列表）。
///
/// ⚠️ UnicodeDecodeError ⊂ ValueError ⇒ 非法 UTF-8 也是返回空 dict。
pub fn parse_cookie_file(bytes: &[u8]) -> Result<PyDict, CredsError> {
    let mut out = PyDict::new();
    let Some(text) = py_decode_utf8_strict(bytes) else {
        return Ok(out);
    };
    let Ok(raw) = py_loads(&text) else {
        return Ok(out);
    };
    match raw {
        PyVal::Dict(d) => {
            for (k, v) in d.iter() {
                if let PyVal::Str(s) = v {
                    out.set(k.clone(), PyVal::Str(s.clone()));
                }
            }
        }
        PyVal::List(items) => {
            for c in items.iter() {
                let PyVal::Dict(cd) = c else { continue };
                if !cd.has("name") {
                    continue;
                }
                let nv = cd.get("name").cloned().unwrap_or(PyVal::None);
                if matches!(nv, PyVal::List(_) | PyVal::Dict(_)) {
                    return Err(CredsError::UnhashableName);
                }
                let vv = cd
                    .get("value")
                    .cloned()
                    .unwrap_or(PyVal::Str(String::new()));
                out.set(py_str(&nv), vv);
            }
        }
        _ => {}
    }
    Ok(out)
}

/// Python: `"; ".join(f"{k}={v}" for k, v in m.items() if k not in ("AI-POLY-UINFO",))`
pub fn join_cookie_string(m: &PyDict) -> String {
    let mut parts: Vec<String> = Vec::new();
    for (k, v) in m.iter() {
        if k == "AI-POLY-UINFO" {
            continue;
        }
        parts.push(format!("{k}={}", py_str(v)));
    }
    parts.join("; ")
}

fn str_of(m: &PyDict, k: &str) -> String {
    match m.get(k) {
        None | Some(PyVal::None) => String::new(),
        Some(v) => py_str(v),
    }
}

/// Python `Config._fill_from_mapping(m)`（**顺序逐条对齐**，顺序错 cas_token 就取错）。
pub fn fill_from_mapping(
    cfg: &mut UpstreamConfig,
    m: &PyDict,
    mut fetch_school_id: Option<FetchSchoolId<'_>>,
) {
    let m_truthy = py_truthy(&PyVal::Dict(m.clone()));
    if cfg.cookie.is_empty() && m_truthy {
        cfg.cookie = join_cookie_string(m);
    }
    if cfg.token.is_empty() {
        cfg.token = str_of(m, "ai-poly");
    }
    if cfg.user_nid.is_empty() {
        let t = str_of(m, "ai-poly");
        let a = jwt_field(&t, "userNid");
        cfg.user_nid = if a.is_empty() {
            jwt_field(&t, "loginId")
        } else {
            a
        };
    }
    if cfg.zhsuid.is_empty() {
        let uinfo = str_of(m, "AI-POLY-UINFO");
        let a = uinfo_field(&uinfo, "userId").unwrap_or_default();
        cfg.zhsuid = if a.is_empty() {
            str_of(m, "aic-zhs-u")
        } else {
            a
        };
    }
    if cfg.user_nid.is_empty() {
        cfg.user_nid = uinfo_field(&str_of(m, "AI-POLY-UINFO"), "nid").unwrap_or_default();
    }
    if cfg.cas_token.is_empty() {
        let a = str_of(m, "zhs-jt-cas");
        cfg.cas_token = if a.is_empty() { str_of(m, "jt-cas") } else { a };
    }
    // ⚠️ 用的是**当前** cfg.cookie（可能刚从 m 重建）
    if cfg.cas_token.is_empty() && !cfg.cookie.is_empty() {
        let a = cookie_value(&cfg.cookie, "zhs-jt-cas");
        cfg.cas_token = if a.is_empty() {
            cookie_value(&cfg.cookie, "jt-cas")
        } else {
            a
        };
    }
    if cfg.school_id.is_empty()
        && let Some(f) = fetch_school_id.as_mut()
    {
        cfg.school_id = f();
    }
}

/// Python `load_credentials` 的失败文案（逐字，含插值）
pub fn credentials_error_message(cfg: &UpstreamConfig) -> String {
    format!(
        "拿不到 polymas 凭证。三条路任选其一：\n  1) 设环境变量 POLYMAS_COOKIE / POLYMAS_TOKEN / POLYMAS_ZHSUID\n  2) 把 cookie 放到 {}\n  3) 让上游平台 sidecar 在跑（{}:{}）\n     —— 它每天自动登录上游平台，cookie 一直新鲜",
        cfg.cookie_file, cfg.sidecar_ssh, cfg.sidecar_container
    )
}

/// cookie 文件读取（io 收在这一层；判定逻辑在 `parse_cookie_file`）
pub fn load_cookie_file(path: &str) -> Result<PyDict, CredsError> {
    match std::fs::read(path) {
        Ok(bytes) => parse_cookie_file(&bytes),
        Err(_) => Ok(PyDict::new()),
    }
}

/// sidecar 落盘（Python: makedirs + json.dump + chmod 0600）；失败静默（Python: except OSError: pass）
pub fn write_cookie_file(path: &str, m: &PyDict) {
    let Ok(json) = py_dumps(&PyVal::Dict(m.clone())) else {
        return;
    };
    if let Some(dir) = std::path::Path::new(path).parent()
        && std::fs::create_dir_all(dir).is_err()
    {
        return;
    }
    if std::fs::write(path, json.as_bytes()).is_err() {
        return;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt as _;
        let _ = std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600));
    }
}

/// sidecar 拉取回调（Python `fetch_sidecar_cookies`，**会 ssh**）
pub type FetchSidecar<'a> = &'a mut dyn FnMut(&str, &str) -> Option<PyDict>;
/// cookie 落盘回调
pub type WriteCookieFile<'a> = &'a mut dyn FnMut(&str, &PyDict);
/// schoolId 拉取回调（Python 会打上游）
pub type FetchSchoolId<'a> = &'a mut dyn FnMut() -> String;

#[derive(Default)]
pub struct LoadOptions<'a> {
    pub fetch_sidecar: Option<FetchSidecar<'a>>,
    pub write_cookie_file: Option<WriteCookieFile<'a>>,
    pub fetch_school_id: Option<FetchSchoolId<'a>>,
}

/// Python `Config.load_credentials()`：**env → cookie 文件 → sidecar** 三级，
/// 只有前一级拿不到 `ai-poly` 才落下一级。
pub fn load_credentials(
    cfg: &mut UpstreamConfig,
    opts: LoadOptions<'_>,
) -> Result<(String, String), CredsError> {
    let LoadOptions {
        fetch_sidecar,
        write_cookie_file: mut write_cb,
        fetch_school_id,
    } = opts;

    // ① env：只要 cookie **和** token 都有就算（**不要求 zhsuid**）
    if !cfg.cookie.is_empty() && !cfg.token.is_empty() {
        cfg.cred_source = "env".to_owned();
        fill_from_mapping(cfg, &PyDict::new(), fetch_school_id);
        return Ok(("环境变量".to_owned(), cfg.cred_source.clone()));
    }

    // ② 本地 cookie 文件
    let m1 = load_cookie_file(&cfg.cookie_file)?;
    if py_truthy(m1.get("ai-poly").unwrap_or(&PyVal::None)) {
        fill_from_mapping(cfg, &m1, fetch_school_id);
        cfg.cred_source = format!("file:{}", cfg.cookie_file);
        return Ok((
            format!("cookie 文件 {}", cfg.cookie_file),
            cfg.cred_source.clone(),
        ));
    }

    // ③ sidecar（顺带把 cookie 落盘）
    let m2 = match fetch_sidecar {
        Some(f) => f(&cfg.sidecar_ssh, &cfg.sidecar_container),
        None => None,
    };
    if let Some(m2) = m2
        && py_truthy(m2.get("ai-poly").unwrap_or(&PyVal::None))
    {
        if let Some(w) = write_cb.as_mut() {
            w(&cfg.cookie_file, &m2);
        }
        fill_from_mapping(cfg, &m2, fetch_school_id);
        cfg.cred_source = format!("sidecar:{}", cfg.sidecar_ssh);
        return Ok((
            format!(
                "sidecar {}（已缓存到 {}）",
                cfg.sidecar_ssh, cfg.cookie_file
            ),
            cfg.cred_source.clone(),
        ));
    }

    Err(CredsError::Missing(credentials_error_message(cfg)))
}
