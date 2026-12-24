//! 协议低层工具（Python json/str 语义）。
//!
//! ⚠️ 信封的识别 / 解析 / 清洗已搬到 **`crate::envelope`**（工具调用信封的唯一入口）。
//! 这里只留 `pyjson` / `pystr` / `pyval_ext` 三个低层依赖，供 `envelope` 与业务层共用。
//! ⚠️ 本层**零 io、零 env、零时钟**（§6.2）：只接收字符串，返回值或错误。

pub mod pyjson;
pub mod pystr;
pub mod pyval_ext;
