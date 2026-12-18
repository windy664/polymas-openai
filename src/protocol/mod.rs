//! 协议层（TS `src/protocol/` 2,177 行的对应物）。
//!
//! 依赖根顺序：`pyjson`（Python json/str 语义）→ `tags` / `native` / `bareargs` / `repair` → `index`。
//! ⚠️ 本层**零 io、零 env、零时钟**（§6.2）：只接收字符串，返回值或错误。

pub mod bareargs;
pub mod degeneration;
pub mod index;
pub mod native;
pub mod pyjson;
pub mod pystr;
pub mod pyval_ext;
pub mod repair;
pub mod tags;
pub mod usable;
