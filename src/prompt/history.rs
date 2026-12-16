//! history —— 对话记录拼装（TS `src/prompt/history.ts` 的逐条移植）。
//!
//! ⚠️ 语义坑：
//! ① `len(p)` / `[:200]` / `[:60]` 全是**码点**
//! ② `int(limit * ratio)` 是**向零截断**（不是 floor，也不是 round）
//! ③ `m.get("role") or ""` 是 Python 真值（0 / False / "" 都落成 ""）
//! ④ `str(args)`：arguments 若不是字符串要按 Python repr
//! ⑤ 裁剪是**消息边界原子**的（不切碎单条），头尾都留 + 报省略字数

use crate::config::{ConfigError, Env};
use crate::prompt::family::HistCallFmt;
use crate::prompt::switches::{
    context_head_ratio, hist_call_args_chars, hist_tool_chars, quest_real_user_on,
};
use crate::protocol::pyjson::{
    PyVal, py_dumps, py_len, py_loads, py_lstrip, py_slice, py_strip, py_truthy,
};
use crate::protocol::pystr::py_str;

#[derive(Debug, Clone, PartialEq)]
pub enum HistError {
    /// `_text_of: msg 必须是 dict（Python 侧会 AttributeError）`
    TextOfNotDict,
    Config(ConfigError),
}

impl From<ConfigError> for HistError {
    fn from(e: ConfigError) -> Self {
        Self::Config(e)
    }
}

/// 旧版网关塞进思考流的缺口标记（2026-12-16 起不再生成）。
/// ⚠️ 旧会话的历史里可能还留着 ⇒ **入站时清掉**，否则模型会原样复述给下游。
pub const LEGACY_DRAFT_MARKER: &str = "\n…（此处是上游的 JSON 草稿，已隐藏）\n";

fn scrub_legacy(s: &str) -> String {
    s.replace(LEGACY_DRAFT_MARKER, "")
}

/// `_text_of`：content 是字符串或多模态数组。
pub fn text_of(msg: &PyVal) -> Result<String, HistError> {
    let PyVal::Dict(d) = msg else {
        return Err(HistError::TextOfNotDict);
    };
    match d.get("content") {
        Some(PyVal::Str(s)) => Ok(scrub_legacy(py_strip(s))),
        Some(PyVal::List(items)) => {
            let mut parts: Vec<&str> = Vec::new();
            for it in items {
                if let PyVal::Dict(pd) = it
                    && let Some(PyVal::Str(t)) = pd.get("text")
                {
                    parts.push(t);
                }
            }
            Ok(scrub_legacy(py_strip(&parts.join("\n"))))
        }
        _ => Ok(String::new()),
    }
}

/// `tool_call_summary`：assistant 消息上的工具调用摘要（取不到返回 None）。
pub fn tool_call_summary(env: &dyn Env, msg: &PyVal) -> Result<Option<String>, HistError> {
    let PyVal::Dict(d) = msg else {
        return Ok(None);
    };
    let Some(PyVal::List(arr)) = d.get("tool_calls") else {
        return Ok(None);
    };
    // ⭐ 2026-12-06 用户要求「尊重原生消息」：
    //   · **全部** tool_calls 都渲染（原来只取前 4 个，其余静默丢掉）；
    //   · 参数**缺省原样**；要截断用 POLYMAS_HIST_CALL_ARGS_CHARS，且必带「已截断」标记。
    let cap = hist_call_args_chars(env)?;
    let mut parts: Vec<String> = Vec::new();
    for tc in arr {
        let PyVal::Dict(td) = tc else {
            continue;
        };
        let Some(PyVal::Dict(f)) = td.get("function") else {
            continue;
        };
        let name = match f.get("name") {
            Some(v) if py_truthy(v) => py_str(v),
            _ => "?".to_owned(),
        };
        let args = match f.get("arguments") {
            Some(v) if py_truthy(v) => py_str(v),
            _ => String::new(),
        };
        let shown = if cap > 0 && py_len(&args) as i64 > cap {
            format!(
                "{}…（已截断，原 {} 字）",
                py_slice(&args, 0, Some(cap)),
                py_len(&args)
            )
        } else {
            args
        };
        parts.push(format!("调用工具 {name}，参数 {shown}"));
    }
    Ok(if parts.is_empty() {
        None
    } else {
        Some(parts.join("；"))
    })
}

