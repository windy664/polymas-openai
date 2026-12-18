//! chat —— POST /v1/chat/completions 的**共用前置段** + **非流式**正文
//! （TS `src/server/chat.ts`，673 行）。
//!
//! ⚠️ 逐字照搬 Python do_POST 的前置段与非流式分支（含**每一个**日志字段与早退形状）。
//! ⚠️ 流式分支在 `server/stream.rs`（尚未搬），它复用 [`prepare_chat`]。
//!
//! ⭐ 四个必须记住的语义：
//! ① `body` 必须是 **PyDict**（pyLoads 解出来的）
//! ② 非 dict 消息的 `roleOf` 必须抛（否则「messages 里有非 dict」会静默走通）
//! ③ `msg.get("tool_calls")` 是**真值**判定（空数组不追加 dump）
//! ④ 失败分支里 Python 读了**两次**时钟（record 一次、ms 一次）

use std::cell::RefCell;

use crate::config::Env;
use crate::gateway::upstreamclient::UpstreamError;
use crate::openai::pydump::encode_utf8_strict;
use crate::openai::tokens::{estimate_tokens, usage_for};
use crate::prompt::build::{AgentBuildOpts, build_agent_question, build_plain_question};
use crate::prompt::family::{ProtoFamily, family_of};
use crate::prompt::history::{pick_quest, text_of};
use crate::prompt::oldproto::strip_old_protocol_messages;
use crate::prompt::retry::{max_retries_for, retry_allowed, retry_ok_for, retry_trigger_of};
use crate::prompt::schema::declared_tool_names;
use crate::prompt::switches::{
    Arm, broken_retry_arm, kimi_native_history_arm, proto_repair_arm, retry_max_first_ms,
};
use crate::protocol::index::{JsonDiag, parse_agent_reply_safe, strip_provider_decoration};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_len, py_lstrip, py_rstrip, py_slice, py_sorted, py_str,
    py_strip, py_truthy,
};
use crate::protocol::tags::{ToolSpecs, tool_specs};
use crate::reasoning::gate::{sanitize_reasoning, tool_calls_of};
use crate::server::ChatGateway;
use crate::server::handler::{
    HandlerGateway, Response, agent_lane_mode as _agent_lane_mode, clean_time_mode, env_int,
    json_response, stream_empty_guard_on,
};
use crate::server::idle::{
    IdleDecision, IdleStore, decide_idle_reset, idle_reset_minutes_of, session_key_of,
};

pub const DEFAULT_MODEL: &str = "deepseek-v4.1-flash";
pub const COMPACT_MARK: &str =
    "Update the existing checkpoint in the conversation above into one consolidated summary";
pub const NO_USER_TEXT: &str = "(无 user 文本)";

// ── deps ────────────────────────────────────────────────────────────────

pub trait ChatDeps {
    fn env(&self) -> std::collections::BTreeMap<String, String>;
    fn now(&self) -> f64;
    fn now_ns(&self) -> String;
    fn log_request(&self, fields: &PyDict);
    fn log_incoming(&self, req: &PyVal, agent: i64);
    fn speed_record(
        &self,
        model: &str,
        secs: f64,
        ok: bool,
        tool_ok: Option<bool>,
        prompt_chars: Option<i64>,
    );
    fn extract_client_facts(&self, sys_text: &str) -> PyVal;
    /// 入站图片上传（§7.5.1）：默认「未接线」（None）；生产实现在 main.rs。
    fn upload_inline_image(&self, _payload: &str) -> Result<Option<String>, String> {
        Ok(None)
    }
    fn render_env(&self, facts: &PyVal, caps: &PyVal) -> String;
    fn detect_env(&self) -> PyVal;
    /// 空闲计时器（TS 是模块级 `idleStore`；Rust 交给 deps 持有，判据各自隔离）
    fn idle_store(&self) -> &RefCell<IdleStore>;
    /// Python `time.strftime("%Y-%m-%d %H:%M:%S", localtime())`（测试可覆盖为 UTC）
    fn now_stamp(&self, now: f64) -> String {
        now_stamp(now)
    }
}

struct MapEnv {
    vars: std::collections::BTreeMap<String, String>,
}

impl MapEnv {
    fn new(deps: &dyn ChatDeps) -> Self {
        Self { vars: deps.env() }
    }
}

impl Env for MapEnv {
    fn get(&self, name: &str) -> Option<String> {
        self.vars.get(name).cloned()
    }
}

// ── Python 语义小工具 ───────────────────────────────────────────────────

/// Python `time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())`（本机时区）。
pub fn now_stamp(now: f64) -> String {
    let secs = now as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        libc::localtime_r(&secs, &mut tm);
    }
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
        tm.tm_year + 1900,
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min,
        tm.tm_sec
    )
}

/// 纯函数版本（给定 UTC 偏移秒数）⇒ 判据可用固定偏移对拍（不依赖宿主机 TZ）。
pub fn stamp_with_offset(now: f64, offset_secs: i64) -> String {
    let shifted = now + offset_secs as f64;
    let secs = shifted as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        libc::gmtime_r(&secs, &mut tm);
    }
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
        tm.tm_year + 1900,
        tm.tm_mon + 1,
        tm.tm_mday,
        tm.tm_hour,
        tm.tm_min,
        tm.tm_sec
    )
}

/// Python `str(e)`（只取 message）。
pub fn err_str(e: &UpstreamError) -> String {
    e.message().to_owned()
}

/// Python `str(m.get("role") or "")`；非 dict ⇒ 抛（照搬，不许静默）。
pub fn role_of(m: &PyVal) -> Result<String, UpstreamError> {
    let PyVal::Dict(d) = m else {
        return Err(UpstreamError::Named(
            "Error".into(),
            "object has no attribute get".into(),
        ));
    };
    let r = d.get("role").unwrap_or(&PyVal::None);
    Ok(if py_truthy(r) {
        py_str(r)
    } else {
        String::new()
    })
}

