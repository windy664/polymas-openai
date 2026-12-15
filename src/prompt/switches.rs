//! switches —— 提示词装配层的 env 开关（TS `src/prompt/switches.ts` 331 行）。
//!
//! ## 为什么不能「统一成一种写法」
//! 这些口径是**生产上跑着的样子**，不是「应该的样子」。三个坑必须逐个复现：
//!
//! 1. `POLYMAS_DESC_COMPRESS` **不 lower** ⇒ `"ON"` 不算开（`truthyCs`）；
//! 2. `POLYMAS_AGENT_TOOL_HINT` / `POLYMAS_TOOL_SCAFFOLD` 是**反向**判定（缺省开）；
//! 3. `POLYMAS_AGENT_EXTRA_PROMPT` 只 `strip()`，既不当开关也不 lower。
//!
//! 另有一处用 **JS 的 `.trim()`** 而不是 Python 的 strip：`POLYMAS_RETRY_MAX_FIRST_MS`。
//! 两者对 `U+0085`(NEL) 与 `U+FEFF`(BOM) 的判断相反，见 `config::is_js_ws`。
//!
//! ## 每次调用都读 env
//! Python 侧那几个模块级常量是 import 期读的；本层按方案做成函数 ⇒ 只要进程内
//! env 不变，行为与 Python 逐字一致，同时保留「改 env 立刻生效」。
//!
//! ## 三态开关的全局状态
//! `ab` 模式用的是**进程级**计数器（TS 侧是模块级 `let`）。
//! 这里用 `AtomicUsize`，语义与之相同：第一次取 `a`，之后 a/b 交替。

use crate::config::{Env, js_trim, py_float, py_int, py_lower, py_strip};
use std::sync::atomic::{AtomicUsize, Ordering};
pub const MAX_TOOLS: usize = 24;
pub const UNWRAP_DEPTH: usize = 3;
pub const MAX_ENUM_VALUES: usize = 8;
pub const MAX_ENUM_VALUE_CHARS: usize = 40;
pub const DEFAULT_DESC_BUDGET: i64 = 4600;

pub const PROTOCOL_REQUIREMENT: &str =
    "要求：直接输出 JSON 本身，不要解释、不要加代码块、不要反问、不要教学引导、不要 emoji。";
pub const PROTOCOL_REQUIREMENT_PLAN: &str =
    "要求：直接输出 JSON 本身，不要解释、不要加代码块、不要教学引导、不要 emoji。";

// ── env 名字常量（拼错必须在编译期就红，而不是静默读到空串）─────────────────

