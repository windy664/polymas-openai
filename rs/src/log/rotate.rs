//! 日志轮转（Python `polymas_log.py` 第 52~67 行 / TS `src/log/rotate.ts`）。
//!
//! ⚠️ 顺序照搬：先把 `path.2 → path.3`、`path.1 → path.2`，最后 `path → path.1`。
//! ⚠️ 只吞 IO 错误；中途失败时**已做的 rename 不回滚**（与 Python 一致）。
//! ⚠️ 本函数**不读时钟、不展开 `~`**：路径是谁给的，就在哪里轮转。

use crate::log::paths::{KEEP, MAX_BYTES};

/// Python `_rotate(path, max_bytes, keep)`
pub fn rotate(path: &str, max_bytes: u64, keep: u32) {
    // Python: except OSError: return（文件不存在 / 不是文件 ⇒ 什么都不做）
    match std::fs::metadata(path) {
        Ok(m) if m.len() < max_bytes => return,
        Ok(_) => {}
        Err(_) => return,
    }

    for i in (1..keep).rev() {
        let src = format!("{path}.{i}");
        let dst = format!("{path}.{}", i + 1);
        if std::path::Path::new(&src).exists() {
            let _ = std::fs::rename(&src, &dst);
        }
    }
    let _ = std::fs::rename(path, format!("{path}.1"));
}

/// 生产用的缺省参数（8 MiB / 保留 3 份）
pub fn rotate_default(path: &str) {
    rotate(path, MAX_BYTES, KEEP);
}
