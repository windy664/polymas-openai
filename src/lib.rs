//! polymas 网关的 Rust 实现（影子期与 TS 版并存，TS 仍是生产入口）。
//!
//! 布局见 `docs/Rust重构评估与路线-2026-12-12.md` §6.2：一个模块一个目录，
//! 只许向上依赖（§6.3 的判据靠 `tools/check_rs_deps.py` 守）。
//!
//! 波次 0 只有 `cas`（从 Ru41 零改动搬入的 1,028 行 + 验证码样本判据）。

pub mod app;
pub mod cas;
pub mod catalog;
pub mod config;
pub mod envelope;
pub mod gateway;
pub mod log;
pub mod logview;
pub mod models;
pub mod openai;
pub mod prompt;
pub mod protocol;
pub mod reasoning;
pub mod runtime;
pub mod serve;
pub mod server;
pub mod sys;
pub mod upload;
pub mod upstream;
