//! OpenAI 兼容层的**纯函数**：token 估算 / 响应帧构造 / py 风格序列化 / 心跳。
//!
//! 对应 TS 的 `src/openai/`（tokens 47 + frames 143 + heartbeat 113 + pydump 217 = 520 行）。
//! 这里只产出字节与结构，不碰 socket、不碰上游 ⇒ 判据可以对**逐字节**下断言。

pub mod frames;
pub mod heartbeat;
pub mod pydump;
pub mod tokens;

/// OpenAI 兼容层的缺省模型 id：`/v1/models` 的第一条与 chat 不带 `model`
/// 时都用它。宿主（Ru41）自动注册 Pi 供应方时也引用这个常量，不复制字符串。
pub const DEFAULT_MODEL_ID: &str = "polymas";
