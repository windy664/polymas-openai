//! gateway —— 网关侧的客户端预设与模型能力表（TS `src/gateway/` 的对应物）。
//!
//! 本段第一刀只搬 `presets.ts`（223 行）：查表，不在请求路径上现场算。

pub mod badanswer;
#[allow(clippy::module_inception)]
pub mod gateway;
pub mod net_http;
pub mod presets;
pub mod runtime;
pub mod select;
pub mod updiag;
pub mod upstreamclient;