fn course_name_of(c: &PyVal) -> Result<String, UpstreamError> {
    let PyVal::Dict(d) = c else {
        return Err(UpstreamError::Named(
            "Error".into(),
            "object has no attribute get".into(),
        ));
    };
    Ok(py_str(d.get("courseName").unwrap_or(&PyVal::None)))
}

/// Python `_agent_forward_system()`（默认关）。
pub fn agent_forward_system(env: &std::collections::BTreeMap<String, String>) -> bool {
    let s = env
        .get("POLYMAS_FORWARD_SYSTEM")
        .cloned()
        .unwrap_or_default()
        .trim()
        .to_owned();
    !s.is_empty() && s != "0"
}

/// Python `_agent_inject_env()`（默认关）。
pub fn agent_inject_env(env: &std::collections::BTreeMap<String, String>) -> bool {
    let s = env
        .get("POLYMAS_INJECT_ENV")
        .cloned()
        .unwrap_or_default()
        .trim()
        .to_owned();
    !s.is_empty() && s != "0"
}

/// Python `_compact_lite_mode()`。
pub fn compact_lite_mode(env: &std::collections::BTreeMap<String, String>) -> bool {
    env_int(env, "POLYMAS_COMPACT_LITE", 0) > 0
}

/// Python `_is_compaction_request(msgs)`。
pub fn is_compaction_request(msgs: &[PyVal]) -> bool {
    for m in msgs.iter().rev() {
        let Ok(role) = role_of(m) else {
            return false;
        };
        if role != "user" {
            continue;
        }
        let t = text_of(m).unwrap_or_default();
        if t.is_empty() {
            continue;
        }
        return py_lstrip(&t).starts_with(COMPACT_MARK);
    }
    false
}

/// Python `_has_tool_history(msgs)`。
pub fn has_tool_history(msgs: &[PyVal]) -> bool {
    for m in msgs {
        let PyVal::Dict(d) = m else {
            continue;
        };
        let Ok(role) = role_of(m) else {
            continue;
        };
        if role == "tool" {
            return true;
        }
        if d.get("tool_calls").is_some_and(py_truthy) {
            return true;
        }
    }
    false
}

pub fn err_obj(message: &str, type_: Option<&str>) -> PyVal {
    let mut inner = PyDict::new();
    inner.set("message", PyVal::Str(message.to_owned()));
    if let Some(t) = type_ {
        inner.set("type", PyVal::Str(t.to_owned()));
    }
    let mut d = PyDict::new();
    d.set("error", PyVal::Dict(inner));
    PyVal::Dict(d)
}

pub fn py_int(n: i64) -> PyVal {
    PyVal::Num(PyNum::new(n.to_string()))
}

fn arm_is_on(a: Arm) -> bool {
    matches!(a, Arm::On | Arm::A)
}

// ── 共用前置段 ─────────────────────────────────────────────────────────

#[derive(Clone)]
pub struct ChatPrep {
    pub msgs: Vec<PyVal>,
    pub raw_tools: PyVal,
    pub agent_mode: bool,
    pub clean_time: String,
    pub compact_lite: bool,
    pub proto_mode: bool,
    pub allowed: Vec<String>,
    pub specs: ToolSpecs,
    pub question: String,
    pub model: String,
    pub course: String,
    pub up_model: String,
    pub auto_flag: i64,
    pub up: String,
    pub old_proto_stripped: usize,
    pub native_stripped: usize,
    pub family: ProtoFamily,
    pub kimi_hist: String,
    pub kimi_hist_diag: PyDict,
    pub proto_repair: String,
    pub idle_reset: bool,
    pub idle_gap_sec: Option<f64>,
}

pub enum ChatPrepResult {
    Early(Response),
    Prep(Box<ChatPrep>),
}

