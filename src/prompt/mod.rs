//! prompt —— 提示词装配层（TS `src/prompt/` 的对应物）。
//!
//! 已在 Rust 的：`switches` / `pystr`(protocol) / `retry` / `family` / `schema` / `desc` /
//! `instructions` / `kimixtml` / `history` / `build`（入站清洗已搬到 `crate::envelope::oldproto`）。只剩 `index.ts` 门面（8 行）。

pub mod build;
pub mod desc;
pub mod family;
pub mod history;
pub mod instructions;
pub use crate::models::kimi_xtml as kimixtml;
pub mod retry;
pub mod schema;
pub mod switches;

// ── 门面（TS `src/prompt/index.ts`，8 行）─────────────────────────────
//
// TS 那边是 `export * from "./pystr.ts"` 等 7 个 barrel；Rust 侧各子模块本来就 pub，
// 这里额外把这些**公开 API 平铺**到 `polymas::prompt::` 下，与 TS 的 import 路径一致。
// ⚠️ `pystr` 在 Rust 里挂在 `protocol` 层（TS 是 prompt 层自己一份）⇒ 这里补一个模块别名。
pub use self::build::*;
pub use self::desc::*;
pub use self::history::*;
pub use self::instructions::*;
pub use self::schema::*;
pub use self::switches::*;
pub use crate::protocol::pystr;
