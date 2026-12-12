//! UpstreamConfig —— 把 `config` 表里的取值装成一个结构体（请求期只读）。
//!
//! ⚠️ 两条纪律（抄自 TS）：
//! 1. **缺省值逐个对齐**：Python `os.environ.get(K, D)` ⇒ 设成空串就是空串，不是缺省；
//! 2. `timeout` 是 **socket 读超时**（两次读之间的间隔），不是总时长。

use crate::config::{ConfigError, Env, cookie_file, int_strict, text};
use crate::protocol::pyjson::py_strip;

use super::consts::default_cookie_file;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UpstreamConfig {
    pub cookie_file: String,
    pub sidecar_ssh: String,
    pub sidecar_container: String,
    pub cookie: String,
    pub token: String,
    pub zhsuid: String,
    pub cas_token: String,
    pub addr: String,
    pub model_name: String,
    pub api_key: Option<String>,
    pub timeout: i64,
    pub timeout_long: i64,
    pub timeout_long_chars: i64,
    pub kg_timeout: i64,
    pub user_nid: String,
    pub trace_dir: String,
    pub school_id: String,
    /// 凭证来源（当前只有 `"env"`；sidecar 那条路进来时会是别的值）
    pub cred_source: String,
}

impl UpstreamConfig {
    /// Python `Config.__init__`（求值顺序一致 ⇒ 多个非法值时抛的是同一个）。
    pub fn from_env(env: &dyn Env) -> Result<Self, ConfigError> {
        Ok(Self {
            cookie_file: cookie_file(env),
            sidecar_ssh: text(env, "POLYMAS_SIDECAR_SSH"),
            sidecar_container: text(env, "POLYMAS_SIDECAR_CONTAINER"),
            cookie: py_strip(&text(env, "POLYMAS_COOKIE")).to_owned(),
            token: py_strip(&text(env, "POLYMAS_TOKEN")).to_owned(),
            zhsuid: py_strip(&text(env, "POLYMAS_ZHSUID")).to_owned(),
            cas_token: py_strip(&text(env, "POLYMAS_CAS_TOKEN")).to_owned(),
            addr: text(env, "POLYMAS_ADDR"),
            model_name: text(env, "POLYMAS_MODEL"),
            api_key: {
                let v = py_strip(&text(env, "POLYMAS_API_KEY")).to_owned();
                if v.is_empty() { None } else { Some(v) }
            },
            timeout: int_strict(env, "POLYMAS_TIMEOUT")?,
            timeout_long: int_strict(env, "POLYMAS_TIMEOUT_LONG")?,
            timeout_long_chars: int_strict(env, "POLYMAS_TIMEOUT_LONG_CHARS")?,
            kg_timeout: int_strict(env, "POLYMAS_KG_TIMEOUT")?,
            user_nid: py_strip(&text(env, "POLYMAS_USER_NID")).to_owned(),
            trace_dir: py_strip(&text(env, "POLYMAS_TRACE_DIR")).to_owned(),
            school_id: py_strip(&text(env, "POLYMAS_SCHOOL_ID")).to_owned(),
            cred_source: "env".to_owned(),
        })
    }

    /// Python `Config.timeout_for(prompt_chars)`；⚠️ 边界是 **>=**（60000 字整就走长档）。
    pub fn timeout_for(&self, prompt_chars: Option<i64>) -> i64 {
        if prompt_chars.unwrap_or(0) >= self.timeout_long_chars {
            self.timeout_long
        } else {
            self.timeout
        }
    }
}

impl Default for UpstreamConfig {
    fn default() -> Self {
        Self {
            cookie_file: default_cookie_file(""),
            sidecar_ssh: crate::config::DEFAULT_SIDECAR_SSH.to_owned(),
            sidecar_container: crate::config::DEFAULT_SIDECAR_CONTAINER.to_owned(),
            cookie: String::new(),
            token: String::new(),
            zhsuid: String::new(),
            cas_token: String::new(),
            addr: "127.0.0.1:8080".to_owned(),
            model_name: "polymas".to_owned(),
            api_key: None,
            timeout: 120,
            timeout_long: 600,
            timeout_long_chars: 60000,
            kg_timeout: 600,
            user_nid: String::new(),
            trace_dir: String::new(),
            school_id: String::new(),
            cred_source: "env".to_owned(),
        }
    }
}
