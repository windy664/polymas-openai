//! envelope —— 工具调用**信封**处理的唯一入口（下游可直接依赖 `polymas::envelope`）。
//!
//! 本目录集中了信封的全部环节，业务层（server / prompt / models）只从
//! `crate::envelope::*` 取用，不再各自 import 协议层内部文件：
//!
//! - **识别与解析**：`tags`（`<tool name="…">` 标签协议）/ `native`（各家原生信封）/
//!   `bareargs`（裸参数签名反推）/ `repair`（残缺信封修复）/ `usable`（可派发校验）/
//!   `index`（总入口 `parse_agent_reply` / `parse_agent_reply_safe`）
//! - **入站清洗**：`oldproto`（旧协议外壳 + 原生信封 + 退化标签）
//! - **退化处理**：`degeneration`（标签汤塌陷 `collapse_stray_closers` + 熔断 `NativeLoopGuard`）
//!
//! ⚠️ 低层 JSON/字符串工具（`pyjson` / `pystr` / `pyval_ext`）留在 `crate::protocol`，
//!    本目录**依赖**它，不许反向依赖业务模块（`server` / `prompt` / `models` 等）。
//! ⚠️ 「教模型怎么写信封 / 历史怎么渲染」仍在 `crate::models` + `crate::prompt`。

pub mod bareargs;
pub mod degeneration;
pub mod index;
pub mod native;
pub mod oldproto;
pub mod repair;
pub mod tags;
pub mod usable;

pub use degeneration::{NativeLoopGuard, collapse_stray_closers, count_stray_closers};
pub use index::{
    JsonDiag, ParseOutcome, parse_agent_reply, parse_agent_reply_safe, strip_provider_decoration,
    trace_tag_of,
};
pub use native::{NativeParse, extract_native_calls, strip_native_envelopes};
pub use oldproto::{strip_old_protocol, strip_old_protocol_messages};
pub use tags::{
    Blocked, Call, Diag, TagParse, ToolSpec, ToolSpecs, extract_tag_calls, strip_all_tag_blocks,
    strip_dangling_tags, strip_spans, tool_specs,
};
