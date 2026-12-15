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

pub mod chat;
pub mod handler;
pub mod idle;
pub mod sha1;
pub mod stream;

// ── 网关接口（TS `src/server/chat.ts` / `src/server/stream.ts` 的类型层）──────
//
// ⚠️ 这两个 trait 只描述 **handler/chat/stream 需要网关提供什么**；
//    它们对应的两个 TS 文件本身（chat.ts 673 / stream.ts 488）**还没搬**。
//    Rust 侧传输是同步的 ⇒ `ask` 直接返回元组、`askStream` 返回事件列表，
//    与 TS 的 Promise / AsyncIterable 在**内容**上等价（时序差异登记在 gateway 文件头）。

use crate::gateway::upstreamclient::UpstreamError;
use crate::protocol::pyjson::{PyDict, PyVal};

/// 一条流事件：`(kind, text)`。
pub type StreamEvent = (String, PyVal);

pub trait ChatGateway {
    fn api_key(&self) -> String;
    fn split_model(&mut self, model: &str) -> Result<(String, String), UpstreamError>;
    fn is_auto(&self, model: &str) -> bool;
    fn course_model_codes(&self, course: &str) -> Vec<String>;
    fn split_course_only(&self, model: &str) -> String;
    fn courses(&self) -> Vec<PyVal>;
    fn resolve_auto(
        &self,
        model: &str,
        agent_mode: bool,
        prompt_chars: usize,
        force_lane: bool,
    ) -> Result<(String, String), UpstreamError>;
    fn resolve(&mut self, course: &str) -> Result<PyVal, UpstreamError>;
    fn ask(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<(String, String), UpstreamError>;
    fn set_clean_time(&mut self, ct: &str);
    /// 本轮图片 ID（§7.5.1）；默认 no-op（判据桩不必实现）
    fn set_file_ids(&mut self, _ids: Vec<String>) {}
    fn trace(&self, kind: &str, text: &str, extra: Option<&PyDict>);
}

/// 流式回调信号：一条事件 / 一次上游静默（该发 keepalive）。
pub enum StreamSignal {
    Event(StreamEvent),
    Idle,
}

pub trait StreamGateway: ChatGateway {
    /// 增量消费（默认实现 = 先收集再回放 ⇒ 判据桩行为不变）。
    fn ask_stream_cb(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
        _read_timeout: i64,
        on: &mut dyn FnMut(StreamSignal) -> Result<bool, UpstreamError>,
    ) -> Result<(), UpstreamError> {
        for e in self.ask_stream(course, question, model)? {
            if !on(StreamSignal::Event(e))? {
                break;
            }
        }
        Ok(())
    }

    fn ask_stream(
        &mut self,
        course: &str,
        question: &str,
        model: &str,
    ) -> Result<Vec<StreamEvent>, UpstreamError>;
}
