//! server —— OpenAI 兼容层的 HTTP 外壳（TS `src/server/` 1,665 行的对应物）。
//!
//! 分段搬运（docs §9.5.25）：
//!   ① 本轮：`idle`（空闲清历史，纯逻辑）+ `sha1`（会话指纹用）
//!   ② 下一刀：`handler`（响应外壳 / 鉴权 / GET 路由 / POST 早退）
//!   ③ 再下一刀：`chat` + `stream`（SSE 帧序）+ axum 端到端
//!
//! ⚠️ 本层**不碰 socket**：一律「请求 → 响应字节」的纯函数，判据才可能逐字节对拍。
//! ⚠️ 依赖方向：本层在最上面，可以依赖 `log` / `protocol` / `openai`；
//!   反过来任何下层都不许 `use crate::server`。

pub mod idle;
pub mod sha1;