/// ⭐ 前置段：解析 body / 判 agent / cleanTime / 压缩轻量 / 拼 question /
///   选路 / resolve。**不读 t0**（两条分支各自读）。
pub fn prepare_chat(
    gw: &mut dyn ChatGateway,
    body: &PyDict,
    deps: &dyn ChatDeps,
) -> Result<ChatPrepResult, UpstreamError> {
    let raw_msgs: Vec<PyVal> = match body.get("messages") {
        Some(PyVal::List(v)) if py_truthy(&PyVal::List(v.clone())) => v.clone(),
        _ => Vec::new(),
    };
    let (msgs, old_proto_stripped, native_stripped) = strip_old_protocol_messages(&raw_msgs);
    let raw_tools = body.get("tools").cloned().unwrap_or(PyVal::None);
    let agent_mode = matches!(&raw_tools, PyVal::List(v) if !v.is_empty());

    upload_inline_images(gw, deps, &raw_msgs)?;

    let env = MapEnv::new(deps);
    let env_map = deps.env();
    let (idle_reset, idle_gap_sec, new_session, clean_time) =
        plan_session(gw, body, deps, &msgs, &env_map, agent_mode)?;

    // ⭐ 入站留证（整块 try：任何一条消息不是 dict ⇒ 整块跳过）
    let _ = (|| -> Result<(), UpstreamError> {
        // ⚠️ TS 的 rawMsgs 直接是 `pyTruthy(messages) ? messages : []` ⇒
        //    messages 是**非空但非 list**（dict/str/数字）时 `for…of` 抛 TypeError
        //    ⇒ 整块 trace 被 catch 跳过。这里显式复刻（否则会多写一条 trace）。
        if let Some(v) = body.get("messages")
            && py_truthy(v)
            && !matches!(v, PyVal::List(_))
        {
            return Err(UpstreamError::Named(
                "TypeError".into(),
                "not iterable".into(),
            ));
        }
        let mut roles: Vec<PyVal> = Vec::new();
        let mut by_role = PyDict::new();
        for m in &raw_msgs {
            let r = role_of(m)?;
            roles.push(PyVal::Str(r.clone()));
            let prev = by_role
                .get(&r)
                .cloned()
                .unwrap_or(PyVal::Num(PyNum::new("0")));
            let n0 = match prev {
                PyVal::Num(n) => n.raw.parse::<f64>().unwrap_or(0.0),
                _ => 0.0,
            };
            by_role.set(
                &r,
                py_int(n0 as i64 + py_len(&text_of(m).unwrap_or_default()) as i64),
            );
        }
        let mut sys_parts: Vec<String> = Vec::new();
        for m in &raw_msgs {
            let r = role_of(m)?;
            if r == "system" || r == "developer" {
                sys_parts.push(text_of(m).unwrap_or_default());
            }
        }
        let sys_text = sys_parts.join("\n");
        let mut last_user = String::new();
        for m in raw_msgs.iter().rev() {
            if role_of(m)? != "user" {
                continue;
            }
            let t = text_of(m).unwrap_or_default();
            if !t.is_empty() {
                last_user = t;
                break;
            }
        }
        let mut top = PyDict::new();
        for k in ["model", "stream", "max_completion_tokens", "max_tokens"] {
            if let Some(v) = body.get(k) {
                top.set(k, v.clone());
            }
        }
        let mut extra = PyDict::new();
        extra.set("agent", PyVal::Bool(agent_mode));
        extra.set("top", PyVal::Dict(top));
        let keys: Vec<String> = body.keys().cloned().collect();
        extra.set(
            "top_keys",
            PyVal::List(py_sorted(&keys).into_iter().map(PyVal::Str).collect()),
        );
        extra.set("msgs_count", py_int(raw_msgs.len() as i64));
        extra.set("roles", PyVal::List(roles.into_iter().take(40).collect()));
        extra.set("chars_by_role", PyVal::Dict(by_role));
        extra.set("system_len", py_int(py_len(&sys_text) as i64));
        extra.set("system", PyVal::Str(sys_text));
        extra.set("last_user", PyVal::Str(last_user.clone()));
        extra.set(
            "tools_names",
            PyVal::List(
                if agent_mode {
                    declared_tool_names(&raw_tools)
                } else {
                    Vec::new()
                }
                .into_iter()
                .map(PyVal::Str)
                .collect(),
            ),
        );
        extra.set("messages", PyVal::List(raw_msgs.clone()));
        extra.set("oldproto_stripped", py_int(old_proto_stripped as i64));
        extra.set("native_stripped", py_int(native_stripped as i64));
        extra.set(
            "tools",
            if py_truthy(&raw_tools) {
                raw_tools.clone()
            } else {
                PyVal::List(Vec::new())
            },
        );
        gw.trace(
            "incoming",
            if last_user.is_empty() {
                NO_USER_TEXT
            } else {
                &last_user
            },
            Some(&extra),
        );
        Ok(())
    })();

    let mut family = ProtoFamily::Empty;
    let mut kimi_hist = "off".to_owned();
    let mut proto_repair = "off".to_owned();
    let mut kimi_hist_diag = PyDict::new();
    let compact_lite = agent_mode && compact_lite_mode(&env_map) && is_compaction_request(&msgs);
    let proto_mode = agent_mode && !compact_lite;
    let allowed = if agent_mode {
        declared_tool_names(&raw_tools)
    } else {
        Vec::new()
    };
    let specs = if agent_mode {
        tool_specs(&raw_tools)
    } else {
        ToolSpecs::new()
    };

    let mut user_texts: Vec<String> = Vec::new();
    for m in &msgs {
        if role_of(m)? == "user" {
            user_texts.push(text_of(m).unwrap_or_default());
        }
    }
    let mut question = user_texts
        .iter()
        .filter(|t| !t.is_empty())
        .cloned()
        .collect::<Vec<_>>()
        .join("\n");

    if proto_mode {
        let (_, quest) = pick_quest(&env, &PyVal::List(msgs.clone()), "");
        let mut env_extra = String::new();
        if agent_inject_env(&env_map) {
            let mut sys_parts: Vec<String> = Vec::new();
            let mut ok = true;
            for m in &msgs {
                match role_of(m) {
                    Ok(r) if r == "system" || r == "developer" => {
                        sys_parts.push(text_of(m).unwrap_or_default())
                    }
                    Ok(_) => {}
                    Err(_) => {
                        ok = false;
                        break;
                    }
                }
            }
            if ok {
                let sys_text = sys_parts.join("\n");
                let facts = deps.extract_client_facts(&sys_text);
                env_extra = deps.render_env(&facts, &deps.detect_env());
            }
        }
        let mut fam_model = String::new();
        // ⚠️ TS 是 `body.has("model") ? pyStr(...) : "polymas"` ⇒ **显式 null ⇒ "None"**
        let model_s = match body.get("model") {
            Some(v) => py_str(v),
            None => "polymas".to_owned(),
        };
        if let Ok((_, m0)) = gw.split_model(&model_s) {
            fam_model = m0;
        }
        family = family_of(&fam_model);
        let arm = kimi_native_history_arm(&env);
        kimi_hist = arm.as_str().to_owned();
        proto_repair = proto_repair_arm(&env).as_str().to_owned();
        let mut diag = JsonDiag::new();
        let opts = AgentBuildOpts {
            kimi_native_history: arm_is_on(arm),
            allowed: allowed.clone(),
            specs: specs.clone(),
            no_history: new_session,
        };
        question = build_agent_question(
            &env,
            &PyVal::List(msgs.clone()),
            &raw_tools,
            &quest,
            agent_forward_system(&env_map),
            &env_extra,
            family,
            &opts,
            &mut diag,
        )
        .map_err(|e| UpstreamError::Named("Error".into(), format!("{e:?}")))?;
        for (k, v) in diag.0.iter() {
            kimi_hist_diag.set(k.clone(), v.clone());
        }
        let mut ex = PyDict::new();
        ex.set("agent", PyVal::Bool(true));
        ex.set(
            "tools",
            py_int(match &raw_tools {
                PyVal::List(v) => v.len() as i64,
                _ => 0,
            }),
        );
        ex.set("messages", py_int(msgs.len() as i64));
        gw.trace("question", &question, Some(&ex));
    } else if compact_lite {
        let (_, quest) = pick_quest(&env, &PyVal::List(msgs.clone()), "");
        question = build_plain_question(
            &env,
            &PyVal::List(msgs.clone()),
            &quest,
            agent_forward_system(&env_map),
            idle_reset,
        )
        .map_err(|e| UpstreamError::Named("Error".into(), format!("{e:?}")))?;
        let mut ex = PyDict::new();
        ex.set("agent", PyVal::Bool(true));
        ex.set("compact_lite", PyVal::Bool(true));
        ex.set("tools", py_int(0));
        ex.set("messages", py_int(msgs.len() as i64));
        gw.trace("question", &question, Some(&ex));
    }

    // ⚠️ TS 是 `body.has("model") ? pyStr(...) : "polymas"` ⇒ **显式 null ⇒ "None"**
    let model = match body.get("model") {
        Some(v) => py_str(v),
        None => "polymas".to_owned(),
    };
    let (mut course, mut up_model) = gw
        .split_model(&model)
        .map_err(|e| UpstreamError::Named("Error".into(), err_str(&e)))?;
    let is_auto = gw.is_auto(&model);

    let mut agent_lane = false;
    let lane_mode = _agent_lane_mode(&env_map);
    if agent_mode && lane_mode != "off" {
        let mut ccodes: Vec<String> = Vec::new();
        if has_tool_history(&msgs) {
            ccodes = gw.course_model_codes(&course).clone();
        }
        if !ccodes.is_empty() {
            match gw.resolve_auto(&model, true, py_len(&question), true) {
                Ok((c, m)) => {
                    if !m.is_empty() {
                        let mut real_course = gw.split_course_only(&model);
                        if real_course.is_empty() {
                            let known: Vec<String> = gw
                                .courses()
                                .iter()
                                .filter_map(|x| course_name_of(x).ok())
                                .collect();
                            real_course = if !course.is_empty() && known.contains(&course) {
                                course.clone()
                            } else {
                                String::new()
                            };
                        }
                        if real_course.is_empty() {
                            course = if c.is_empty() { course } else { c };
                        } else {
                            course = real_course;
                        }
                        up_model = m;
                        agent_lane = true;
                    }
                }
                Err(e) => {
                    let mut f = PyDict::new();
                    f.set("model", PyVal::Str(model.clone()));
                    f.set("agent", py_int(1));
                    f.set("auto", py_int(2));
                    f.set("status", py_int(200));
                    f.set("ok", py_int(1));
                    f.set(
                        "error",
                        PyVal::Str(format!(
                            "agent泳道选路失败，用原模型：{}",
                            py_slice(&err_str(&e), 0, Some(160))
                        )),
                    );
                    deps.log_request(&f);
                }
            }
        }
    }

    let auto_flag = if agent_lane {
        2
    } else if is_auto {
        1
    } else {
        0
    };
    if is_auto && !agent_lane {
        match gw.resolve_auto(&model, agent_mode, py_len(&question), false) {
            Ok((c, m)) => {
                course = c;
                up_model = m;
            }
            Err(e) => {
                let mut f = PyDict::new();
                f.set("model", PyVal::Str(model.clone()));
                f.set("agent", py_int(if agent_mode { 1 } else { 0 }));
                f.set("auto", py_int(1));
                f.set("status", py_int(502));
                f.set("ok", py_int(0));
                f.set("error", PyVal::Str(py_slice(&err_str(&e), 0, Some(200))));
                deps.log_request(&f);
                return Ok(ChatPrepResult::Early(json_response(
                    502,
                    &err_obj(
                        &format!("自动选路失败：{}", err_str(&e)),
                        Some("upstream_error"),
                    ),
                )));
            }
        }
    }
    if course.is_empty() {
        course = env_map.get("POLYMAS_COURSE").cloned().unwrap_or_default();
    }

    if let Err(e) = gw.resolve(&course) {
        let mut f = PyDict::new();
        f.set("model", PyVal::Str(model.clone()));
        f.set("course", PyVal::Str(course.clone()));
        f.set("agent", py_int(if agent_mode { 1 } else { 0 }));
        f.set("status", py_int(502));
        f.set("ok", py_int(0));
        f.set("error", PyVal::Str(py_slice(&err_str(&e), 0, Some(200))));
        deps.log_request(&f);
        return Ok(ChatPrepResult::Early(json_response(
            502,
            &err_obj(&err_str(&e), Some("upstream_error")),
        )));
    }

    let up = if up_model.is_empty() {
        DEFAULT_MODEL.to_owned()
    } else {
        up_model.clone()
    };
    Ok(ChatPrepResult::Prep(Box::new(ChatPrep {
        msgs,
        raw_tools,
        agent_mode,
        clean_time,
        compact_lite,
        proto_mode,
        allowed,
        specs,
        question,
        model,
        course,
        up_model,
        auto_flag,
        up,
        old_proto_stripped,
        native_stripped,
        family,
        kimi_hist,
        kimi_hist_diag,
        proto_repair,
        idle_reset,
        idle_gap_sec,
    })))
}

