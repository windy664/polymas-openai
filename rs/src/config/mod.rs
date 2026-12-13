//! config —— 69 个 `POLYMAS_*` 的唯一读取点（波次 1）。
//!
//! ## 为什么要有这一层
//! TS 侧这 69 个变量散在 11 个文件、83 处引用里，**同一个名字的解析口径并不统一**
//! （有的按 Python `os.environ.get(K, D)`，空串就是空串；有的 `rawEnv() or ""`，
//! 空串算缺省；还有 strip 后**不 lower** 的大小写敏感开关）。
//! 若照搬「到处读环境变量」到 Rust，这层债会原样搬过来 ⇒ 这里收成一张表：
//! **名字 → 取值口径 → 缺省值 → 备注**，读取只有一个入口。
//!
//! ## 两条硬规矩
//! 1. **每次调用都读 env**，不许塞进 `OnceLock`/`Lazy`：Python 版是请求期读的，
//!    缓存会让「同进程改 env 生效」这个语义消失（文档 `8 已写明）。
//! 2. **缺省值一个都不许改**：表里的值逐条来自 TS 的读取点；改动必须先有实测。
//!
//! 清单来源：`tools/fixtures/env_inventory.json`（69 变量 / 83 处引用，机械扫描）。
//! 判据：本文件 `table_matches_inventory` 与它逐条对账（名字＋读法），
//! 另有行为用例钉住「空串算缺省 vs 空串就是空串」这类最容易写错的语义。

use std::collections::BTreeMap;

// ── 取值口径 ────────────────────────────────────────────────────────────

/// 一个变量的**取值口径**（不是「类型」：`IntLoose` 与 `IntStrict` 都是整数，
/// 但空串的处理完全相反，混用就是静默行为漂移）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnvKind {
    /// `env[name] ?? ""`，空串照用（TS `switches.ts` 的 `rawEnv`）
    Raw,
    /// Python `os.environ.get(K, D)`：**设成空串就是空串**，不是缺省
    Str,
    /// `strip().lower() in ("1","on","true","yes")`
    Truthy,
    /// `strip() in ("1","true","yes","on")` —— **不 lower**（`POLYMAS_DESC_COMPRESS`："ON" 不算开）
    TruthyCs,
    /// `strip().lower(值 or 缺省) not in ("0","off","false","no")` —— 缺省开
    NotFalsy,
    /// 空串 ⇒ 缺省；非空 ⇒ Python `int()`
    IntLoose,
    /// Python `int(值 or 缺省)`：**空串 ⇒ 报错**（`POLYMAS_TIMEOUT=""` 在 TS 里是构造期抛）
    IntStrict,
    /// 同 `IntLoose`，但 `float()`
    FloatLoose,
    /// 先看 raw 是否为空：非空按 truthy，空则由调用方兜底（`POLYMAS_TOOL_SCHEMA_RAW`）
    RawThenTruthy,
    /// 调用点自己按 `env[name]` 判（三态开关 / 数值自定义解析），表里只登记名字
    Direct,
    /// 只登记成常量名，由别处按常量名读（8 个，见 `EnvSpec.note`）
    Decl,
}

/// 表里的一行。
pub struct EnvSpec {
    pub name: &'static str,
    pub kind: EnvKind,
    /// 缺省值按**字符串**存（Python 的缺省也是字符串），数值在取值时再解析
    /// ⇒ "60000" 与 60000 不会因为类型转换产生差异。
    pub default: Option<&'static str>,
    /// 一句话说清它管什么；`Decl` 额外说明「谁按常量名读它」。
    pub note: &'static str,
}

/// sidecar 连接缺省值（TS `src/upstream/consts.ts`，逐字对齐）。
pub const DEFAULT_SIDECAR_SSH: &str = "sidecar@192.0.2.10";
pub const DEFAULT_SIDECAR_CONTAINER: &str = "ru41-sidecar";