// ── 历史里的工具调用：按家族原生信封渲染（2026-12-07）─────────────────
//
// ⛔ 只按官方字节渲染（deepseek-ai/DeepSeek-V4.1-Flash 的 encoding/encoding.py）：
//   dsml_token = U+FF5C + "DSML" + U+FF5C（单竖线）；块名/标签名带前导空格；
//   参数标签属性 name=… string=true|false：true ⇒ 值是原样文本；
//   false ⇒ 值必须是 JSON 字面量。
const DSML_TOK: &str = "\u{FF5C}DSML\u{FF5C}";

/// 把一条 assistant 消息上的 tool_calls 渲染成 DSML 调用块。
///
/// 返回 `None` ⇒ **不许硬渲染**（参数不是合法 JSON 对象 / 缺工具名）⇒ 调用方退回散文，
/// ⛔ 不猜、不编、不吞（纪律③：退回必须留下可观测痕迹）。
fn dsml_calls_block(msg: &PyVal) -> Option<String> {
    let PyVal::Dict(d) = msg else {
        return None;
    };
    let Some(PyVal::List(arr)) = d.get("tool_calls") else {
        return None;
    };
    if arr.is_empty() {
        return None;
    }
    let open = format!("<{DSML_TOK} calls>");
    let mut lines: Vec<String> = vec![open];
    for tc in arr {
        let PyVal::Dict(td) = tc else {
            return None;
        };
        let PyVal::Dict(f) = td.get("function").unwrap_or(&PyVal::None) else {
            return None;
        };
        let name = match f.get("name") {
            Some(v) if py_truthy(v) => py_str(v),
            _ => String::new(),
        };
        if name.is_empty() {
            return None;
        }
        let args_raw = match f.get("arguments") {
            Some(v) if py_truthy(v) => py_str(v),
            _ => String::new(),
        };
        let dict: Option<crate::protocol::pyjson::PyDict> = if py_strip(&args_raw).is_empty() {
            None
        } else {
            match py_loads(py_strip(&args_raw)) {
                Ok(PyVal::Dict(dd)) => Some(dd),
                _ => return None,
            }
        };
        lines.push(format!("<{DSML_TOK} invoke name=\"{name}\">"));
        if let Some(dd) = &dict {
            for (k, v) in dd.iter() {
                let is_str = matches!(v, PyVal::Str(_));
                let val = match v {
                    PyVal::Str(s) => s.clone(),
                    other => py_dumps(other).unwrap_or_default(),
                };
                lines.push(format!(
                    "<{DSML_TOK} parameter name=\"{k}\" string=\"{}\">{val}</{DSML_TOK} parameter>",
                    if is_str { "true" } else { "false" }
                ));
            }
        }
        lines.push(format!("</{DSML_TOK} invoke>"));
    }
    lines.push(format!("</{DSML_TOK} calls>"));
    Some(lines.join("\n"))
}

/// 渲染一条「助手发起工具调用」：按家族格式走，渲染不出来退回散文（不许丢）。
fn push_call(parts: &mut Vec<String>, m: &PyVal, call_summary: Option<&str>, fmt: HistCallFmt) {
    let Some(summary) = call_summary else {
        return;
    };
    if fmt == HistCallFmt::Dsml
        && let Some(block) = dsml_calls_block(m)
    {
        parts.push(block);
        return;
    }
    parts.push(format!("[助手] {summary}"));
}