// ── 非流式正文 ─────────────────────────────────────────────────────────

/// 非流式正文（stream=false）。
/// 入站图片上传换 ID（从 `prepare_chat` 抽出，2026-12-18）。
fn upload_inline_images(
    gw: &mut dyn ChatGateway,
    deps: &dyn ChatDeps,
    raw_msgs: &[PyVal],
) -> Result<(), UpstreamError> {
    // ⭐ §7.5.1：入站图片先上传换 ID，再随本轮请求带给上游（默认桩返回 None ⇒ 报错不静默）
    let images = crate::upload::extract_inline_images(&PyVal::List(raw_msgs.to_vec()));
    if images.is_empty() {
        gw.set_file_ids(Vec::new());
    } else {
        let mut ids: Vec<String> = Vec::new();
        for (i, payload) in images.iter().enumerate() {
            match deps.upload_inline_image(payload) {
                Ok(Some(id)) => ids.push(id),
                // ⚠️ 与 TS 现状一致：没有上传能力（默认桩）时**忽略**图片，不改变原有行为
                Ok(None) => {}
                Err(e) => {
                    return Err(UpstreamError::Named(
                        "RuntimeError".into(),
                        format!("第 {} 张图片上传失败：{e}", i + 1),
                    ));
                }
            }
        }
        gw.set_file_ids(ids);
    }
    Ok(())
}

