//! 空闲清历史（TS `src/server/idle.ts` 81 行的对应物）。
//!
//! ⭐ 需求（2026-12-07 用户拍板）：网关**空闲 15 分钟**后，下一轮要
//!   ① 不把历史渲染进发给上游的 question（只发最后一条 user）；
//!   ② 同时给上游打 cleanTime（重置上游平台侧会话）。
//!   空闲按**会话指纹**各自计时：课程 + 模型 + 首条 user 消息的哈希
//!   （同一会话跨轮指纹不变；opencode / mcode 两个客户端互不影响）。
//!
//! ⚠️ 网关本身不存对话：历史每轮由客户端带进来 ⇒ 「清历史」只影响**那一轮**发给上游的内容，
//!    客户端自己的历史不受影响。
//! ⚠️ 首次见到的指纹**不清**（没有「上次时间」可判，且网关重启后不该打断进行中的会话）。
//! ⚠️ 开关 `POLYMAS_IDLE_RESET_MINUTES`：缺省 0 = 关，单位分钟。
//! ⚠️ 时间由调用方给（`now_sec`）：本层不读时钟，判据才能冻结时间逐值对拍。

use crate::config::js_trim;
use crate::log::paths::Env;
use crate::server::sha1::sha1_hex16;
use std::collections::HashMap;

/// 开关名（与 TS `env["POLYMAS_IDLE_RESET_MINUTES"]` 同字）
pub const RESET_ENV: &str = "POLYMAS_IDLE_RESET_MINUTES";
/// 会话表超过这么多条才清理
pub const PRUNE_AT: usize = 512;
/// 清理时删掉「超过这么久没见」的键（秒）
pub const PRUNE_OLDER_THAN_SEC: f64 = 86400.0;

// ⚠️ 这里用 `config::js_trim`（不是 Rust 的 `char::is_whitespace()`）：
// 两边空白集差两个字符 —— `U+0085`（NEL）Rust 算、JS 不算；`U+FEFF`（BOM）JS 算、Rust 不算。
// **空白集只许有一份**（`config::is_js_ws`）：`POLYMAS_RETRY_MAX_FIRST_MS` 用的是同一份；
// 复制第二份的话，一边改一边不改，没有任何判据会发现。

/// TS `idleResetMinutesOf()`：缺省 0；非法值一律 0（不许因为写错就乱清历史）。
///
/// ⚠️ 返回 **f64** 而不是整数：TS 是 `Math.trunc(Number(s))`，而
///   `Number("999999999999999999999")` = 1e21 —— 超出 u64 也照样返回。
///   为了「写了个巨大的数」在两侧行为一致，这里保留 f64 语义。
pub fn idle_reset_minutes_of(env: &Env) -> f64 {
    let Some(raw) = env.get(RESET_ENV) else {
        return 0.0;
    };
    let s = js_trim(raw);
    // TS 的 `/^\d+$/`：只认 ASCII 数字（阿拉伯-印度数字不匹配）
    if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
        return 0.0;
    }
    // `Number(s)`：正确舍入的十进制→二进制；超出 f64 范围得 inf（TS 侧 `Number` 同样）
    match s.parse::<f64>() {
        Ok(n) if n.is_finite() && n > 0.0 => n.trunc(),
        _ => 0.0,
    }
}

/// 会话指纹：课程 + 模型 + 首条 user 文本 ⇒ SHA-1 的**前 16 位十六进制**。
///
/// ⚠️ 三段之间插 `\u0000`（TS 逐字如此）：单纯拼接会让
///   ("ab","c") 与 ("a","bc") 撞同一个键 ⇒ 两个不同会话的历史被一起清掉。
/// ⚠️ `None` 当空串（TS 的 `String(course ?? "")`）。
pub fn session_key_of(
    course: Option<&str>,
    model: Option<&str>,
    first_user_text: Option<&str>,
) -> String {
    let mut buf = String::new();
    buf.push_str(course.unwrap_or(""));
    buf.push('\u{0}');
    buf.push_str(model.unwrap_or(""));
    buf.push('\u{0}');
    buf.push_str(first_user_text.unwrap_or(""));
    sha1_hex16(buf.as_bytes())
}

/// 进程内会话表（网关重启即丢 ⇒ 重启后第一轮按「首次」处理，不清历史）。
#[derive(Debug, Default, Clone)]
pub struct IdleStore {
    pub last_seen: HashMap<String, f64>,
}

impl IdleStore {
    pub fn new() -> Self {
        Self::default()
    }
}

/// 一轮的判定结果
#[derive(Debug, Clone, PartialEq)]
pub struct IdleDecision {
    /// 这一轮是否清历史
    pub reset: bool,
    /// 距上次同指纹请求的秒数（首次 = `None`）
    pub gap_sec: Option<f64>,
    pub first_seen: bool,
}

/// 记录一次会话指纹；返回「这是本进程第一次见到它」。
///
/// ⭐ 2026-12-17：`POLYMAS_CLEAN_TIME=fingerprint` 用它决定**新会话的首轮**要不要清上游。
///    与「空闲 15 分钟」无关（那个已停用）：新会话 = 指纹第一次出现。
pub fn mark_seen(store: &mut IdleStore, key: &str, now_sec: f64) -> bool {
    let first = !store.last_seen.contains_key(key);
    store.last_seen.insert(key.to_owned(), now_sec);
    if store.last_seen.len() > PRUNE_AT {
        store.last_seen.retain(|_, v| {
            !matches!(
                (now_sec - *v).partial_cmp(&PRUNE_OLDER_THAN_SEC),
                Some(std::cmp::Ordering::Greater)
            )
        });
    }
    first
}

/// 判定并**总是**更新该指纹的 `last_seen`。
///
/// ⚠️ `minutes <= 0` 时**连表都不碰**（TS 同一行早退）：关掉开关后再打开，
///   不该把「开关关着的那段时间」算成空闲 —— 否则刚开开关就清一次历史。
pub fn decide_idle_reset(
    store: &mut IdleStore,
    key: &str,
    now_sec: f64,
    minutes: f64,
) -> IdleDecision {
    if minutes <= 0.0 {
        return IdleDecision {
            reset: false,
            gap_sec: None,
            first_seen: false,
        };
    }

    let prev = store.last_seen.get(key).copied();
    store.last_seen.insert(key.to_owned(), now_sec);

    if store.last_seen.len() > PRUNE_AT {
        // ⚠️ 不能写成 `!(now_sec - *v > PRUNE_OLDER_THAN_SEC)`（clippy 拦 neg_cmp_op_on_partial_ord），
        //    也不能简化成 `now_sec - *v <= PRUNE_OLDER_THAN_SEC`：差值若为 NaN，
        //    TS 的 `age > LIMIT` 为 false ⇒ 不删；而 `NaN <= LIMIT` 也为 false ⇒ 会删。
        //    用 partial_cmp 明确表达「只有确定大于才删」。
        store.last_seen.retain(|_, v| {
            !matches!(
                (now_sec - *v).partial_cmp(&PRUNE_OLDER_THAN_SEC),
                Some(std::cmp::Ordering::Greater)
            )
        });
    }

    let Some(prev) = prev else {
        return IdleDecision {
            reset: false,
            gap_sec: None,
            first_seen: true,
        };
    };

    let gap = now_sec - prev;
    IdleDecision {
        reset: gap >= minutes * 60.0,
        gap_sec: Some(gap),
        first_seen: false,
    }
}