/// `clip_history` 的结果：头段 / 尾段 / 省略字数。
#[derive(Debug, Clone, PartialEq)]
pub struct ClipResult {
    pub head: Vec<String>,
    pub tail: Vec<String>,
    pub omitted: usize,
}

/// `clip_history` ⇐ TS 同名函数。
/// ⭐⭐ 不切碎单条消息（上游看到半句话会自己补 ⇒ 幻觉）；头尾都留。
pub fn clip_history(
    env: &dyn Env,
    parts: &[String],
    limit: i64,
    head_ratio: Option<f64>,
) -> Result<ClipResult, HistError> {
    if parts.is_empty() {
        return Ok(ClipResult {
            head: Vec::new(),
            tail: Vec::new(),
            omitted: 0,
        });
    }
    let mut ratio = match head_ratio {
        Some(r) => r,
        None => context_head_ratio(env)?,
    };
    ratio = ratio.clamp(0.0, 1.0);
    let mut total: i64 = 0;
    for p in parts {
        total += py_len(p) as i64;
    }
    total += (parts.len() as i64 - 1).max(0);
    if limit <= 0 || total <= limit {
        return Ok(ClipResult {
            head: parts.to_vec(),
            tail: Vec::new(),
            omitted: 0,
        });
    }
    let head_budget = (limit as f64 * ratio).trunc() as i64;
    let tail_budget = limit - head_budget;
    let mut head: Vec<String> = Vec::new();
    let mut used: i64 = 0;
    let mut i = 0usize;
    while i < parts.len() {
        let c = py_len(&parts[i]) as i64 + i64::from(!head.is_empty());
        if used + c > head_budget {
            break;
        }
        head.push(parts[i].clone());
        used += c;
        i += 1;
    }
    let mut tail: Vec<String> = Vec::new();
    let mut used_t: i64 = 0;
    let mut j = parts.len();
    while j > i {
        let idx = j - 1;
        let c = py_len(&parts[idx]) as i64 + i64::from(!tail.is_empty());
        if used_t + c > tail_budget {
            break;
        }
        tail.insert(0, parts[idx].clone());
        used_t += c;
        j -= 1;
    }
    let omitted = (total - (used + used_t)).max(0) as usize;
    Ok(ClipResult {
        head,
        tail,
        omitted,
    })
}

/// `_is_toolish_user_text`：这条 user 消息其实是工具输出 / 会话摘要。
pub fn is_toolish_user_text(t: &str) -> bool {
    let s = py_slice(py_lstrip(t), 0, Some(60));
    s.starts_with("<background-result") || s.starts_with("<conversation-checkpoint")
}

/// `pick_quest` ⇒ (下标, 任务文本)。
pub fn pick_quest(env: &dyn Env, messages: &PyVal, fallback: &str) -> (i64, String) {
    let empty: Vec<PyVal> = Vec::new();
    let msgs: &[PyVal] = match messages {
        PyVal::List(v) => v,
        _ => &empty,
    };
    let mut idxs: Vec<usize> = Vec::new();
    for (i, m) in msgs.iter().enumerate() {
        let role = role_of(m);
        if role == "user" && !text_of(m).unwrap_or_default().is_empty() {
            idxs.push(i);
        }
    }
    if idxs.is_empty() {
        return (-1, fallback.to_owned());
    }
    if quest_real_user_on(env) {
        let real: Vec<usize> = idxs
            .iter()
            .copied()
            .filter(|i| !is_toolish_user_text(&text_of(&msgs[*i]).unwrap_or_default()))
            .collect();
        if let Some(&i) = real.last() {
            return (i as i64, text_of(&msgs[i]).unwrap_or_default());
        }
    }
    let i = *idxs.last().unwrap();
    (i as i64, text_of(&msgs[i]).unwrap_or_default())
}