/// 会话边界（空闲/指纹）→ `(idle_reset, idle_gap_sec)`；顺带设置 cleanTime 与入站日志。
#[allow(clippy::too_many_arguments)]
fn plan_session(
    gw: &mut dyn ChatGateway,
    body: &PyDict,
    deps: &dyn ChatDeps,
    msgs: &[PyVal],
    env_map: &std::collections::BTreeMap<String, String>,
    agent_mode: bool,
) -> Result<(bool, Option<f64>, bool, String), UpstreamError> {
    // ⭐ 空闲清历史
    let mut first_user = String::new();
    for m in msgs {
        if role_of(m)? != "user" {
            continue;
        }
        let t = text_of(m).unwrap_or_default();
        if !t.is_empty() {
            first_user = t;
            break;
        }
    }
    let idle_key = {
        // ⚠️ TS 是 `body.has("model") ? pyStr(...) : "polymas"` ⇒ **显式 null ⇒ "None"**
        let model_s = match body.get("model") {
            Some(v) => py_str(v),
            None => "polymas".to_owned(),
        };
        match gw.split_model(&model_s) {
            Ok((c0, m0)) => session_key_of(Some(&c0), Some(&m0), Some(&first_user)),
            Err(_) => session_key_of(Some(""), Some(""), Some(&first_user)),
        }
    };
    let idle_env: std::collections::HashMap<String, String> = env_map
        .iter()
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    let idle_minutes = idle_reset_minutes_of(&idle_env);
    let idle_dec: IdleDecision = {
        let mut store = deps.idle_store().borrow_mut();
        decide_idle_reset(&mut store, &idle_key, deps.now(), idle_minutes)
    };
    let idle_reset = idle_dec.reset;
    let idle_gap_sec = idle_dec.gap_sec;

    let ct_mode = clean_time_mode(env_map);
    // ⭐ fingerprint 模式：同一会话的首轮清一次上游（不依赖时间；15 分钟空闲已停用）
    let fp_new = if ct_mode == "fingerprint" {
        let mut store = deps.idle_store().borrow_mut();
        crate::server::idle::mark_seen(&mut store, &idle_key, deps.now())
    } else {
        false
    };
    let new_session = crate::server::handler::session_reset(idle_reset, &ct_mode, fp_new);
    let clean_time = if new_session || (ct_mode == "agent" && agent_mode) {
        deps.now_stamp(deps.now())
    } else {
        String::new()
    };
    gw.set_clean_time(&clean_time);
    deps.log_incoming(&PyVal::Dict(body.clone()), if agent_mode { 1 } else { 0 });
    Ok((idle_reset, idle_gap_sec, new_session, clean_time))
}

