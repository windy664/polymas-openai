//! prompt —— 提示词装配层（TS `src/prompt/` 的对应物）。
//!
//! 已在 Rust 的：`switches` / `pystr`(protocol) / `retry` / `family` / `schema` / `desc` /
//! `instructions` / `oldproto` / `kimixtml` / `history` / `build`。只剩 `index.ts` 门面（8 行）。

pub mod build;
pub mod desc;
pub mod family;
pub mod history;
pub mod instructions;
pub mod kimixtml;
pub mod oldproto;
pub mod retry;
pub mod schema;
pub mod switches;