pub const ENV_MAX_CONTEXT_CHARS: &str = "POLYMAS_MAX_CONTEXT_CHARS";
pub const ENV_CONTEXT_HEAD_RATIO: &str = "POLYMAS_CONTEXT_HEAD_RATIO";
pub const ENV_MAX_DESC_CHARS: &str = "POLYMAS_MAX_DESC_CHARS";
pub const ENV_MAX_PARAMS_CHARS: &str = "POLYMAS_MAX_PARAMS_CHARS";
pub const ENV_DESC_BUDGET: &str = "POLYMAS_DESC_BUDGET";
pub const ENV_HIST_TOOL_CHARS: &str = "POLYMAS_HIST_TOOL_CHARS";
pub const ENV_HIST_CALL_ARGS_CHARS: &str = "POLYMAS_HIST_CALL_ARGS_CHARS";
pub const ENV_TOOL_RESULT_CHARS: &str = "POLYMAS_TOOL_RESULT_CHARS";
pub const ENV_TOOL_FENCE: &str = "POLYMAS_TOOL_FENCE";
pub const ENV_PLAIN_FINAL: &str = "POLYMAS_PLAIN_FINAL";
pub const ENV_PLAN_ASK_HINT: &str = "POLYMAS_PLAN_ASK_HINT";
pub const ENV_QUEST_REAL_USER: &str = "POLYMAS_QUEST_REAL_USER";
pub const ENV_AGENT_SOFT_PROTOCOL: &str = "POLYMAS_AGENT_SOFT_PROTOCOL";
pub const ENV_AGENT_TOOL_HINT: &str = "POLYMAS_AGENT_TOOL_HINT";
pub const ENV_TOOL_SCAFFOLD: &str = "POLYMAS_TOOL_SCAFFOLD";
pub const ENV_TOOL_SCHEMA_RAW: &str = "POLYMAS_TOOL_SCHEMA_RAW";
pub const ENV_DESC_COMPRESS: &str = "POLYMAS_DESC_COMPRESS";
pub const ENV_TOOL_EXAMPLE_FAKE: &str = "POLYMAS_TOOL_EXAMPLE_FAKE";
pub const ENV_DESC_KEEP_TRIGGER: &str = "POLYMAS_DESC_KEEP_TRIGGER";
pub const ENV_TOOL_PROTO_FENCE: &str = "POLYMAS_TOOL_PROTO_FENCE";
pub const ENV_TOOL_ORDER: &str = "POLYMAS_TOOL_ORDER";
pub const ENV_TOOL_BLOCK_AT: &str = "POLYMAS_TOOL_BLOCK_AT";
pub const ENV_TOOL_WORDING: &str = "POLYMAS_TOOL_WORDING";
pub const ENV_AGENT_EXTRA_PROMPT: &str = "POLYMAS_AGENT_EXTRA_PROMPT";
pub const ENV_KIMI_NATIVE_HISTORY: &str = "POLYMAS_KIMI_NATIVE_HISTORY";
pub const ENV_KIMI_XTML_TEACH: &str = "POLYMAS_KIMI_XTML_TEACH";
pub const ENV_BROKEN_RETRY: &str = "POLYMAS_BROKEN_RETRY";
pub const ENV_PROTO_REPAIR: &str = "POLYMAS_PROTO_REPAIR";
pub const ENV_RETRY_MAX_FIRST_MS: &str = "POLYMAS_RETRY_MAX_FIRST_MS";

// ── 三种判定口径（逐个对应 TS 里的三个 helper）─────────────────────────────

fn raw(env: &dyn Env, name: &str) -> String {
    env.get(name).unwrap_or_default()
}

fn truthy_set(v: &str) -> bool {
    matches!(v, "1" | "on" | "true" | "yes")
}

/// Python: (os.environ.get(X) or "").strip().lower() in ("1","on","true","yes")
pub fn env_truthy(env: &dyn Env, name: &str) -> bool {
    let raw_v = raw(env, name);
    truthy_set(&py_lower(py_strip(&raw_v)))
}

/// Python: os.environ.get(X, D).strip().lower() not in ("0","off","false","no")
pub fn env_not_falsy(env: &dyn Env, name: &str, dflt: &str) -> bool {
    let raw_v = raw(env, name);
    let v = if raw_v.is_empty() {
        dflt.to_owned()
    } else {
        raw_v
    };
    !matches!(
        py_lower(py_strip(&v)).as_str(),
        "0" | "off" | "false" | "no"
    )
}

// ── 数值常量（Python 是 import 期 int()/float()，非法值直接抛）──────────────

pub fn max_context_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_MAX_CONTEXT_CHARS);
    if v.is_empty() {
        Ok(200_000)
    } else {
        py_int(&v)
    }
}

pub fn context_head_ratio(env: &dyn Env) -> Result<f64, crate::config::ConfigError> {
    let v = raw(env, ENV_CONTEXT_HEAD_RATIO);
    if v.is_empty() { Ok(0.4) } else { py_float(&v) }
}

pub fn max_desc_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_MAX_DESC_CHARS);
    if v.is_empty() { Ok(80) } else { py_int(&v) }
}

pub fn max_params_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_MAX_PARAMS_CHARS);
    if v.is_empty() { Ok(400) } else { py_int(&v) }
}

/// Python: try int(env or DEFAULT) except ValueError: DEFAULT; max(200, v)
pub fn desc_budget(env: &dyn Env) -> i64 {
    let raw_v = raw(env, ENV_DESC_BUDGET);
    let v = if raw_v.is_empty() {
        DEFAULT_DESC_BUDGET
    } else {
        py_int(&raw_v).unwrap_or(DEFAULT_DESC_BUDGET)
    };
    v.max(200)
}

