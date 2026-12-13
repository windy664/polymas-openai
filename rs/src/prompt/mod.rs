//! prompt —— 提示词装配层（TS `src/prompt/` 的对应物）。
//!
//! 波次 4 第三刀**第二段**的第一小步：只搬 `switches.ts`（331 行 env 开关）。
//! 它是 `gateway/presets.ts` 与 `gateway/select.ts` 的上游，那两个又挡着 `handler`。

pub mod desc;
pub mod family;
pub mod instructions;
pub mod kimixtml;
pub mod oldproto;
pub mod retry;
pub mod schema;
pub mod switches;