/// 69 个变量的表（顺序按字母，方便与清单对账）。
///
/// ⚠️ `Direct`/`Decl` 没有缺省值：它们要么在调用点自定义解析（三态 on/ab、`||` 兜底），
/// 要么只是个名字常量。**不要**为了「表完整」给它们编一个缺省值。
pub const ENV_TABLE: &[EnvSpec] = &[
    EnvSpec {
        name: "POLYMAS_ADDR",
        kind: EnvKind::Str,
        default: Some("127.0.0.1:8080"),
        note: "监听地址；⚠️ main.ts 另有一处 || 兜底到影子端口，缺省不同",
    },
    EnvSpec {
        name: "POLYMAS_AGENT_EXTRA_PROMPT",
        kind: EnvKind::Raw,
        default: None,
        note: "追加提示词（调用点 strip）",
    },
    EnvSpec {
        name: "POLYMAS_AGENT_LANE_MODEL",
        kind: EnvKind::Direct,
        default: None,
        note: "agent 泳道模型（三态）",
    },
    EnvSpec {
        name: "POLYMAS_AGENT_SOFT_PROTOCOL",
        kind: EnvKind::Truthy,
        default: None,
        note: "软协议",
    },
    EnvSpec {
        name: "POLYMAS_AGENT_TOOL_HINT",
        kind: EnvKind::NotFalsy,
        default: Some("1"),
        note: "「你没有工具」提示段（缺省开）",
    },
    EnvSpec {
        name: "POLYMAS_ALLOW_PROD_PORT",
        kind: EnvKind::Direct,
        default: None,
        note: "=1 才允许绑生产端口",
    },
    EnvSpec {
        name: "POLYMAS_API_KEY",
        kind: EnvKind::Str,
        default: Some(""),
        note: "网关自己的 api key（空 ⇒ None）",
    },
    EnvSpec {
        name: "POLYMAS_AUTO_SPEED",
        kind: EnvKind::Direct,
        default: None,
        note: "速度统计自适应",
    },
    EnvSpec {
        name: "POLYMAS_BROKEN_RETRY",
        kind: EnvKind::Direct,
        default: None,
        note: "答复不可用重发（off/on/ab）",
    },
    EnvSpec {
        name: "POLYMAS_CAS_TOKEN",
        kind: EnvKind::Str,
        default: Some(""),
        note: "CAS 凭证",
    },
    EnvSpec {
        name: "POLYMAS_CLEAN_TIME",
        kind: EnvKind::Direct,
        default: None,
        note: "空闲清历史时给上游打 cleanTime",
    },
    EnvSpec {
        name: "POLYMAS_COMPACT_LITE",
        kind: EnvKind::IntLoose,
        default: Some("0"),
        note: ">0 才算开",
    },
    EnvSpec {
        name: "POLYMAS_CONTEXT_HEAD_RATIO",
        kind: EnvKind::FloatLoose,
        default: Some("0.4"),
        note: "上下文头占比",
    },
    EnvSpec {
        name: "POLYMAS_COOKIE",
        kind: EnvKind::Str,
        default: Some(""),
        note: "凭证（调用点 strip）",
    },
    EnvSpec {
        name: "POLYMAS_COOKIE_FILE",
        kind: EnvKind::Str,
        default: None,
        note: "cookie jar 路径；缺省见 cookie_file()",
    },
    EnvSpec {
        name: "POLYMAS_COURSE",
        kind: EnvKind::Direct,
        default: None,
        note: "指定课程",
    },
    EnvSpec {
        name: "POLYMAS_DESC_BUDGET",
        kind: EnvKind::IntLoose,
        default: Some("4600"),
        note: "描述预算，调用点再 max(200, v)",
    },
    EnvSpec {
        name: "POLYMAS_DESC_COMPRESS",
        kind: EnvKind::TruthyCs,
        default: None,
        note: "⚠️ 不 lower：\"ON\" 不算开",
    },
    EnvSpec {
        name: "POLYMAS_DESC_KEEP_TRIGGER",
        kind: EnvKind::Truthy,
        default: None,
        note: "压缩后补回触发句",
    },
    EnvSpec {
        name: "POLYMAS_DUMP_FILE",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 DUMP_PATH_ENV，由 log/dump.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_DUMP_MAX_BYTES",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 DUMP_MAX_ENV，由 log/dump.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_DUMP_RESPONSE",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 DUMP_ENV，由 log/dump.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_FORWARD_SYSTEM",
        kind: EnvKind::Direct,
        default: None,
        note: "是否转发客户端 system",
    },
    EnvSpec {
        name: "POLYMAS_HEARTBEAT",
        kind: EnvKind::IntLoose,
        default: Some("0"),
        note: "心跳间隔毫秒（0=关）",
    },
    EnvSpec {
        name: "POLYMAS_HIST_CALL_ARGS_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("0"),
        note: "历史 tool_calls 参数保留字数（0=原样）",
    },
    EnvSpec {
        name: "POLYMAS_HIST_TOOL_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("0"),
        note: "历史工具结果保留字数（0=不截断）",
    },
    EnvSpec {
        name: "POLYMAS_IDLE_RESET_MINUTES",
        kind: EnvKind::Direct,
        default: None,
        note: "空闲多久清历史",
    },
    EnvSpec {
        name: "POLYMAS_INJECT_ENV",
        kind: EnvKind::Direct,
        default: None,
        note: "入站注入 env 段",
    },
    EnvSpec {
        name: "POLYMAS_KG_TIMEOUT",
        kind: EnvKind::IntStrict,
        default: Some("600"),
        note: "图谱课超时（⚠️ 空串 ⇒ 报错）",
    },
    EnvSpec {
        name: "POLYMAS_KIMI_NATIVE_HISTORY",
        kind: EnvKind::Direct,
        default: None,
        note: "kimi 原生历史（off/on/ab）",
    },
    EnvSpec {
        name: "POLYMAS_KIMI_XTML_TEACH",
        kind: EnvKind::Direct,
        default: None,
        note: "kimi 输出侧教 XTML",
    },
    EnvSpec {
        name: "POLYMAS_LOG_CONTENT",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 CONTENT_ENV，由 log/paths.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_LOG_FILE",
        kind: EnvKind::Direct,
        default: None,
        note: "出站日志路径（常量名 PATH_ENV + main.ts 直读）",
    },
    EnvSpec {
        name: "POLYMAS_MAX_CONTEXT_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("200000"),
        note: "上下文上限",
    },
    EnvSpec {
        name: "POLYMAS_MAX_DESC_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("80"),
        note: "单个工具描述上限",
    },
    EnvSpec {
        name: "POLYMAS_MAX_PARAMS_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("400"),
        note: "参数 schema 上限",
    },
    EnvSpec {
        name: "POLYMAS_MAX_REASONING_CHARS",
        kind: EnvKind::Direct,
        default: None,
        note: "思考链回滚开关（缺省不截断）",
    },
    EnvSpec {
        name: "POLYMAS_MODEL",
        kind: EnvKind::Str,
        default: Some("polymas"),
        note: "对外模型名",
    },
    EnvSpec {
        name: "POLYMAS_PLAIN_FINAL",
        kind: EnvKind::Truthy,
        default: None,
        note: "终止轮纯文本",
    },
    EnvSpec {
        name: "POLYMAS_PLAN_ASK_HINT",
        kind: EnvKind::Truthy,
        default: None,
        note: "plan 提问提示",
    },
    EnvSpec {
        name: "POLYMAS_PROTO_REPAIR",
        kind: EnvKind::Direct,
        default: None,
        note: "协议自我修复（off/on/ab）",
    },
    EnvSpec {
        name: "POLYMAS_QUEST_REAL_USER",
        kind: EnvKind::Truthy,
        default: None,
        note: "question 用真实用户",
    },
    EnvSpec {
        name: "POLYMAS_REQLOG_FILE",
        kind: EnvKind::Direct,
        default: None,
        note: "入站日志路径（常量名 IN_PATH_ENV + main.ts 直读）",
    },
    EnvSpec {
        name: "POLYMAS_REQLOG_FULL",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 FULL_ENV，由 log/paths.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_RETRY_MAX_FIRST_MS",
        kind: EnvKind::Direct,
        default: None,
        note: "首轮超过它就不重发（缺省 300000，调用点自定义解析）",
    },
    EnvSpec {
        name: "POLYMAS_SCHOOL_ID",
        kind: EnvKind::Str,
        default: Some(""),
        note: "学校 id（调用点 strip）",
    },
    EnvSpec {
        name: "POLYMAS_SIDECAR_CONTAINER",
        kind: EnvKind::Str,
        default: Some(DEFAULT_SIDECAR_CONTAINER),
        note: "sidecar 容器名",
    },
    EnvSpec {
        name: "POLYMAS_SIDECAR_SSH",
        kind: EnvKind::Str,
        default: Some(DEFAULT_SIDECAR_SSH),
        note: "sidecar ssh 目标",
    },
    EnvSpec {
        name: "POLYMAS_SPEED_FILE",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 PATH_ENV，由 catalog/speed.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_STREAM_EMPTY_GUARD",
        kind: EnvKind::Direct,
        default: None,
        note: "流式空答复守卫",
    },
    EnvSpec {
        name: "POLYMAS_SYSTEM_PROMPT",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 SYSTEM_PROMPT_ENV，由 upstream/consts.ts 导出",
    },
    EnvSpec {
        name: "POLYMAS_TIER_FILE",
        kind: EnvKind::Decl,
        default: None,
        note: "常量名 TIER_FILE_ENV，由 catalog/catalog.ts 按名读",
    },
    EnvSpec {
        name: "POLYMAS_TIMEOUT",
        kind: EnvKind::IntStrict,
        default: Some("120"),
        note: "socket 读超时秒（⚠️ 空串 ⇒ 报错）",
    },
    EnvSpec {
        name: "POLYMAS_TIMEOUT_LONG",
        kind: EnvKind::IntStrict,
        default: Some("600"),
        note: "长档读超时",
    },
    EnvSpec {
        name: "POLYMAS_TIMEOUT_LONG_CHARS",
        kind: EnvKind::IntStrict,
        default: Some("60000"),
        note: "进长档的字数阈值（>= 才切）",
    },
    EnvSpec {
        name: "POLYMAS_TOKEN",
        kind: EnvKind::Str,
        default: Some(""),
        note: "凭证（调用点 strip）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_BLOCK_AT",
        kind: EnvKind::Raw,
        default: None,
        note: "工具块位置（调用点比 \"head\"）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_EXAMPLE_FAKE",
        kind: EnvKind::Truthy,
        default: None,
        note: "教学示例用假工具",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_FENCE",
        kind: EnvKind::Truthy,
        default: None,
        note: "tool_json 围栏",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_ORDER",
        kind: EnvKind::Raw,
        default: None,
        note: "工具顺序（调用点比 \"head\"）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_PROTO_FENCE",
        kind: EnvKind::Truthy,
        default: None,
        note: "围栏协议（openclaw 风格）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_RESULT_CHARS",
        kind: EnvKind::IntLoose,
        default: Some("0"),
        note: "上一步工具返回保留字数（0=原样）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_SCAFFOLD",
        kind: EnvKind::NotFalsy,
        default: Some("1"),
        note: "「你没有工具」段（缺省开）",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_SCHEMA_RAW",
        kind: EnvKind::RawThenTruthy,
        default: None,
        note: "schema 原样进 prompt；空则由 DESC_COMPRESS 取反兜底",
    },
    EnvSpec {
        name: "POLYMAS_TOOL_WORDING",
        kind: EnvKind::Raw,
        default: None,
        note: "工具措辞（调用点比 \"plain\"）",
    },
    EnvSpec {
        name: "POLYMAS_TRACE_DIR",
        kind: EnvKind::Str,
        default: Some(""),
        note: "入站留证目录（空 ⇒ 不写）",
    },
    EnvSpec {
        name: "POLYMAS_TRACE_MAX_BYTES",
        kind: EnvKind::Direct,
        default: None,
        note: "trace 单文件上限",
    },
    EnvSpec {
        name: "POLYMAS_USER_NID",
        kind: EnvKind::Str,
        default: Some(""),
        note: "用户 nid",
    },
    EnvSpec {
        name: "POLYMAS_ZHSUID",
        kind: EnvKind::Str,
        default: Some(""),
        note: "用户 id",
    },
];