pub fn handle_chat_non_stream(
    gw: &mut dyn ChatGateway,
    body: &PyDict,
    deps: &dyn ChatDeps,
) -> Result<Response, UpstreamError> {
    let r = prepare_chat(gw, body, deps)?;
    let p = match r {
        ChatPrepResult::Early(resp) => return Ok(resp),
        ChatPrepResult::Prep(p) => *p,
    };

    let t0 = deps.now();
    let mut answer: String;
    let mut reasoning: String;
    let q = p.question.clone();
    let mut retry_arm = "off".to_owned();
    let mut retried = 0i64;
    let mut retry_reason: Option<String> = None;
    let mut retry_first_ms: Option<i64> = None;
    let mut retry_ok: Option<i64> = None;
    let mut diag = JsonDiag::new();
    let mut kind = "text".to_owned();
    let mut val: PyVal = PyVal::Str(String::new());
    let mut loop_closers = 0usize;
    let env = MapEnv::new(deps);

    fn calls_of(val: &PyVal) -> Vec<crate::protocol::tags::Call> {
        val.as_list()
            .map(|l| {
                l.iter()
                    .filter_map(|c| match c {
                        PyVal::List(pair) if pair.len() == 2 => Some(crate::protocol::tags::Call {
                            name: py_str(&pair[0]),
                            args: py_str(&pair[1]),
                        }),
                        _ => None,
                    })
                    .collect()
            })
            .unwrap_or_default()
    }

    let parse_now = |answer: &mut String,
                     diag: &mut JsonDiag,
                     kind: &mut String,
                     val: &mut PyVal,
                     loop_closers: &mut usize|
     -> Result<(), UpstreamError> {
        let (out, n) = crate::protocol::degeneration::collapse_stray_closers(answer);
        if n > 0 {
            *loop_closers += n;
            *answer = out;
        }
        if p.proto_mode {
            let outcome = parse_agent_reply_safe(
                answer,
                &p.allowed,
                diag,
                Some(&p.specs),
                matches!(p.proto_repair.as_str(), "on" | "a"),
            );
            match outcome {
                crate::protocol::index::ParseOutcome::Calls(calls) => {
                    *kind = "calls".to_owned();
                    *val = PyVal::List(
                        calls
                            .into_iter()
                            .map(|c| PyVal::List(vec![PyVal::Str(c.name), PyVal::Str(c.args)]))
                            .collect(),
                    );
                }
                crate::protocol::index::ParseOutcome::Text(t) => {
                    *kind = "text".to_owned();
                    *val = PyVal::Str(t);
                }
            }
        } else {
            *kind = "text".to_owned();
            *val = PyVal::Str(strip_provider_decoration(answer));
        }
        Ok(())
    };

    let (a, rsn) = match gw.ask(&p.course, &q, &p.up) {
        Ok(v) => v,
        Err(e) => {
            deps.speed_record(&p.up, deps.now() - t0, false, None, None);
            let mut f = PyDict::new();
            f.set("model", PyVal::Str(p.model.clone()));
            f.set("course", PyVal::Str(p.course.clone()));
            f.set("upstream", PyVal::Str(p.up.clone()));
            f.set("agent", py_int(if p.agent_mode { 1 } else { 0 }));
            f.set("stream", py_int(0));
            f.set("auto", py_int(p.auto_flag));
            f.set("ms", py_int(((deps.now() - t0) * 1000.0).trunc() as i64));
            f.set("status", py_int(502));
            f.set("ok", py_int(0));
            f.set("error", PyVal::Str(py_slice(&err_str(&e), 0, Some(200))));
            deps.log_request(&f);
            return Ok(json_response(
                502,
                &err_obj(&err_str(&e), Some("upstream_error")),
            ));
        }
    };
    answer = a;
    reasoning = rsn;
    parse_now(
        &mut answer,
        &mut diag,
        &mut kind,
        &mut val,
        &mut loop_closers,
    )?;
    deps.speed_record(
        &p.up,
        deps.now() - t0,
        kind == "calls" || !py_strip(&py_str(&val)).is_empty(),
        Some(kind == "calls"),
        Some(py_len(&p.question) as i64),
    );

    if p.proto_mode {
        for attempt in 0..3i64 {
            let calls = calls_of(&val);
            let trig = retry_trigger_of(
                Some(&diag),
                &calls,
                &p.specs,
                kind == "text" && py_strip(&py_str(&val)).is_empty(),
            );
            let Some(trig) = trig else { break };
            if attempt >= max_retries_for(Some(&trig.reason)) {
                break;
            }
            let first_ms = ((deps.now() - t0) * 1000.0).trunc() as i64;
            retry_arm = broken_retry_arm(&env).as_str().to_owned();
            if !retry_allowed(&retry_arm, first_ms, retry_max_first_ms(&env)) {
                break;
            }
            retried = attempt + 1;
            retry_reason = Some(trig.reason.clone());
            retry_first_ms = Some(first_ms);
            {
                let mut ex = PyDict::new();
                ex.set("agent", PyVal::Bool(true));
                ex.set("reason", PyVal::Str(trig.reason.clone()));
                gw.trace("retry", &q, Some(&ex));
            }
            let (a2, r2) = gw.ask(&p.course, &q, &p.up)?;
            answer = a2;
            reasoning = r2;
            diag.0.clear();
            parse_now(
                &mut answer,
                &mut diag,
                &mut kind,
                &mut val,
                &mut loop_closers,
            )?;
            deps.speed_record(
                &p.up,
                deps.now() - t0,
                kind == "calls" || !py_strip(&py_str(&val)).is_empty(),
                Some(kind == "calls"),
                Some(py_len(&p.question) as i64),
            );
            let calls2 = calls_of(&val);
            let ok = retry_ok_for(
                &kind,
                &calls2,
                &p.specs,
                kind == "text" && !py_strip(&py_str(&val)).is_empty(),
                diag.get("proto_broken").is_some_and(py_truthy),
            );
            retry_ok = Some(ok);
        }
    }

    let mut msg = PyDict::new();
    msg.set("role", PyVal::Str("assistant".to_owned()));
    msg.set("content", PyVal::Str(strip_provider_decoration(&answer)));
    let mut finish = "stop".to_owned();

    if p.proto_mode {
        if kind == "calls" {
            msg = PyDict::new();
            msg.set("role", PyVal::Str("assistant".to_owned()));
            let keep = match diag.get("answer_text") {
                Some(PyVal::Str(s)) => s.clone(),
                _ => String::new(),
            };
            msg.set(
                "content",
                if keep.is_empty() {
                    PyVal::None
                } else {
                    PyVal::Str(keep)
                },
            );
            let calls: Vec<(String, String)> = val
                .as_list()
                .map(|l| {
                    l.iter()
                        .filter_map(|c| match c {
                            PyVal::List(pair) if pair.len() == 2 => {
                                Some((py_str(&pair[0]), py_str(&pair[1])))
                            }
                            _ => None,
                        })
                        .collect()
                })
                .unwrap_or_default();
            let tcs: Vec<PyVal> = tool_calls_of(&calls, &deps.now_ns())
                .into_iter()
                .map(PyVal::Dict)
                .collect();
            msg.set("tool_calls", PyVal::List(tcs));
            finish = "tool_calls".to_owned();
        } else {
            msg.set(
                "content",
                PyVal::Str(strip_provider_decoration(&py_str(&val))),
            );
        }
    }

    if !reasoning.is_empty() {
        let (out, n) = crate::protocol::degeneration::collapse_stray_closers(&reasoning);
        if n > 0 {
            loop_closers += n;
            reasoning = out;
        }
        msg.set(
            "reasoning_content",
            PyVal::Str(sanitize_reasoning(
                &strip_provider_decoration(&reasoning),
                None,
                None,
            )),
        );
    }
    if !reasoning.is_empty() {
        let mut ex = PyDict::new();
        ex.set("agent", PyVal::Bool(p.agent_mode));
        ex.set("model", PyVal::Str(p.up.clone()));
        gw.trace("reasoning", &reasoning, Some(&ex));
    }

    let content_v = msg.get("content").cloned().unwrap_or(PyVal::None);
    // Python `contentV ?? ""`：null ⇒ 空串（不是 str(None)="None"）
    let mut comp = match &content_v {
        PyVal::None => String::new(),
        other => py_str(other),
    };
    let tcs = msg.get("tool_calls").cloned().unwrap_or(PyVal::None);
    if py_truthy(&tcs) {
        comp.push_str(&py_dumps(&tcs).unwrap_or_default());
    }
    let usage = usage_for(Some(&p.question), Some(&comp));
    let broken_no_calls = p.proto_mode
        && !py_truthy(&tcs)
        && diag.get("proto_broken").is_some_and(py_truthy)
        && !diag.get("proto_degraded").is_some_and(py_truthy);
    let blank = !py_truthy(&tcs) && (py_strip(&comp).is_empty() || broken_no_calls);
    let broken_shape = if diag.get("proto_broken").is_some_and(py_truthy) {
        py_str(diag.get("proto_shape").unwrap_or(&PyVal::None))
    } else {
        String::new()
    };
    let blank_log_err = if !broken_shape.is_empty() {
        format!("truncated_tool_call: 上游工具调用不完整，已拒绝执行（{broken_shape}）")
    } else {
        // ⭐ 2026-12-17：空答复留痕（只进 trace / 日志；客户端只拿固定 msg）
        let d = crate::gateway::updiag::snapshot();
        if d.active {
            let mut ex = PyDict::new();
            ex.set("status", PyVal::Num(PyNum::new(d.status.to_string())));
            ex.set("bytes", PyVal::Num(PyNum::new(d.bytes.to_string())));
            ex.set("events", PyVal::Num(PyNum::new(d.events.to_string())));
            ex.set("content_type", PyVal::Str(d.content_type.clone()));
            ex.set("head_truncated", PyVal::Bool(d.head_truncated));
            gw.trace("upstream_raw", &d.head_text(), Some(&ex));
            format!("empty_answer: 上游未返回任何内容（{}）", d.shape())
        } else {
            "empty_answer: 上游未返回任何内容".to_owned()
        }
    };
    let blank_msg = if !broken_shape.is_empty() {
        "上游工具调用不完整，已拒绝执行"
    } else {
        "上游未返回任何内容"
    };
    let tcs_len = match &tcs {
        PyVal::List(v) if py_truthy(&tcs) => v.len() as i64,
        _ => 0,
    };

    log_non_stream(
        deps,
        NonStreamLog {
            p: &p,
            diag: &diag,
            t0,
            retried,
            retry_arm: &retry_arm,
            retry_reason: &retry_reason,
            retry_first_ms,
            retry_ok,
            loop_closers,
            reasoning: &reasoning,
            comp: &comp,
            tcs_len,
            blank,
            blank_log_err: &blank_log_err,
            usage: &usage,
            finish: &finish,
        },
    );

    if blank {
        return Ok(json_response(
            502,
            &err_obj(blank_msg, Some("upstream_error")),
        ));
    }

    let mut choice = PyDict::new();
    choice.set("index", py_int(0));
    choice.set("message", PyVal::Dict(msg));
    choice.set("finish_reason", PyVal::Str(finish));
    let mut out = PyDict::new();
    out.set("id", PyVal::Str("chatcmpl-polymas".to_owned()));
    out.set("object", PyVal::Str("chat.completion".to_owned()));
    out.set("created", py_int(deps.now().trunc() as i64));
    out.set("model", PyVal::Str(p.model.clone()));
    out.set("choices", PyVal::List(vec![PyVal::Dict(choice)]));
    out.set("usage", PyVal::Dict(usage));
    Ok(json_response(200, &PyVal::Dict(out)))
}