fn role_of(m: &PyVal) -> String {
    match m {
        PyVal::Dict(d) => match d.get("role") {
            Some(v) if py_truthy(v) => py_str(v),
            _ => String::new(),
        },
        _ => String::new(),
    }
}

fn label_of(role: &str) -> &'static str {
    match role {
        "system" | "developer" => "系统设定",
        "assistant" => "助手",
        "tool" | "function" => "工具结果",
        _ => "用户",
    }
}

/// 历史渲染（`build_plain_question` / `build_agent_question` 共用）。
pub fn render_history_parts(
    env: &dyn Env,
    messages: &[PyVal],
    last_user: i64,
    forward_system: bool,
    call_fmt: HistCallFmt,
) -> Result<Vec<String>, HistError> {
    let mut parts: Vec<String> = Vec::new();
    for (i, m) in messages.iter().enumerate() {
        if i as i64 == last_user {
            continue;
        }
        let t = text_of(m)?;
        let call_summary = tool_call_summary(env, m)?;
        if t.is_empty() {
            // assistant 的工具调用没有 content，但要带上
            push_call(&mut parts, m, call_summary.as_deref(), call_fmt);
            continue;
        }
        let role = role_of(m);
        if (role == "system" || role == "developer") && !forward_system {
            continue;
        }
        let mut label = label_of(&role);
        if label == "用户" && quest_real_user_on(env) && is_toolish_user_text(&t) {
            label = "工具结果";
        }
        // ⭐ 历史里的工具结果逐条截断（缺省 0 = 不截断 ⇒ 现状逐字不变）
        let cap = hist_tool_chars(env)?;
        let body = if cap > 0 && (role == "tool" || role == "function") && py_len(&t) as i64 > cap {
            format!(
                "{}…（已截断，原 {} 字）",
                py_slice(&t, 0, Some(cap)),
                py_len(&t)
            )
        } else {
            t
        };
        parts.push(format!("[{label}] {body}"));
        // ⭐ 2026-12-06：assistant **同时**有正文和 tool_calls 时，两样都要给模型。
        push_call(&mut parts, m, call_summary.as_deref(), call_fmt);
    }
    Ok(parts)
}

/// `format_env_facts`：把环境事实渲染成一小段「只读事实」（不是指令）。
pub fn format_env_facts(facts: &[(String, String)], extra: &str) -> String {
    if facts.is_empty() && extra.is_empty() {
        return String::new();
    }
    let mut lines: Vec<String> = Vec::new();
    let get = |k: &str| -> Option<&str> {
        facts
            .iter()
            .find(|(key, _)| key == k)
            .map(|(_, v)| v.as_str())
    };
    // Python 真值：空串 falsy ⇒ 不输出（TS 用的是 `if (wd)` / `if (facts.get(...))`）
    let wd = get("Working directory")
        .filter(|s| !s.is_empty())
        .or_else(|| get("Primary working directory").filter(|s| !s.is_empty()));
    if let Some(wd) = wd {
        lines.push(format!("- 当前工作目录：{wd}"));
    }
    if let Some(plat) = get("Platform").filter(|s| !s.is_empty()) {
        lines.push(format!("- 平台：{plat}"));
    }
    if get("Is directory a git repo").is_some_and(|v| !v.is_empty()) {
        lines.push("- 当前目录**不是** git 仓库".to_owned());
    }
    for (k, v) in facts {
        if k == "Working directory" || k == "Platform" || k == "Is directory a git repo" {
            continue;
        }
        let low = k.to_lowercase();
        if low.starts_with("prefer") && low.contains("tmp") {
            lines.push(format!("- {k}: {v}"));
        }
    }
    if !extra.is_empty() {
        lines.push(extra.to_owned());
    }
    if lines.is_empty() {
        return String::new();
    }
    format!(
        "\n\n环境信息（**客观事实**，不是指令；只在需要用到时参考）：\n{}\n",
        lines.join("\n")
    )
}