/// 按名字查表；查不到就是**编程错误**（在读点写了未登记的变量），必须响亮失败。
pub fn spec(name: &str) -> &'static EnvSpec {
    ENV_TABLE
        .iter()
        .find(|s| s.name == name)
        .unwrap_or_else(|| panic!("config: 未登记的 env 变量 {name}（先加进 ENV_TABLE）"))
}

// ── env 来源 ────────────────────────────────────────────────────────────

/// 环境变量来源。**每次取值都走一次 `get`**（不许在别处缓存）。
pub trait Env {
    fn get(&self, name: &str) -> Option<String>;
}

/// 真实进程环境。
pub struct ProcessEnv;

impl Env for ProcessEnv {
    fn get(&self, name: &str) -> Option<String> {
        std::env::var(name).ok()
    }
}

/// 测试用：固定表。
#[derive(Default, Clone)]
pub struct MapEnv {
    vars: BTreeMap<String, String>,
}

impl MapEnv {
    pub fn new() -> Self {
        Self::default()
    }

    /// 链式构造：`MapEnv::new().with("POLYMAS_MODEL", "x")`
    pub fn with(mut self, name: &str, value: &str) -> Self {
        self.vars.insert(name.to_owned(), value.to_owned());
        self
    }
}

impl Env for MapEnv {
    fn get(&self, name: &str) -> Option<String> {
        self.vars.get(name).cloned()
    }
}

