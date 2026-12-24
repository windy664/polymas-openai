//! build —— `build_plain_question` / `build_agent_question`（TS `src/prompt/build.ts`）。
//!
//! ⚠️ 顺序是实测出来的：**任务在前，约束/规格在后** ⇒ 上游才照做。
//! ⚠️ quest（最后一条 user）**不**进对话记录 ⇒ 不会重复出现。

use crate::config::{ConfigError, Env};
use crate::envelope::index::JsonDiag;
use crate::envelope::tags::ToolSpecs;
use crate::prompt::family::{HistCallFmt, ProtoFamily, has_native_history, hist_call_format};
use crate::prompt::history::{HistError, clip_history, pick_quest, render_history_parts, text_of};
use crate::prompt::instructions::tool_instructions;
use crate::prompt::kimixtml::{XtmlArgTypeError, kimi_system_note, render_kimi_native_history};
use crate::prompt::switches::{max_context_chars, tool_block_at_head, tool_result_chars};
use crate::protocol::pyjson::{PyVal, py_len, py_slice, py_str, py_truthy};

#[derive(Debug, Clone, PartialEq)]
pub enum BuildError {
    /// `build_*: messages 必须是 list（Python 侧会 TypeError）`
    MessagesNotList,
    History(HistError),
    Config(ConfigError),
    /// `renderToolsBlock` 的参数类型错误（官方会抛异常）
    ToolArgs(XtmlArgTypeError),
}

impl From<HistError> for BuildError {
    fn from(e: HistError) -> Self {
        Self::History(e)
    }
}

impl From<ConfigError> for BuildError {
    fn from(e: ConfigError) -> Self {
        Self::Config(e)
    }
}

fn as_messages(messages: &PyVal) -> Result<&[PyVal], BuildError> {
    match messages {
        PyVal::List(v) => Ok(v),
        _ => Err(BuildError::MessagesNotList),
    }
}

/// `build_plain_question`：不带工具清单、不带输出协议。
pub fn build_plain_question(
    env: &dyn Env,
    messages: &PyVal,
    quest: &str,
    forward_system: bool,
    no_history: bool,
) -> Result<String, BuildError> {
    let msgs = as_messages(messages)?;
    let (last_user, _) = pick_quest(env, messages, "");
    // ⭐ 空闲清历史（2026-12-07）：这一轮不渲染对话记录，只发当前任务
    let parts = if no_history {
        Vec::new()
    } else {
        render_history_parts(env, msgs, last_user, forward_system, HistCallFmt::Prose)?
    };

    let mut out: Vec<String> = Vec::new();
    if !parts.is_empty() {
        let clip = clip_history(env, &parts, max_context_chars(env)?, None)?;
        let mut kept = clip.head;
        if clip.omitted > 0 {
            kept.push(format!("[…中间省略 {} 字…]", clip.omitted));
        }
        for t in clip.tail {
            kept.push(t);
        }
        out.push(format!("<对话记录>\n{}\n</对话记录>\n", kept.join("\n")));
    }
    out.push(format!("当前任务：{quest}"));
    Ok(out.concat())
}

/// `build_agent_question` 的可选项（TS `AgentBuildOpts`）。
#[derive(Default, Clone)]
pub struct AgentBuildOpts {
    /// true ⇒ 上游是 kimi 时把历史渲染成原生 XTML（缺省 false = 现状逐字不变）
    pub kimi_native_history: bool,
    pub allowed: Vec<String>,
    pub specs: ToolSpecs,
    /// ⭐ 空闲清历史（2026-12-07）：true ⇒ 这一轮不渲染任何历史
    pub no_history: bool,
}