/// 历史里每条工具结果的截断字数（码点）；0 = 不截断（缺省）。
pub fn hist_tool_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_HIST_TOOL_CHARS);
    if v.is_empty() { Ok(0) } else { py_int(&v) }
}

/// 历史里 assistant 的 tool_calls 参数保留字数；0 = 原样（缺省）。
pub fn hist_call_args_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_HIST_CALL_ARGS_CHARS);
    if v.is_empty() { Ok(0) } else { py_int(&v) }
}

/// 上一步工具返回（toolTail）保留字数；0 = 原样（缺省）。
pub fn tool_result_chars(env: &dyn Env) -> Result<i64, crate::config::ConfigError> {
    let v = raw(env, ENV_TOOL_RESULT_CHARS);
    if v.is_empty() { Ok(0) } else { py_int(&v) }
}

// ── 布尔开关 ────────────────────────────────────────────────────────────

pub fn tool_fence_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_TOOL_FENCE)
}

pub fn plain_final_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_PLAIN_FINAL)
}

pub fn plan_ask_hint_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_PLAN_ASK_HINT)
}

pub fn quest_real_user_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_QUEST_REAL_USER)
}

/// Python: os.environ.get(SOFT_PROTOCOL_ENV, "0") ⇒ **缺省 "0"**
pub fn soft_protocol_on(env: &dyn Env) -> bool {
    let raw_v = raw(env, ENV_AGENT_SOFT_PROTOCOL);
    let v = if raw_v.is_empty() {
        "0".to_owned()
    } else {
        raw_v
    };
    truthy_set(&py_lower(py_strip(&v)))
}

/// 缺省**开**（反向判定）
pub fn tool_need_hint_on(env: &dyn Env) -> bool {
    env_not_falsy(env, ENV_AGENT_TOOL_HINT, "1")
}

/// 缺省**开**（反向判定）
pub fn tool_scaffold_on(env: &dyn Env) -> bool {
    env_not_falsy(env, ENV_TOOL_SCAFFOLD, "1")
}

/// ⚠️ 缺省**跟随** `POLYMAS_DESC_COMPRESS` 的反面；显式给值才单独覆盖。
pub fn tool_schema_raw_on(env: &dyn Env) -> bool {
    let v = env.get(ENV_TOOL_SCHEMA_RAW).unwrap_or_default();
    if !v.is_empty() {
        return env_truthy(env, ENV_TOOL_SCHEMA_RAW);
    }
    !desc_compress_on(env)
}

/// ⚠️ **不 lower**：`"ON"` 不算开（Python 侧就是这个写法）。
pub fn desc_compress_on(env: &dyn Env) -> bool {
    let raw_v = raw(env, ENV_DESC_COMPRESS);
    matches!(py_strip(&raw_v), "1" | "true" | "yes" | "on")
}

pub fn tool_example_fake_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_TOOL_EXAMPLE_FAKE)
}

pub fn desc_keep_trigger_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_DESC_KEEP_TRIGGER)
}

pub fn proto_fence_on(env: &dyn Env) -> bool {
    env_truthy(env, ENV_TOOL_PROTO_FENCE)
}

pub fn tool_order_head(env: &dyn Env) -> bool {
    let raw_v = raw(env, ENV_TOOL_ORDER);
    py_lower(py_strip(&raw_v)) == "head"
}

pub fn tool_block_at_head(env: &dyn Env) -> bool {
    let raw_v = raw(env, ENV_TOOL_BLOCK_AT);
    py_lower(py_strip(&raw_v)) == "head"
}

pub fn tool_wording_plain(env: &dyn Env) -> bool {
    let raw_v = raw(env, ENV_TOOL_WORDING);
    py_lower(py_strip(&raw_v)) == "plain"
}

/// Python: os.environ.get(EXTRA_PROMPT_ENV, "").strip()
pub fn extra_prompt(env: &dyn Env) -> String {
    let raw_v = raw(env, ENV_AGENT_EXTRA_PROMPT);
    py_strip(&raw_v).to_owned()
}

// ── 三态开关（off / on / ab）─────────────────────────────────────────────

