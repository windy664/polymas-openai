//! 日志层的开关与路径（Python `polymas_log.py` 第 28~49、176~193 行）。
//!
//! ⚠️ 全部**读时求值**（Python 每次调用都读 `os.environ`）⇒ 这里把 env 做成参数。

use crate::protocol::pyjson::py_strip;

pub const PATH_ENV: &str = "POLYMAS_LOG_FILE";
pub const CONTENT_ENV: &str = "POLYMAS_LOG_CONTENT";
pub const IN_PATH_ENV: &str = "POLYMAS_REQLOG_FILE";
pub const FULL_ENV: &str = "POLYMAS_REQLOG_FULL";
/// 单文件上限 + 保留份数
pub const MAX_BYTES: u64 = 8 * 1024 * 1024;
pub const KEEP: u32 = 3;
/// 网关**只读**的顶层字段 ⇒ 其余都是「客户端发了但网关没用」
pub const READ_KEYS: [&str; 4] = ["model", "messages", "tools", "stream"];

const DEFAULT_LOG: &str = "~/.local/share/polymas-openai/requests.jsonl";
const DEFAULT_IN: &str = "~/.local/share/polymas-openai/requests_in.jsonl";

/// 环境变量集合（缺键 = 未设置）
pub type Env = std::collections::HashMap<String, String>;

/// 进程环境（生产用）
pub fn env_from_process() -> Env {
    std::env::vars().collect()
}

/// Python `os.path.expanduser("~/x")`。
///
/// ⚠️ HOME / USERPROFILE 都没设时**原样返回**（与 TS 版一致）。
pub fn expanduser(p: &str, env: &Env) -> String {
    if !p.starts_with('~') {
        return p.to_owned();
    }
    match crate::sys::home_dir_from(&|k| env.get(k).cloned()) {
        Some(home) => format!("{home}{}", &p[1..]),
        None => p.to_owned(),
    }
}

fn env_or(env: &Env, name: &str) -> String {
    py_strip(env.get(name).map(String::as_str).unwrap_or("")).to_owned()
}

fn is_off(e: &str) -> bool {
    e == "off" || e == "none" || e == "-"
}

/// Python `default_path()`
pub fn default_path(env: &Env) -> String {
    let e = env_or(env, PATH_ENV);
    if is_off(&e) {
        return String::new();
    }
    if !e.is_empty() {
        return e;
    }
    expanduser(DEFAULT_LOG, env)
}

/// Python `content_enabled()`
pub fn content_enabled(env: &Env) -> bool {
    let e = env_or(env, CONTENT_ENV);
    !(e.is_empty() || e == "0")
}

/// Python `incoming_path()`
pub fn incoming_path(env: &Env) -> String {
    let e = env_or(env, IN_PATH_ENV);
    if is_off(&e) {
        return String::new();
    }
    if !e.is_empty() {
        return e;
    }
    expanduser(DEFAULT_IN, env)
}

/// Python `full_enabled()`
pub fn full_enabled(env: &Env) -> bool {
    let e = env_or(env, FULL_ENV);
    !(e.is_empty() || e == "0")
}