/// `build_agent_question`：对话记录 + 当前任务 + 工具清单 + 输出格式。
#[allow(clippy::too_many_arguments)]
pub fn build_agent_question(
    env: &dyn Env,
    messages: &PyVal,
    tools: &PyVal,
    quest: &str,
    forward_system: bool,
    env_extra: &str,
    family: ProtoFamily,
    opts: &AgentBuildOpts,
    diag: &mut JsonDiag,
) -> Result<String, BuildError> {
    let msgs = as_messages(messages)?;
    let (last_user, _) = pick_quest(env, messages, "");
    // ⭐ 2026-12-07 用户要求：kimi 时把**历史**转成原生 XTML（只转历史；工具清单与输出格式不动）
    let mut native: Option<Vec<String>> = None;
    if opts.kimi_native_history && has_native_history(family) && !opts.no_history {
        native = render_kimi_native_history(
            msgs,
            last_user,
            forward_system,
            &opts.allowed,
            &opts.specs,
            diag,
            Some(tools),
        )
        .map_err(BuildError::ToolArgs)?;
        if native.is_none() && !diag.get("kimi_hist_fallback").is_some_and(py_truthy) {
            diag.set_str("kimi_hist_fallback", "unknown");
        }
    }
    // ⭐ 2026-12-07：历史里的工具调用按家族呈现（deepseek ⇒ 官方 DSML 调用块）。
    let parts = if native.is_none() && !opts.no_history {
        render_history_parts(
            env,
            msgs,
            last_user,
            forward_system,
            hist_call_format(family),
        )?
    } else {
        Vec::new()
    };

    let mut tool_tail = false;
    if !msgs.is_empty() && !opts.no_history {
        let last = &msgs[msgs.len() - 1];
        let role_v = match last {
            PyVal::Dict(d) => d.get("role"),
            _ => None,
        };
        let role = match role_v {
            Some(v) if py_truthy(v) => py_str(v),
            _ => String::new(),
        };
        tool_tail = role == "tool" || role == "function";
    }

    let mut out: Vec<String> = Vec::new();
    if let Some(native) = &native {
        // ⭐ 原生路径：每条消息一块（官方形状自带 EOM），裁剪仍是**消息边界原子**的。
        // ⭐⭐ 但**工具声明块不参与裁剪**（2026-12-07 CI 抓到）：它等价于官方 system 段的
        //    render_tools——裁掉它模型就不知道有哪些工具/参数。声明块恒在最前，先扣掉再裁消息。
        if !native.is_empty() {
            let decl2: Vec<String> = native
                .iter()
                .filter(|b| b.contains("type=\"tool-declare\""))
                .cloned()
                .collect();
            let msgs2: Vec<String> = native
                .iter()
                .filter(|b| !b.contains("type=\"tool-declare\""))
                .cloned()
                .collect();
            let clip = clip_history(env, &msgs2, max_context_chars(env)?, None)?;
            let mut kept2 = decl2;
            for t in clip.head {
                kept2.push(t);
            }
            if clip.omitted > 0 {
                kept2.push(kimi_system_note(&format!(
                    "[…中间省略 {} 字…]",
                    clip.omitted
                )));
            }
            for t in clip.tail {
                kept2.push(t);
            }
            out.push(kept2.concat());
        }
    } else if !parts.is_empty() {
        let clip = clip_history(env, &parts, max_context_chars(env)?, None)?;
        let mut kept = clip.head;
        if clip.omitted > 0 {
            kept.push(format!("[…中间省略 {} 字…]", clip.omitted));
        }
        for t in clip.tail {
            kept.push(t);
        }
        out.push(format!("<对话记录>\n{}\n</对话记录>\n", kept.join("\n")));
    }

    out.push(format!("当前任务：{quest}"));
    // ⭐⭐⭐ 环境信息（可选；默认不注入 ⇒ 生产行为不变）
    if !env_extra.is_empty() {
        out.push(env_extra.to_owned());
    }
    if tool_tail {
        // ⭐ 2026-12-06 用户要求「尊重原生消息」：上一步工具返回**缺省原样**；
        //   要截断用 POLYMAS_TOOL_RESULT_CHARS，且必带「已截断」标记。
        // ⭐ 原生历史模式下它已经作为 role="tool" 消息块渲染 ⇒ 这里不再重复正文（只留判断指令）
        if native.is_none() {
            let raw_tail = text_of(&msgs[msgs.len() - 1])?;
            let tail_cap = tool_result_chars(env)?;
            let shown_tail = if tail_cap > 0 && py_len(&raw_tail) as i64 > tail_cap {
                format!(
                    "{}…（已截断，原 {} 字）",
                    py_slice(&raw_tail, 0, Some(tail_cap)),
                    py_len(&raw_tail)
                )
            } else {
                raw_tail
            };
            out.push(format!("\n\n上一步的工具返回：\n{shown_tail}"));
        }
        // ⭐ 协议 v2：没有 action=final 这回事了，够了就直接写正文
        out.push(
            "\n\n判断这个结果够不够完成任务：够了就直接写最终回答；\
             没够就继续调用工具做下一步（换工具、换参数都行，\
             但不要重复调用刚才那个工具的同一组参数）。"
                .to_owned(),
        );
    }
    // ⚠️ 首轮绝对不能加「直接给出最终回答（action=final）」！

    let ins = tool_instructions(env, tools, family)?;
    if !ins.is_empty() {
        if tool_block_at_head(env) {
            // ⭐ 工具块放整个提问最前面（<对话记录> 之前）
            out.insert(0, format!("{ins}\n\n"));
        } else {
            out.push(format!("\n\n{ins}"));
        }
    }
    Ok(out.concat())
}