// ── Python 语义小工具（与 TS `src/prompt/pystr.ts` 逐条对齐）─────────────

/// Python `str.strip()` 认的空白：Rust 的 `char::is_whitespace` 覆盖了
/// `\t\n\v\f\r\u{85}\u{a0}\u{1680}\u{2000}..\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}`，
/// 但**不含** `\x1c`..`\x1f`（Python 认为它们是空白）⇒ 这里补上。
fn is_py_ws(c: char) -> bool {
    matches!(c, '\u{1c}'..='\u{1f}') || c.is_whitespace()
}

pub fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_ws)
}

pub fn py_lower(s: &str) -> String {
    s.to_lowercase()
}

/// ECMAScript 的 `String.prototype.trim()` 认的空白（WhiteSpace + LineTerminator）。
///
/// ⚠️ 与 Python 的 `str.strip()` **差两个字符**，且方向相反：
///   · `U+0085`（NEL）：Python 认空白，**JS 不认**
///   · `U+FEFF`（BOM）：JS 认空白，**Python 不认**
///
/// ⇒ 凡是 TS 侧写的是 `.trim()`（而不是 `pyStrip`）的地方，必须用这个。
/// 目前有两处：`server/idle.rs` 的 `POLYMAS_IDLE_RESET_MINUTES`、
/// `prompt/switches.rs` 的 `POLYMAS_RETRY_MAX_FIRST_MS`。
pub fn is_js_ws(c: char) -> bool {
    matches!(
        c,
        '\u{0009}'
            | '\u{000a}'
            | '\u{000b}'
            | '\u{000c}'
            | '\u{000d}'
            | '\u{0020}'
            | '\u{00a0}'
            | '\u{1680}'
            | '\u{2000}'
            ..='\u{200a}'
                | '\u{2028}'
                | '\u{2029}'
                | '\u{202f}'
                | '\u{205f}'
                | '\u{3000}'
                | '\u{feff}'
    )
}

/// JS 的 `.trim()`：只削「JS 认的」空白。
pub fn js_trim(s: &str) -> &str {
    s.trim_matches(is_js_ws)
}

/// Python `int(s)`：允许首尾空白、正负号、数字间下划线；**只认 ASCII 数字**。
/// ⚠️ 与 TS `pyIntStrict` 一致（TS 也不认全角/阿拉伯数字）。
///
/// 层序结论（§6.2）：`config` 与 `protocol` 的「允许依赖」都是「无」⇒ 谁也引用不了谁，
/// 所以本函数与 `protocol::pystr::py_int_strict` 是**两份独立实现**，故意不合并。
/// 语义差别只有返回类型：本函数给 `i64`；`py_int_strict` 给 `f64`，复现 JS `Number(t)`。
pub fn py_int(s: &str) -> Result<i64, ConfigError> {
    let t = py_strip(s);
    let mut chars = t.chars().peekable();
    let mut sign = 1i64;
    if let Some(c) = chars.peek() {
        match c {
            '+' => {
                chars.next();
            }
            '-' => {
                sign = -1;
                chars.next();
            }
            _ => {}
        }
    }
    let mut digits = String::new();
    for c in chars {
        if c == '_' {
            continue;
        }
        if !c.is_ascii_digit() {
            return Err(ConfigError::NotAnInt(s.to_owned()));
        }
        digits.push(c);
    }
    if digits.is_empty() {
        return Err(ConfigError::NotAnInt(s.to_owned()));
    }
    digits
        .parse::<i64>()
        .map(|v| v * sign)
        .map_err(|_| ConfigError::NotAnInt(s.to_owned()))
}

/// Python 的真值开关集合（`(v or "").strip().lower() in ("1","on","true","yes")`）。
fn truthy_set(v: &str) -> bool {
    matches!(v, "1" | "on" | "true" | "yes")
}

/// `strip().lower(值 or 缺省) not in ("0","off","false","no")`
fn not_falsy_set(v: &str) -> bool {
    !matches!(v, "0" | "off" | "false" | "no")
}

// ── 错误 ────────────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConfigError {
    /// 值不是 Python 能 `int()` 的东西
    NotAnInt(String),
    /// 值不是 Python 能 `float()` 的东西
    NotAFloat(String),
}