/// 三态开关的取值。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Tri {
    Off,
    On,
    Ab,
}

impl Tri {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::On => "on",
            Self::Ab => "ab",
        }
    }
}

/// 本次请求走哪条臂：`off` / `on` / `a` / `b`。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Arm {
    Off,
    On,
    A,
    B,
}

impl Arm {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::On => "on",
            Self::A => "a",
            Self::B => "b",
        }
    }
}

fn tri_of(env: &dyn Env, name: &str) -> Tri {
    let raw_v = raw(env, name);
    let v = py_lower(py_strip(&raw_v));
    if matches!(v.as_str(), "on" | "1" | "true" | "yes") {
        return Tri::On;
    }
    if v == "ab" {
        return Tri::Ab;
    }
    Tri::Off
}

/// 对应 TS 的 `flip = (flip + 1) % 2; return flip === 1`（**先 a 后 b**）。
fn flip_a(counter: &AtomicUsize) -> bool {
    counter.fetch_add(1, Ordering::Relaxed).is_multiple_of(2)
}

fn arm_of(mode: Tri, counter: &AtomicUsize) -> Arm {
    match mode {
        Tri::On => Arm::On,
        Tri::Off => Arm::Off,
        Tri::Ab if flip_a(counter) => Arm::A,
        Tri::Ab => Arm::B,
    }
}

static KIMI_AB_FLIP: AtomicUsize = AtomicUsize::new(0);
static RETRY_FLIP: AtomicUsize = AtomicUsize::new(0);
static REPAIR_FLIP: AtomicUsize = AtomicUsize::new(0);

/// `POLYMAS_KIMI_NATIVE_HISTORY`：off（缺省）/ on / ab。
pub fn kimi_native_history_mode_of(env: &dyn Env) -> Tri {
    tri_of(env, ENV_KIMI_NATIVE_HISTORY)
}

pub fn kimi_native_history_mode(env: &dyn Env) -> Tri {
    kimi_native_history_mode_of(env)
}

/// 本次请求走哪条臂：off / on / a（原生历史）/ b（legacy）。
pub fn kimi_native_history_arm(env: &dyn Env) -> Arm {
    let m = kimi_native_history_mode_of(env);
    arm_of(m, &KIMI_AB_FLIP)
}

/// `POLYMAS_KIMI_XTML_TEACH`：缺省 off。
pub fn kimi_xtml_teach_on(env: &dyn Env) -> bool {
    tri_of(env, ENV_KIMI_XTML_TEACH) == Tri::On
}

/// `POLYMAS_BROKEN_RETRY`：off（缺省）/ on / ab。
pub fn broken_retry_mode_of(env: &dyn Env) -> Tri {
    tri_of(env, ENV_BROKEN_RETRY)
}

pub fn broken_retry_mode(env: &dyn Env) -> Tri {
    broken_retry_mode_of(env)
}

/// 本次请求走哪条臂：off / on / a（开）/ b（关）。
pub fn broken_retry_arm(env: &dyn Env) -> Arm {
    let m = broken_retry_mode_of(env);
    arm_of(m, &RETRY_FLIP)
}

/// `POLYMAS_PROTO_REPAIR`：off（缺省）/ on / ab。
pub fn proto_repair_mode_of(env: &dyn Env) -> Tri {
    tri_of(env, ENV_PROTO_REPAIR)
}

pub fn proto_repair_arm(env: &dyn Env) -> Arm {
    let m = proto_repair_mode_of(env);
    arm_of(m, &REPAIR_FLIP)
}

/// 第一轮耗时超过它就不重发（毫秒）；0 = 不限。缺省 300000。
///
/// ⚠️ TS 用的是 **JS 的 `.trim()`**（`String(raw).trim()`），不是 Python 的 strip：
/// BOM 会被削掉、NEL 不会。用 `config::js_trim`。
pub fn retry_max_first_ms(env: &dyn Env) -> i64 {
    let raw_v = env.get(ENV_RETRY_MAX_FIRST_MS).unwrap_or_default();
    let s = js_trim(&raw_v);
    if s.is_empty() {
        return 300_000;
    }
    py_int(s).unwrap_or(300_000)
}
