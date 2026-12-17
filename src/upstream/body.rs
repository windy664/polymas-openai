//! body —— chat body 的拼装（Upstream._build_chat_body）。
//!
//! ⚠️ **键序就是字节序**：Python 用 dict 插入序 + `json.dumps(ensure_ascii=False)`，
//! 分隔符是 `", "` / `": "` ⇒ 必须用 `PyDict` + `py_dumps`（不能用 serde）。
//! ⚠️ `now` / `rand` 必须**可注入**：Python 侧是 `int(time.time())` 与 `str(uuid4().int)[:10]`。

use crate::config::Env;
use crate::protocol::pyjson::{PyDict, PyNum, PyVal, py_dumps, py_lower, py_slice, py_strip};

use super::consts::{BIZ_CODE, SYSTEM_PROMPT, SYSTEM_PROMPT_ENV, TASK_PROMPT};

fn num(n: i64) -> PyVal {
    PyVal::Num(PyNum::from_i64(n))
}

/// Python `_system_prompt()`：**每次构造 body 时**读 env（不是 import 期）。
///
/// - 不设/空/persona/default ⇒ `SYSTEM_PROMPT`（现状逐字不变）
/// - `task|task_first|1|on|true|yes` ⇒ `TASK_PROMPT`
/// - `custom:<文本>` ⇒ 文本（空则回落 `SYSTEM_PROMPT`）
/// - 其它任何值 ⇒ `SYSTEM_PROMPT`（写错不会误改行为）
pub fn system_prompt(env: &dyn Env) -> String {
    let mut out = system_prompt_base(env);
    if allow_urls(env) {
        out.push_str(crate::upstream::consts::URL_RULE);
    }
    if relax_scope(env) {
        out.push_str(crate::upstream::consts::SCOPE_RULE);
    }
    out
}

/// 开关解析：空/0/off/false/no ⇒ 关。
pub fn allow_urls(env: &dyn Env) -> bool {
    switch_on(env, crate::upstream::consts::ALLOW_URLS_ENV)
}

/// 同上：`POLYMAS_RELAX_SCOPE`（默认关）。
pub fn relax_scope(env: &dyn Env) -> bool {
    switch_on(env, crate::upstream::consts::RELAX_SCOPE_ENV)
}

fn switch_on(env: &dyn Env, key: &str) -> bool {
    let raw = env.get(key).unwrap_or_default();
    let v = py_lower(py_strip(&raw));
    !matches!(v.as_str(), "" | "0" | "off" | "false" | "no")
}

fn system_prompt_base(env: &dyn Env) -> String {
    let raw = env.get(SYSTEM_PROMPT_ENV).unwrap_or_default();
    let v = py_strip(&raw).to_owned();
    if v.is_empty() {
        return SYSTEM_PROMPT.to_owned();
    }
    let low = py_lower(&v);
    if matches!(
        low.as_str(),
        "task" | "task_first" | "1" | "on" | "true" | "yes"
    ) {
        return TASK_PROMPT.to_owned();
    }
    if low.starts_with("custom:") {
        // ⚠️ Python 切的是**原串** v 的前 7 个字符（不是 low）
        let rest = py_slice(&v, 7, None);
        let rest = py_strip(&rest);
        return if rest.is_empty() {
            SYSTEM_PROMPT.to_owned()
        } else {
            rest.to_owned()
        };
    }
    SYSTEM_PROMPT.to_owned()
}

pub struct ChatBodyInput {
    pub app_code: String,
    pub question: String,
    pub model: String,
    pub user_nid: String,
    /// 上游会话游标（空 = 不带 cleanTime 键）
    pub clean_time: Option<String>,
    /// `int(time.time())`
    pub now: i64,
    /// `str(uuid.uuid4().int)[:10]`
    pub rand: String,
    /// 图片上传换来的 ID（§7.5.1：落 `metadata.metadata.fileIds`；空 = 现状）
    pub file_ids: Vec<String>,
}

pub struct ChatBodyResult {
    pub body: PyDict,
    /// `json.dumps(body, ensure_ascii=False)` 的逐字结果
    pub json: String,
    pub msg_id: String,
}

pub fn build_chat_body(i: &ChatBodyInput, env: &dyn Env) -> ChatBodyResult {
    let now = i.now;
    let rand = i.rand.as_str();
    let msg_id = format!("{rand}-{now}-{}", py_slice(rand, 0, Some(6)));

    // inner = {agentResults, cleanDate, originQuestion, fileIds, sourceQuestion}
    let mut inner = PyDict::new();
    inner.set("agentResults", PyVal::List(Vec::new()));
    inner.set("cleanDate", PyVal::Str(String::new()));
    inner.set("originQuestion", PyVal::Str(i.question.clone()));
    inner.set(
        "fileIds",
        PyVal::List(i.file_ids.iter().map(|x| PyVal::Str(x.clone())).collect()),
    );
    inner.set("sourceQuestion", PyVal::Str(i.question.clone()));

    let mut config_msg = PyDict::new();
    config_msg.set("webRetrieve", num(1));
    config_msg.set("useTools", num(1));
    config_msg.set("model", PyVal::Str(i.model.clone()));
    config_msg.set("bizCode", PyVal::Str(BIZ_CODE.to_owned()));
    config_msg.set("agentInstanceId", PyVal::Str(String::new()));
    config_msg.set("useMcp", num(0));
    config_msg.set("useAgent", num(0));
    config_msg.set("mcpNidList", PyVal::List(Vec::new()));
    // ⭐ cleanTime 只在非空时追加（追加在 configMsg **末尾**）
    if let Some(ct) = &i.clean_time
        && !ct.is_empty()
    {
        config_msg.set("cleanTime", PyVal::Str(ct.clone()));
    }

    let mut metadata = PyDict::new();
    metadata.set("fromUserNid", PyVal::Str(i.app_code.clone()));
    metadata.set("toUserNid", PyVal::Str(i.user_nid.clone()));
    metadata.set("optPlatform", PyVal::Str("Web".to_owned()));
    metadata.set("msgId", PyVal::Str(msg_id.clone()));
    metadata.set(
        "msgKey",
        PyVal::Str(format!("{rand}_{}_{now}", py_slice(rand, 0, Some(8)))),
    );
    metadata.set("msgTime", num(now));
    metadata.set("traceId", PyVal::Str(rand.to_owned()));
    metadata.set("redirectVisual", PyVal::Bool(false));
    metadata.set("scenarioType", PyVal::Str("DAILY_CHAT".to_owned()));
    metadata.set("model", PyVal::Str(i.model.clone()));
    metadata.set("prompt", PyVal::Str(system_prompt(env)));
    metadata.set("webRetrieve", num(1));
    metadata.set("configMsg", PyVal::Dict(config_msg));
    metadata.set("metadata", PyVal::Dict(inner));
    metadata.set("bizCode", PyVal::Str(BIZ_CODE.to_owned()));
    metadata.set("sourceOriginQuestion", PyVal::Str(i.question.clone()));

    let mut body = PyDict::new();
    body.set("appCode", PyVal::Str(i.app_code.clone()));
    body.set("userNid", PyVal::Str(i.user_nid.clone()));
    body.set("question", PyVal::Str(i.question.clone()));
    body.set("metadata", PyVal::Dict(metadata));
    body.set("msgId", PyVal::Str(msg_id.clone()));

    let json = py_dumps(&PyVal::Dict(body.clone())).expect("body 里没有非法数字");
    ChatBodyResult { body, json, msg_id }
}