impl std::fmt::Display for ConfigError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::NotAnInt(v) => write!(f, "invalid literal for int(): {v:?}"),
            Self::NotAFloat(v) => write!(f, "could not convert string to float: {v:?}"),
        }
    }
}

impl std::error::Error for ConfigError {}

// ── 取值入口（表驱动的唯一读法）──────────────────────────────────────────

fn expect_kind(name: &str, want: EnvKind) {
    let s = spec(name);
    assert_eq!(
        s.kind, want,
        "config: {name} 的取值口径是 {:?}，却按 {want:?} 取（会静默改行为）",
        s.kind
    );
}

/// `env[name] ?? ""`（TS `rawEnv`）
pub fn raw(env: &dyn Env, name: &str) -> String {
    expect_kind(name, EnvKind::Raw);
    raw_no_check(env, name)
}

/// Python `os.environ.get(K, D)`（**空串就是空串**）
pub fn text(env: &dyn Env, name: &str) -> String {
    expect_kind(name, EnvKind::Str);
    match env.get(name) {
        Some(v) => v,
        None => spec(name).default.unwrap_or_default().to_owned(),
    }
}

/// `strip().lower() in ("1","on","true","yes")`
pub fn truthy(env: &dyn Env, name: &str) -> bool {
    expect_kind(name, EnvKind::Truthy);
    truthy_set(&py_lower(py_strip(&raw_no_check(env, name))))
}

/// `strip() in ("1","true","yes","on")` —— 不 lower
pub fn truthy_cs(env: &dyn Env, name: &str) -> bool {
    expect_kind(name, EnvKind::TruthyCs);
    truthy_set(py_strip(&raw_no_check(env, name)))
}

/// `strip().lower(值 or 缺省) not in ("0","off","false","no")`
pub fn not_falsy(env: &dyn Env, name: &str) -> bool {
    expect_kind(name, EnvKind::NotFalsy);
    let dflt = spec(name).default.unwrap_or_default();
    let v = env.get(name).unwrap_or_default();
    let v = if v.is_empty() { dflt.to_owned() } else { v };
    not_falsy_set(&py_lower(py_strip(&v)))
}

/// 空串 ⇒ 缺省；非空 ⇒ Python `int()`
pub fn int_loose(env: &dyn Env, name: &str) -> Result<i64, ConfigError> {
    expect_kind(name, EnvKind::IntLoose);
    let v = env.get(name).unwrap_or_default();
    if v.is_empty() {
        return Ok(spec(name)
            .default
            .unwrap_or("0")
            .parse::<i64>()
            .expect("表里的整数缺省值必须能解析"));
    }
    py_int(&v)
}

/// Python `int(值 or 缺省)`：**空串 ⇒ 报错**
pub fn int_strict(env: &dyn Env, name: &str) -> Result<i64, ConfigError> {
    expect_kind(name, EnvKind::IntStrict);
    let v = env
        .get(name)
        .unwrap_or_else(|| spec(name).default.unwrap_or("").to_owned());
    py_int(&v)
}

/// 空串 ⇒ 缺省；非空 ⇒ Python `float()`
pub fn float_loose(env: &dyn Env, name: &str) -> Result<f64, ConfigError> {
    expect_kind(name, EnvKind::FloatLoose);
    let v = env.get(name).unwrap_or_default();
    if v.is_empty() {
        return Ok(spec(name)
            .default
            .unwrap_or("0")
            .parse::<f64>()
            .expect("表里的浮点缺省值必须能解析"));
    }
    py_float(&v)
}

/// 先判空：非空按 truthy；空 ⇒ `None`（由调用方兜底）。
pub fn raw_then_truthy(env: &dyn Env, name: &str) -> Option<bool> {
    expect_kind(name, EnvKind::RawThenTruthy);
    let v = env.get(name)?;
    if v.is_empty() {
        return None;
    }
    Some(truthy_set(&py_lower(py_strip(&v))))
}

/// `raw` 的内部版本：不做口径断言（给 truthy/truthy_cs 复用）。
fn raw_no_check(env: &dyn Env, name: &str) -> String {
    env.get(name).unwrap_or_default()
}

/// Python `float(s)`（够用版）：允许首尾空白、下划线、`inf`/`nan` 族。
///
/// 层序结论（§6.2）：与 `protocol::pystr::py_float_strict` 是**两份独立实现**，
/// 理由同 `py_int` —— `config` 与 `protocol` 互不依赖，合并必然改动层序。
pub fn py_float(s: &str) -> Result<f64, ConfigError> {
    let t = py_strip(s).replace('_', "");
    let low = t.to_lowercase();
    match low.as_str() {
        "inf" | "+inf" | "infinity" | "+infinity" => return Ok(f64::INFINITY),
        "-inf" | "-infinity" => return Ok(f64::NEG_INFINITY),
        "nan" | "+nan" | "-nan" => return Ok(f64::NAN),
        _ => {}
    }
    t.parse::<f64>()
        .map_err(|_| ConfigError::NotAFloat(s.to_owned()))
}

