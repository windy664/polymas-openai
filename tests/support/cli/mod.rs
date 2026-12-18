//! cli —— 对拍入口的纯函数层（TS `src/cli.ts` 的**第一刀**，2,110 行中的纯助手）。
//!
//! 已搬：`runOne` / `requestShape` / `quoteAscii` / `dumpAscii` / `deepCopy` /
//!       `pyDictToStrMap` / `readText` + `--parse` / `--batch` / `--env-facts` /
//!       `--upstream-batch` 四个子命令的驱动函数。
//! ⚠️ 其余子命令（frames/heartbeat/tokens/http/chat/stream/speed/catalog/select/runtime）
//!    尚未搬；本文件**不打勾**。

mod prelude;
pub use prelude::*;

mod frames;
pub use frames::*;
mod http;
pub use http::*;
mod reasoning;
pub use reasoning::*;
mod upstream;
pub use upstream::*;
mod chat;
pub use chat::*;
mod stream;
pub use stream::*;
mod select;
pub use select::*;
mod speed;
pub use speed::*;
mod log;
pub use log::*;
mod runtime;
pub use runtime::*;
mod catalog;
pub use catalog::*;
mod tokens;
pub use tokens::*;
mod batch;
pub use batch::*;