/// 非流式请求日志的入参（从 `handle_chat_non_stream` 抽出，2026-12-18）。
struct NonStreamLog<'a> {
    p: &'a ChatPrep,
    diag: &'a JsonDiag,
    t0: f64,
    retried: i64,
    retry_arm: &'a str,
    retry_reason: &'a Option<String>,
    retry_first_ms: Option<i64>,
    retry_ok: Option<i64>,
    loop_closers: usize,
    reasoning: &'a str,
    comp: &'a str,
    tcs_len: i64,
    blank: bool,
    blank_log_err: &'a str,
    usage: &'a PyDict,
    finish: &'a str,
}

/// 请求日志（机读字段集是契约：一个不多一个不少）。
fn log_non_stream(deps: &dyn ChatDeps, l: NonStreamLog<'_>) {
    let p = l.p;
    let diag = l.diag;
    let t0 = l.t0;
    let retried = l.retried;
    let retry_arm = l.retry_arm;
    let retry_reason = l.retry_reason;
    let retry_first_ms = l.retry_first_ms;
    let retry_ok = l.retry_ok;
    let loop_closers = l.loop_closers;
    let reasoning = l.reasoning;
    let comp = l.comp;
    let tcs_len = l.tcs_len;
    let blank = l.blank;
    let blank_log_err = l.blank_log_err;
    let usage = l.usage;
    let finish = l.finish;
    let mut f = PyDict::new();
    f.set("model", PyVal::Str(p.model.clone()));
    f.set("course", PyVal::Str(p.course.clone()));
    f.set("upstream", PyVal::Str(p.up.clone()));
    f.set("agent", py_int(if p.agent_mode { 1 } else { 0 }));
    f.set("stream", py_int(0));
    f.set("auto", py_int(p.auto_flag));
    f.set("ct", py_int(if p.clean_time.is_empty() { 0 } else { 1 }));
    f.set("idle_reset", py_int(if p.idle_reset { 1 } else { 0 }));
    f.set(
        "idle_gap_s",
        match p.idle_gap_sec {
            Some(g) => PyVal::Num(PyNum::new(crate::openai::pydump::py_float_repr(g))),
            None => PyVal::None,
        },
    );
    f.set("oldproto_stripped", py_int(p.old_proto_stripped as i64));
    f.set("native_stripped", py_int(p.native_stripped as i64));
    f.set(
        "native_loop_closers",
        if loop_closers > 0 {
            py_int(loop_closers as i64)
        } else {
            PyVal::None
        },
    );
    f.set(
        "proto_family",
        if p.family.as_str().is_empty() {
            PyVal::None
        } else {
            PyVal::Str(p.family.as_str().to_owned())
        },
    );
    f.set("kimi_hist", PyVal::Str(p.kimi_hist.clone()));
    f.set(
        "kimi_hist_fallback",
        p.kimi_hist_diag
            .get("kimi_hist_fallback")
            .cloned()
            .unwrap_or(PyVal::None),
    );
    f.set(
        "kimi_hist_converted",
        p.kimi_hist_diag
            .get("kimi_hist_converted")
            .cloned()
            .unwrap_or_else(|| py_int(0)),
    );
    f.set(
        "kimi_hist_broken",
        p.kimi_hist_diag
            .get("kimi_hist_broken")
            .cloned()
            .unwrap_or_else(|| py_int(0)),
    );
    f.set("ms", py_int(((deps.now() - t0) * 1000.0).trunc() as i64));
    f.set("status", py_int(if blank { 502 } else { 200 }));
    f.set("ok", py_int(if blank { 0 } else { 1 }));
    f.set(
        "error",
        if blank {
            PyVal::Str(blank_log_err.to_owned())
        } else {
            PyVal::None
        },
    );
    f.set("prompt_chars", py_int(py_len(&p.question) as i64));
    f.set("answer_chars", py_int(py_len(comp) as i64));
    f.set("reasoning_chars", py_int(py_len(reasoning) as i64));
    f.set(
        "tokens_in",
        usage.get("prompt_tokens").cloned().unwrap_or(PyVal::None),
    );
    f.set(
        "tokens_out",
        usage
            .get("completion_tokens")
            .cloned()
            .unwrap_or(PyVal::None),
    );
    f.set("finish", PyVal::Str(finish.to_owned()));
    f.set(
        "kind",
        if p.compact_lite {
            PyVal::Str("summary".to_owned())
        } else {
            PyVal::None
        },
    );
    f.set("tool_calls", py_int(tcs_len));
    f.set(
        "proto_broken",
        py_int(if diag.get("proto_broken").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set(
        "truncated",
        py_int(if diag.get("truncated").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set(
        "stripped",
        py_int(if diag.get("stripped").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    for k in ["proto_recovered", "proto_rescue"] {
        f.set(k, diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set(
        "proto_degraded",
        py_int(if diag.get("proto_degraded").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    for k in [
        "bare_keys",
        "proto_shape",
        "native_family",
        "native_outer_closed",
        "native_tail_truncated",
        "native_tag_onesided",
        "native_name_inferred",
        "native_name_ambiguous",
        "tool_names",
        "json_keys",
    ] {
        f.set(k, diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set(
        "loose_json",
        py_int(if diag.get("loose_json").is_some_and(py_truthy) {
            1
        } else {
            0
        }),
    );
    f.set("proto_repair", PyVal::Str(p.proto_repair.clone()));
    for k in ["proto_normalized", "proto_repaired"] {
        f.set(k, diag.get(k).cloned().unwrap_or(PyVal::None));
    }
    f.set("retry", py_int(retried));
    f.set("retry_arm", PyVal::Str(retry_arm.to_owned()));
    f.set(
        "retry_reason",
        match retry_reason {
            Some(s) => PyVal::Str(s.clone()),
            None => PyVal::None,
        },
    );
    f.set(
        "retry_first_ms",
        match retry_first_ms {
            Some(n) => py_int(n),
            None => PyVal::None,
        },
    );
    f.set(
        "retry_ok",
        match retry_ok {
            Some(n) => py_int(n),
            None => PyVal::None,
        },
    );
    deps.log_request(&f);
}

// 保留：handlers 需要判断空答复保护开关（stream 用；这里也导出给调用方）。
#[allow(dead_code)]
fn _guard_probe(env: &std::collections::BTreeMap<String, String>) -> bool {
    stream_empty_guard_on(env)
}

// `HandlerGateway` 的 import 只用于 trait 一致性（chat 的调用方需要两者）。
#[allow(dead_code)]
fn _gw_bounds(env: &MapEnv) -> bool {
    let _ = env.get("x");
    true
}

#[allow(dead_code)]
fn _estimates(s: &str) -> i64 {
    estimate_tokens(Some(s))
}

#[allow(dead_code)]
fn _specs_ty(_: &ToolSpecs) {}

#[allow(dead_code)]
fn _now_stamp_ty(f: fn(f64) -> String) -> fn(f64) -> String {
    f
}

#[allow(dead_code)]
fn _handler_trait(_: &dyn HandlerGateway) {}

#[allow(dead_code)]
fn _full_stamp(now: f64) -> String {
    encode_utf8_strict(&stamp_with_offset(now, 0));
    now_stamp(now)
}

#[allow(dead_code)]
fn _sorted_ty(v: &[String]) -> Vec<String> {
    py_sorted(v)
}

#[allow(dead_code)]
fn _rstrip_ty(s: &str) -> &str {
    py_rstrip(s)
}