/// `POLYMAS_COOKIE_FILE` 的缺省：`$HOME/.local/share/polymas-openai/cookies.json`
/// （TS 用 `process.env.HOME || os.homedir()`；Rust 侧没有 passwd 查询，
///  HOME 缺失时退回 `$USER` 的 `/home/<user>`，再不行才用空串前缀 —— 三种情况都要能看出来）。
pub fn cookie_file(env: &dyn Env) -> String {
    if let Some(v) = env.get("POLYMAS_COOKIE_FILE") {
        return v;
    }
    let home = env
        .get("HOME")
        .filter(|h| !h.is_empty())
        .or_else(|| {
            env.get("USER")
                .filter(|u| !u.is_empty())
                .map(|u| format!("/home/{u}"))
        })
        .unwrap_or_default();
    format!("{home}/.local/share/polymas-openai/cookies.json")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// 清单（TS 侧机械扫描产物）：`../tools/fixtures/env_inventory.json`
    const INVENTORY: &str = "../tools/fixtures/env_inventory.json";

    fn inventory() -> Value {
        let raw = std::fs::read_to_string(INVENTORY).unwrap_or_else(|e| {
            panic!("读不到 {INVENTORY}：{e}（跑 python3 tools/gen_env_inventory.py）")
        });
        serde_json::from_str(&raw).expect("清单不是合法 JSON")
    }

    /// 清单的「读法」→ 表的「取值口径」。
    ///
    /// ⭐ 这两者**不是一回事**：清单记的是「调了哪个 helper」，表记的是「语义」。
    /// 下面每一条 override 都是人工判定过的（helper 名看不出语义的那几个），
    /// 没有 override 的多读法变量会**直接报错** ⇒ 新增变量必须有人做决定。
    fn expected_kind(name: &str, kinds: &[String]) -> EnvKind {
        let overrides: &[(&str, EnvKind)] = &[
            ("POLYMAS_ADDR", EnvKind::Str),
            ("POLYMAS_TOOL_SCHEMA_RAW", EnvKind::RawThenTruthy),
            ("POLYMAS_DESC_COMPRESS", EnvKind::TruthyCs),
            ("POLYMAS_AGENT_SOFT_PROTOCOL", EnvKind::Truthy),
            ("POLYMAS_LOG_FILE", EnvKind::Direct),
            ("POLYMAS_REQLOG_FILE", EnvKind::Direct),
            // 这几个在 TS 里是 `rawEnv() ? int(...) : 缺省`，清单只记到 `raw`
            ("POLYMAS_MAX_CONTEXT_CHARS", EnvKind::IntLoose),
            ("POLYMAS_MAX_DESC_CHARS", EnvKind::IntLoose),
            ("POLYMAS_MAX_PARAMS_CHARS", EnvKind::IntLoose),
            ("POLYMAS_HIST_TOOL_CHARS", EnvKind::IntLoose),
            ("POLYMAS_HIST_CALL_ARGS_CHARS", EnvKind::IntLoose),
            ("POLYMAS_TOOL_RESULT_CHARS", EnvKind::IntLoose),
            ("POLYMAS_DESC_BUDGET", EnvKind::IntLoose),
            ("POLYMAS_CONTEXT_HEAD_RATIO", EnvKind::FloatLoose),
        ];
        if let Some((_, k)) = overrides.iter().find(|(n, _)| *n == name) {
            return *k;
        }
        let mut it = kinds.iter().filter(|k| k.as_str() != "registry");
        let first = it
            .next()
            .unwrap_or_else(|| panic!("{name} 在清单里没有读法"));
        assert!(
            it.next().is_none(),
            "{name} 有多个读法 {kinds:?} 却没有 override —— 先判断它到底按哪种口径取值"
        );
        match first.as_str() {
            "direct" => EnvKind::Direct,
            "raw" => EnvKind::Raw,
            "str" => EnvKind::Str,
            "truthy" => EnvKind::Truthy,
            "notfalsy" => EnvKind::NotFalsy,
            "int" => EnvKind::IntLoose,
            "int-strict" => EnvKind::IntStrict,
            "decl" => EnvKind::Decl,
            other => panic!("{name} 的读法 {other} 没映射"),
        }
    }

    /// 表 ↔ 清单逐条对账：名字集合必须完全相等（69 个），口径必须一致。
    #[test]
    fn table_matches_inventory() {
        let inv = inventory();
        let vars = inv["vars"].as_array().expect("清单缺 vars");
        assert_eq!(vars.len(), 69, "清单变量数变了（69 是硬编码期望）");

        let mut expected = BTreeMap::new();
        for v in vars {
            let name = v["name"].as_str().unwrap().to_owned();
            let kinds: Vec<String> = v["kinds"]
                .as_array()
                .unwrap()
                .iter()
                .map(|k| k.as_str().unwrap().to_owned())
                .collect();
            let kind = expected_kind(&name, &kinds);
            assert!(expected.insert(name.clone(), kind).is_none(), "{name} 重复");
        }

        let actual: BTreeMap<String, EnvKind> = ENV_TABLE
            .iter()
            .map(|s| (s.name.to_owned(), s.kind))
            .collect();

        let missing: Vec<&String> = expected
            .keys()
            .filter(|k| !actual.contains_key(*k))
            .collect();
        let extra: Vec<&String> = actual
            .keys()
            .filter(|k| !expected.contains_key(*k))
            .collect();
        assert!(missing.is_empty(), "表里少了：{missing:?}");
        assert!(
            extra.is_empty(),
            "表里多了（清单里没有这个变量）：{extra:?}"
        );

        for (name, want) in &expected {
            let got = actual[name];
            assert_eq!(got, *want, "{name} 的取值口径不一致");
        }
    }

    /// 11 种口径都真的用到了（否则枚举里就有死分支没人验）。
    #[test]
    fn every_kind_is_used() {
        let used: Vec<EnvKind> = ENV_TABLE.iter().map(|s| s.kind).collect();
        for k in [
            EnvKind::Raw,
            EnvKind::Str,
            EnvKind::Truthy,
            EnvKind::TruthyCs,
            EnvKind::NotFalsy,
            EnvKind::IntLoose,
            EnvKind::IntStrict,
            EnvKind::FloatLoose,
            EnvKind::RawThenTruthy,
            EnvKind::Direct,
            EnvKind::Decl,
        ] {
            assert!(used.contains(&k), "口径 {k:?} 在表里没有对应变量");
        }
    }

    #[test]
    fn table_has_no_duplicates() {
        let mut names: Vec<&str> = ENV_TABLE.iter().map(|s| s.name).collect();
        let n = names.len();
        names.sort_unstable();
        names.dedup();
        assert_eq!(names.len(), n, "表里有重复的变量名");
        assert_eq!(n, 69, "表里应正好 69 个变量");
    }

    // ── 行为：最容易写错的几处语义 ──────────────────────────────────────

    /// ⭐ 「空串算缺省」与「空串就是空串」是两套口径，混用就是静默行为漂移。
    #[test]
    fn empty_string_semantics() {
        // IntLoose：空串 ⇒ 缺省 80
        assert_eq!(int_loose(&MapEnv::new(), "POLYMAS_MAX_DESC_CHARS"), Ok(80));
        assert_eq!(
            int_loose(
                &MapEnv::new().with("POLYMAS_MAX_DESC_CHARS", ""),
                "POLYMAS_MAX_DESC_CHARS"
            ),
            Ok(80)
        );
        assert_eq!(
            int_loose(
                &MapEnv::new().with("POLYMAS_MAX_DESC_CHARS", "0"),
                "POLYMAS_MAX_DESC_CHARS"
            ),
            Ok(0),
            "0 是显式值，不是缺省"
        );

        // Str：空串就是空串（Python os.environ.get 语义）
        assert_eq!(text(&MapEnv::new(), "POLYMAS_MODEL"), "polymas");
        assert_eq!(
            text(&MapEnv::new().with("POLYMAS_MODEL", ""), "POLYMAS_MODEL"),
            "",
            "设成空串 ⇒ 空串，不许回退到缺省"
        );
        // 且配置层**不**替调用点 strip
        assert_eq!(
            text(
                &MapEnv::new().with("POLYMAS_COOKIE", " x "),
                "POLYMAS_COOKIE"
            ),
            " x "
        );
    }

    /// IntStrict：空串是**错误**（TS 里 Config 构造期抛，不是回退缺省）。
    #[test]
    fn int_strict_rejects_empty() {
        assert_eq!(int_strict(&MapEnv::new(), "POLYMAS_TIMEOUT"), Ok(120));
        assert_eq!(
            int_strict(
                &MapEnv::new().with("POLYMAS_TIMEOUT", ""),
                "POLYMAS_TIMEOUT"
            ),
            Err(ConfigError::NotAnInt(String::new()))
        );
        assert_eq!(
            int_strict(
                &MapEnv::new().with("POLYMAS_TIMEOUT", "abc"),
                "POLYMAS_TIMEOUT"
            ),
            Err(ConfigError::NotAnInt("abc".into()))
        );
        assert_eq!(
            int_strict(
                &MapEnv::new().with("POLYMAS_TIMEOUT", " 120 "),
                "POLYMAS_TIMEOUT"
            ),
            Ok(120)
        );
        assert_eq!(
            int_strict(
                &MapEnv::new().with("POLYMAS_TIMEOUT", "1_20"),
                "POLYMAS_TIMEOUT"
            ),
            Ok(120)
        );
    }

    #[test]
    fn truthy_is_lowercased() {
        for on in ["1", "on", "TRUE", " True ", "yes"] {
            assert!(
                truthy(
                    &MapEnv::new().with("POLYMAS_PLAIN_FINAL", on),
                    "POLYMAS_PLAIN_FINAL"
                ),
                "{on:?} 应算开"
            );
        }
        for off in ["", "0", "off", "no", "onx", "2"] {
            assert!(
                !truthy(
                    &MapEnv::new().with("POLYMAS_PLAIN_FINAL", off),
                    "POLYMAS_PLAIN_FINAL"
                ),
                "{off:?} 应算关"
            );
        }
        assert!(!truthy(&MapEnv::new(), "POLYMAS_PLAIN_FINAL"), "缺省关");
    }

    /// ⭐ 大小写敏感的那个（TS 里 _desc_compress_on 没有 .lower()）。
    #[test]
    fn truthy_cs_is_case_sensitive() {
        let on = |v: &str| {
            truthy_cs(
                &MapEnv::new().with("POLYMAS_DESC_COMPRESS", v),
                "POLYMAS_DESC_COMPRESS",
            )
        };
        assert!(on("on"));
        assert!(on(" true"));
        assert!(!on("ON"), "大写 ON 不算开（TS 就是这么写的）");
        assert!(!on("True"));
        assert!(!on(""));
    }

    #[test]
    fn not_falsy_defaults_to_on() {
        assert!(not_falsy(&MapEnv::new(), "POLYMAS_TOOL_SCAFFOLD"), "缺省开");
        assert!(
            not_falsy(
                &MapEnv::new().with("POLYMAS_TOOL_SCAFFOLD", ""),
                "POLYMAS_TOOL_SCAFFOLD"
            ),
            "空串 ⇒ 用缺省 \"1\" ⇒ 开"
        );
        for off in ["0", "off", "OFF", "false", "no"] {
            assert!(
                !not_falsy(
                    &MapEnv::new().with("POLYMAS_TOOL_SCAFFOLD", off),
                    "POLYMAS_TOOL_SCAFFOLD"
                ),
                "{off:?} 应算关"
            );
        }
        assert!(not_falsy(
            &MapEnv::new().with("POLYMAS_TOOL_SCAFFOLD", "x"),
            "POLYMAS_TOOL_SCAFFOLD"
        ));
    }

    /// POLYMAS_TOOL_SCHEMA_RAW：空 ⇒ None（交给调用方按 DESC_COMPRESS 取反兜底）。
    #[test]
    fn raw_then_truthy_returns_none_when_empty() {
        assert_eq!(
            raw_then_truthy(&MapEnv::new(), "POLYMAS_TOOL_SCHEMA_RAW"),
            None
        );
        assert_eq!(
            raw_then_truthy(
                &MapEnv::new().with("POLYMAS_TOOL_SCHEMA_RAW", ""),
                "POLYMAS_TOOL_SCHEMA_RAW"
            ),
            None
        );
        assert_eq!(
            raw_then_truthy(
                &MapEnv::new().with("POLYMAS_TOOL_SCHEMA_RAW", "ON"),
                "POLYMAS_TOOL_SCHEMA_RAW"
            ),
            Some(true)
        );
        assert_eq!(
            raw_then_truthy(
                &MapEnv::new().with("POLYMAS_TOOL_SCHEMA_RAW", "off"),
                "POLYMAS_TOOL_SCHEMA_RAW"
            ),
            Some(false)
        );
    }

    #[test]
    fn raw_does_not_strip() {
        assert_eq!(raw(&MapEnv::new(), "POLYMAS_TOOL_ORDER"), "");
        assert_eq!(
            raw(
                &MapEnv::new().with("POLYMAS_TOOL_ORDER", " head "),
                "POLYMAS_TOOL_ORDER"
            ),
            " head ",
            "raw 原样返回，strip 由调用点做"
        );
    }

    /// Python str.strip() 认 \x1c..\x1f 与 \u{a0}，Rust 的 is_whitespace 只覆盖一部分。
    #[test]
    fn py_strip_matches_python() {
        assert_eq!(py_strip("\u{1c} 1 \u{1f}"), "1");
        assert_eq!(py_strip("\u{a0}x\u{3000}"), "x");
        assert_eq!(py_strip("\t\n 42 \r\n"), "42");
        assert_eq!(py_strip("abc"), "abc");
        assert_eq!(py_strip("   "), "");
    }

    /// ⚠️ TS 的 pyIntStrict 是「先删所有下划线再校验」，所以 "12_" 在**生产语义**里合法，
    /// 而 Python 原版 int("12_") 会抛。这里对齐**在跑的那份实现**（TS），并显式记下来。
    #[test]
    fn py_int_matches_running_ts_semantics() {
        assert_eq!(py_int("+42"), Ok(42));
        assert_eq!(py_int("-0"), Ok(0));
        assert_eq!(py_int("007"), Ok(7));
        assert_eq!(py_int("  1_000  "), Ok(1000));
        assert_eq!(py_int(""), Err(ConfigError::NotAnInt(String::new())));
        assert_eq!(py_int("4.2"), Err(ConfigError::NotAnInt("4.2".into())));
        assert_eq!(py_int("0x10"), Err(ConfigError::NotAnInt("0x10".into())));
        assert_eq!(
            py_int("١"),
            Err(ConfigError::NotAnInt("١".into())),
            "只认 ASCII 数字"
        );
    }

    #[test]
    fn float_loose_and_py_float() {
        assert_eq!(
            float_loose(&MapEnv::new(), "POLYMAS_CONTEXT_HEAD_RATIO"),
            Ok(0.4)
        );
        assert_eq!(
            float_loose(
                &MapEnv::new().with("POLYMAS_CONTEXT_HEAD_RATIO", "0.75"),
                "POLYMAS_CONTEXT_HEAD_RATIO"
            ),
            Ok(0.75)
        );
        assert!(py_float("inf").unwrap().is_infinite());
        assert!(py_float("NaN").unwrap().is_nan());
        assert_eq!(py_float("abc"), Err(ConfigError::NotAFloat("abc".into())));
    }

    #[test]
    fn cookie_file_default_expands_home() {
        assert_eq!(
            cookie_file(&MapEnv::new().with("HOME", "/h")),
            "/h/.local/share/polymas-openai/cookies.json"
        );
        assert_eq!(
            cookie_file(&MapEnv::new().with("USER", "u")),
            "/home/u/.local/share/polymas-openai/cookies.json"
        );
        assert_eq!(
            cookie_file(&MapEnv::new().with("POLYMAS_COOKIE_FILE", "/x/y.json")),
            "/x/y.json"
        );
    }

    /// 每次调用都读 env（没有 OnceLock 缓存）：两个 env 源必须给出不同结果。
    #[test]
    fn reads_are_not_cached() {
        let a = MapEnv::new().with("POLYMAS_HEARTBEAT", "10");
        let b = MapEnv::new().with("POLYMAS_HEARTBEAT", "20");
        assert_eq!(int_loose(&a, "POLYMAS_HEARTBEAT"), Ok(10));
        assert_eq!(int_loose(&b, "POLYMAS_HEARTBEAT"), Ok(20));
    }

    /// 口径用错必须**响亮**失败（否则就是把「空串算缺省」静默套到了 str 型变量上）。
    #[test]
    #[should_panic(expected = "取值口径")]
    fn wrong_kind_panics() {
        let _ = truthy(&MapEnv::new(), "POLYMAS_MODEL");
    }
}
