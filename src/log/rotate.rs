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

/// 归档保留天数（按文件名里的日期排序，超出的删掉）。
pub const ARCHIVE_KEEP: usize = 14;

/// 本地日期 `YYYY-MM-DD`（与 journal / `now_stamp` 同口径）。
fn local_date(ts: f64) -> String {
    let secs = ts as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    // SAFETY: localtime_r 写入我们自己栈上的 tm。
    unsafe { libc::localtime_r(&secs, &mut tm) };
    format!(
        "{:04}-{:02}-{:02}",
        tm.tm_year as i64 + 1900,
        tm.tm_mon + 1,
        tm.tm_mday
    )
}

fn mtime_secs(path: &str) -> Option<f64> {
    let m = std::fs::metadata(path).ok()?;
    let t = m.modified().ok()?;
    Some(
        t.duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0),
    )
}

/// 文件不是「今天」写的 ⇒ 原子改名成 `path.YYYY-MM-DD`（返回该路径）。
///
/// ⭐ 只做**改名**、不做压缩：调用方会把压缩丢到后台线程（trace 可能上百 MB，
///   压缩要几秒，绝不能卡在请求路径上）。同一天 ⇒ `None`。
pub fn rename_if_old(path: &str, now: f64) -> Option<String> {
    let mt = mtime_secs(path)?;
    let old = local_date(mt);
    let today = local_date(now);
    if old >= today {
        return None;
    }
    let mut dst = format!("{path}.{old}");
    let mut n = 2;
    while std::path::Path::new(&dst).exists() {
        dst = format!("{path}.{old}-{n}");
        n += 1;
    }
    std::fs::rename(path, &dst).ok()?;
    Some(dst)
}

/// 把改名后的归档压成 `.gz` 并删除未压缩件；顺带按 `keep` 清理旧归档。
///
/// ⚠️ 同步执行（生产里由 `archive_if_old` 放到后台线程）。
pub fn compress_archive(src: &str, keep: usize) {
    use flate2::Compression;
    use flate2::write::GzEncoder;
    use std::io::Write as _;

    let gz = format!("{src}.gz");
    let ok = (|| -> std::io::Result<()> {
        let mut input = std::fs::File::open(src)?;
        let out = std::fs::File::create(&gz)?;
        let mut enc = GzEncoder::new(std::io::BufWriter::new(out), Compression::default());
        std::io::copy(&mut input, &mut enc)?;
        let mut out = enc.finish()?;
        out.flush()?;
        Ok(())
    })();
    if ok.is_ok() {
        let _ = std::fs::remove_file(src);
    }
    if let Some(base) = gz.strip_suffix(".gz") {
        prune_archives(base, keep);
    }
}

/// 删除超过 `keep` 份的旧 `.gz` 归档（按文件名日期排序，最老的先删）。
pub fn prune_archives(base: &str, keep: usize) {
    let p = std::path::Path::new(base);
    let (Some(dir), Some(name)) = (p.parent(), p.file_name().and_then(|s| s.to_str())) else {
        return;
    };
    let prefix = format!("{name}.");
    let Ok(rd) = std::fs::read_dir(if dir.as_os_str().is_empty() {
        std::path::Path::new(".")
    } else {
        dir
    }) else {
        return;
    };
    let mut files: Vec<String> = rd
        .flatten()
        .filter_map(|e| e.file_name().to_str().map(str::to_owned))
        .filter(|n| n.starts_with(&prefix) && n.ends_with(".gz"))
        .collect();
    files.sort();
    if files.len() <= keep {
        return;
    }
    let drop_n = files.len() - keep;
    for n in files.into_iter().take(drop_n) {
        let _ = std::fs::remove_file(
            (if dir.as_os_str().is_empty() {
                std::path::PathBuf::from(".")
            } else {
                dir.to_path_buf()
            })
            .join(n),
        );
    }
}

/// 生产入口：不是今天 ⇒ 改名 + **后台线程**压缩（永不卡请求）。
pub fn archive_if_old(path: &str, now: f64, keep: usize) {
    if let Some(src) = rename_if_old(path, now) {
        let _ = std::thread::Builder::new()
            .name("log-archive".to_owned())
            .spawn(move || compress_archive(&src, keep));
    }
}

/// 用系统时钟的缺省包装。
pub fn archive_if_old_now(path: &str) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    archive_if_old(path, now, ARCHIVE_KEEP);
}
