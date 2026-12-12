//! refresh —— 凭证过期后的**自动续期**（Python `refresh_credentials` 的移植）。
//!
//! ⭐ 为什么必须有：polymas 会话的**服务端过期**比 JWT 的 `exp` 早得多
//! （实测 11:46 还能用、19:23 同一串 cookie 一律 401）⇒ 没有任何「用旧 cookie 重算」的路，
//! **只能让 sidecar 用浏览器重新走 SSO**。不接这段 = 切流后几小时全站 502 且不自愈。
//!
//! ⚠️ 本文件只做**逻辑**：跑命令、验活、落盘全部由调用方注入（同步回调）。
//! 真正的异步子进程（tokio `process`）与「并发只跑一次」的 in-flight 去重随运行时那一刀进来 ——
//! Node 版特意不用 `spawnSync`，否则 300 秒的浏览器换发会把事件循环卡死。

use crate::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads, py_quote, py_str, py_truthy};

use super::config::UpstreamConfig;
use super::consts::{CLOUD_API, ORIGIN, SIDECAR_CONTAINER_CANDIDATES, WANTED_COOKIES};
use super::creds::join_cookie_string;
use super::headers::HeaderList;
use super::http::build_post_request;

/// sidecar 里 cookie jar 的路径（Python 侧写死）
pub const SIDECAR_COOKIE_PATH: &str = "/app/data/cookies.json";
/// 续期脚本在 sidecar 里的路径
pub const SIDECAR_REFRESH_SCRIPT: &str = "/scripts/refresh_polymas_session.py";
/// 换发成功的标志串（sidecar 脚本打印）
pub const REFRESH_OK_MARK: &str = "[refresh] 已写回";

/// 要保留的 cookie 名（**排序**后写进 sidecar 的 python 代码；顺序影响命令字节）
fn wanted_sorted() -> Vec<String> {
    let mut v: Vec<String> = WANTED_COOKIES.iter().map(|s| (*s).to_owned()).collect();
    v.sort();
    v
}

/// sidecar 里那段 python：只挑我们要的 cookie 名，其余原样不动。
fn sidecar_python() -> String {
    let keep: Vec<String> = wanted_sorted().iter().map(|s| py_quote(s)).collect();
    let keep_json = format!("[{}]", keep.join(","));
    format!(
        "import json;d=json.load(open(\"{SIDECAR_COOKIE_PATH}\"));keep={keep_json};print(json.dumps({{c[\"name\"]:c.get(\"value\",\"\") for c in d if c.get(\"name\") in keep}}, ensure_ascii=False))"
    )
}

fn ssh_prefix(ssh: &str) -> Vec<String> {
    vec![
        "ssh".to_owned(),
        "-o".to_owned(),
        "BatchMode=yes".to_owned(),
        "-o".to_owned(),
        "ConnectTimeout=8".to_owned(),
        "-o".to_owned(),
        "StrictHostKeyChecking=no".to_owned(),
        ssh.to_owned(),
    ]
}

/// 读 sidecar cookie jar 的命令（容器名会变 ⇒ 调用方按 `container_candidates` 依次试）
pub fn sidecar_fetch_cmd(ssh: &str, container: &str) -> Vec<String> {
    let mut cmd = ssh_prefix(ssh);
    cmd.push(format!(
        "docker exec {} python3 -c {}",
        container,
        py_quote(&sidecar_python())
    ));
    cmd
}

/// 容器名候选序列（**指定的名先试**，再试其它候选）
pub fn container_candidates(container: &str) -> Vec<String> {
    let mut names = vec![container.to_owned()];
    for c in SIDECAR_CONTAINER_CANDIDATES {
        if *c != container {
            names.push((*c).to_owned());
        }
    }
    names
}

/// 让 sidecar 用浏览器走 SSO 换发（30~60s）的命令
pub fn sidecar_trigger_cmd(ssh: &str, container: &str) -> Vec<String> {
    let inner = format!("cd /app && timeout 200 xvfb-run -a python3 -u {SIDECAR_REFRESH_SCRIPT}");
    let mut cmd = ssh_prefix(ssh);
    cmd.push(format!(
        "docker exec {} sh -c {}",
        container,
        py_quote(&inner)
    ));
    cmd
}

/// 解析 sidecar 输出：`trim` → JSON → dict 且 `ai-poly` 为真才算拿到
pub fn sidecar_output_cookies(stdout: &str) -> Option<PyDict> {
    let txt = crate::protocol::pyjson::py_strip(stdout);
    if txt.is_empty() {
        return None;
    }
    let Ok(PyVal::Dict(d)) = py_loads(txt) else {
        return None;
    };
    if py_truthy(d.get("ai-poly").unwrap_or(&PyVal::None)) {
        Some(d)
    } else {
        None
    }
}

/// 换发是否成功（sidecar 打印标志串）
pub fn trigger_output_ok(stdout: &str) -> bool {
    stdout.contains(REFRESH_OK_MARK)
}

/// Python `credentials_valid` 的**判定部分**：`code` 必须是**数字** 200
/// （⚠️ 字符串 `"200"` 不等于 200）
pub fn credentials_valid_body(body: &[u8]) -> bool {
    let text = super::pytext::py_decode_utf8_replace(body);
    let Ok(PyVal::Dict(d)) = py_loads(&text) else {
        return false;
    };
    match d.get("code") {
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().map(|f| f == 200.0).unwrap_or(false),
        _ => false,
    }
}

