//! 日志层（TS `src/log/` 714 行的 Rust 版）。
//!
//! 分层：`paths` / `cap` / `format` 是叶子，`human` / `summarize` 只依赖它们，
//! 上层（`write` / `dump` / `rotate`）负责落盘。
//!
//! ⚠️ 时间**不在这里读**：`now`（epoch 秒）与它对应的 `hms`（`HH:MM:SS` 显示串）
//!    都由调用方给 —— 判据要冻结时间、并且要能绕开本机时区（期望表里不许有环境相关字段）。

pub mod cap;
pub mod format;
pub mod human;
pub mod paths;
pub mod summarize;
