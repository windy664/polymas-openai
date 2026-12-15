//! upstream —— 上游网关客户端层（TS `src/upstream/` 1,531 行的对应物）。
//!
//! 分层（自底向上）：`consts`（硬编码 URL/提示词）→ `config`（UpstreamConfig）→
//! `headers`（含 urllib 上线时的两处改写）→ `body`（键序就是字节序）→ `sse`（事件解析）。
//! ⚠️ 本层目前**不含网络**：reqwest 传输随 `http` 一起进（下一刀）。

pub mod body;
pub mod config;
pub mod consts;
pub mod creds;
pub mod headers;
pub mod http;
pub mod kg;
pub mod kgcrypto;
pub mod net;
pub mod pytext;
pub mod refresh;
pub mod sse;