/// 验活请求（打最轻的接口）
pub fn credentials_valid_request(cfg: &UpstreamConfig) -> super::http::PostRequest {
    let headers: HeaderList = vec![
        ("Cookie".to_owned(), cfg.cookie.clone()),
        ("Authorization".to_owned(), cfg.token.clone()),
        ("Zhsuid".to_owned(), cfg.zhsuid.clone()),
        (
            "Content-Type".to_owned(),
            "application/json;charset=UTF-8".to_owned(),
        ),
        ("Origin".to_owned(), ORIGIN.to_owned()),
    ];
    build_post_request(
        &format!("{CLOUD_API}/user/user/v2/get-current-user-detail"),
        Some(&PyDict::new()),
        &headers,
        20,
    )
}

fn str_or_empty(d: &PyDict, k: &str) -> String {
    match d.get(k) {
        Some(v) => py_str(v),
        None => String::new(),
    }
}

/// Python `_apply_cookies`：**无条件覆盖** cfg + 原子写落盘（写由调用方注入）。
///
/// ⚠️ 不能复用 `creds::fill_from_mapping`（它只在字段为空时填）。
/// cookie 落盘回调（拿到 路径 + 内容的 JSON 串）
pub type CookieWriter<'a> = &'a mut dyn FnMut(&str, &str);

pub fn apply_cookies(cfg: &mut UpstreamConfig, m: &PyDict, writer: &mut Option<CookieWriter<'_>>) {
    if let Some(w) = writer.as_deref_mut()
        && let Ok(json) = py_dumps(&PyVal::Dict(m.clone()))
    {
        w(&cfg.cookie_file, &json);
    }
    cfg.cookie = join_cookie_string(m);
    cfg.token = str_or_empty(m, "ai-poly");
    let aic = m.get("aic-zhs-u").cloned().unwrap_or(PyVal::None);
    if py_truthy(&aic) {
        cfg.zhsuid = py_str(&aic);
    }
    let cas = m.get("zhs-jt-cas").cloned().unwrap_or(PyVal::None);
    let cas2 = m.get("jt-cas").cloned().unwrap_or(PyVal::None);
    if py_truthy(&cas) || py_truthy(&cas2) {
        cfg.cas_token = if py_truthy(&cas) {
            py_str(&cas)
        } else {
            py_str(&cas2)
        };
    }
    cfg.cred_source = format!("sidecar:{}", cfg.sidecar_ssh);
}

/// 续期流程需要的外部动作（全部注入；异步实现由运行时提供）
pub struct RefreshDeps<'a> {
    /// 读 sidecar cookie jar（Python: fetch_sidecar_cookies）
    pub fetch_sidecar: &'a mut dyn FnMut(&str, &str) -> Option<PyDict>,
    /// 触发浏览器换发（Python: trigger_sidecar_session_refresh）
    pub trigger_refresh: &'a mut dyn FnMut(&str, &str) -> bool,
    /// 验活（Python: credentials_valid，内部打一次上游）
    pub valid: &'a mut dyn FnMut(&UpstreamConfig) -> bool,
    /// 落盘（Python: 原子写 cookie 文件）
    pub write_cookie_file: Option<CookieWriter<'a>>,
}

/// Python `refresh_credentials` 的**决策流程**：
/// ① 先读 sidecar 的 jar（最快）→ 应用 → 验活；
/// ② 不行就**让 sidecar 用浏览器换发**，再读一次、应用、验活。
pub fn refresh_flow(cfg: &mut UpstreamConfig, deps: RefreshDeps<'_>) -> bool {
    let RefreshDeps {
        fetch_sidecar,
        trigger_refresh,
        valid,
        mut write_cookie_file,
    } = deps;

    let has_poly = |m: &PyDict| py_truthy(m.get("ai-poly").unwrap_or(&PyVal::None));

    // ① 先读 sidecar 的 jar（一次 ssh 读文件，最快）
    let m0 = fetch_sidecar(&cfg.sidecar_ssh, &cfg.sidecar_container);
    if let Some(m0) = m0.filter(|m| has_poly(m)) {
        apply_cookies(cfg, &m0, &mut write_cookie_file);
        if valid(cfg) {
            return true;
        }
    }
    // ② 让 sidecar 用浏览器走一遍单点登录（验证码求解在对方容器里做）
    if !trigger_refresh(&cfg.sidecar_ssh, &cfg.sidecar_container) {
        return false;
    }
    let m1 = fetch_sidecar(&cfg.sidecar_ssh, &cfg.sidecar_container);
    let Some(m1) = m1.filter(|m| has_poly(m)) else {
        return false;
    };
    apply_cookies(cfg, &m1, &mut write_cookie_file);
    valid(cfg)
}

/// 供判据用：数值 200 的语义（字符串不算）
pub fn is_numeric_200(v: &PyVal) -> bool {
    matches!(v, PyVal::Num(n) if n.raw.parse::<f64>().map(|f| f == 200.0).unwrap_or(false))
}
