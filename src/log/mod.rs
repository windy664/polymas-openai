//! 日志层（TS `src/log/` 714 行的 Rust 版）。
//!
//! 分层：`paths` / `cap` / `format` / `sha256` 是叶子，`human` / `summarize` 只依赖它们，
//! 上层（`rotate` / `write` / `dump`）负责落盘。
//!
//! ⚠️ 时间**不在这里读**：`now`（epoch 秒）与它对应的 `hms`（`HH:MM:SS` 显示串）
//!    都由调用方给 —— 判据要冻结时间、并且要能绕开本机时区（期望表里不许有环境相关字段）。
//!
//! ⭐ 下面这组 `pub use` 对应 TS 的 `src/log/index.ts`（门面）：调用方只 `use polymas::log::*`
//!    就够了，不必记住每个符号落在哪个子模块。**门面只做再导出，不写任何逻辑** ——
//!    TS 的 `index.ts` 15 行也是纯 `export {...} from`。

pub mod cap;
pub mod dump;
pub mod format;
pub mod human;
pub mod paths;
pub mod rotate;
pub mod sha256;
pub mod summarize;
pub mod write;

// ── 门面（对应 index.ts 的 export 清单，逐项对齐）──
pub use cap::{reasoning_cap, reset_reasoning_cap_provider, set_reasoning_cap_provider};
pub use dump::{
    DEFAULT_MAX_BYTES, DUMP_ENV, DUMP_FILE_MAX, DUMP_KEEP, DUMP_MAX_ENV, DUMP_PATH_ENV, DumpFields,
    DumpOpts, decode_strict, dump_enabled, dump_max_bytes, dump_path, dump_response,
};
pub use format::{
    PyError, py_as_float, py_fixed1, py_float_num, py_int_from_str, py_int_or_zero, py_round_to,
    py_scale, py_strftime_hms, py_type_name,
};
pub use human::human;
pub use paths::{
    CONTENT_ENV, Env, FULL_ENV, IN_PATH_ENV, KEEP, MAX_BYTES, PATH_ENV, READ_KEYS, content_enabled,
    default_path, env_from_process, expanduser, full_enabled, incoming_path,
};
pub use rotate::{rotate, rotate_default};
pub use sha256::{sha256, sha256_hex16};
pub use summarize::{shape, summarize_body};
pub use write::{LogCtx, append, event, incoming, request};

#[cfg(test)]
mod tests {
    /// 门面不许漏项：TS `index.ts` 导出过的每个名字，这里都要能 `use` 到。
    /// ⚠️ 期望清单是**手抄 TS 原文**的，不是从本文件里反推的（纪律①）。
    #[test]
    fn facade_matches_ts_index() {
        #[allow(unused_imports)]
        use crate::log::{
            CONTENT_ENV, DumpFields, DumpOpts, Env, FULL_ENV, IN_PATH_ENV, KEEP, LogCtx, MAX_BYTES,
            PATH_ENV, PyError, READ_KEYS, append, content_enabled, decode_strict, default_path,
            dump_enabled, dump_max_bytes, dump_path, dump_response, env_from_process, event,
            expanduser, full_enabled, human, incoming, incoming_path, py_as_float, py_fixed1,
            py_float_num, py_int_from_str, py_int_or_zero, py_round_to, py_scale, py_strftime_hms,
            py_type_name, reasoning_cap, request, reset_reasoning_cap_provider, rotate,
            set_reasoning_cap_provider, sha256, sha256_hex16, shape, summarize_body,
        };
        // TS index.ts 里的函数型导出（含 rotate / human / shape / summarizeBody / append /
        // event / request / incoming / pyFloatNum / reasoningCap / setReasoningCapProvider /
        // resetReasoningCapProvider 及 format 那 8 个）—— 只要上面能编译，门面就是齐的。
        assert_eq!(PATH_ENV, "POLYMAS_LOG_FILE");
        assert_eq!(CONTENT_ENV, "POLYMAS_LOG_CONTENT");
        assert_eq!(IN_PATH_ENV, "POLYMAS_REQLOG_FILE");
        assert_eq!(FULL_ENV, "POLYMAS_REQLOG_FULL");
        // 这两个是 TS `paths.ts` 的具名常量，值是契约（8 MiB / 3 份）
        assert_eq!(MAX_BYTES, 8 * 1024 * 1024);
        assert_eq!(KEEP, 3);
        // READ_KEYS 必须非空，否则「客户端发了但网关没用」这条判断会静默失效
        assert!(!READ_KEYS.is_empty());
    }
}
