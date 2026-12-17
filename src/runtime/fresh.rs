//! fresh —— 「跑着的实例是不是最新代码」的可查证判据（TS `src/fresh.ts`，142 行）。
//!
//! ⭐ 进程启动时刻 vs 运行时源码最新 mtime；改名 / 改任何 `.ts` 都必须重启才生效。
//! ⚠️ 开始时刻拿不到 ⇒ `fresh = None`（不知道，不是「新鲜」）。
//! ⚠️ 时间戳容忍 1 秒（同一秒内写文件不算 stale）。

use std::path::{Path, PathBuf};

/// 文件系统时间戳粒度容忍（秒）。
pub const TOLERANCE: f64 = 1.0;

pub trait FreshIo {
    /// 墙上时间（epoch 秒）
    fn now(&self) -> f64;
    /// 进程已运行秒数
    fn uptime(&self) -> f64;
    /// 运行时源码根目录（绝对路径）
    fn src_dir(&self) -> String;
    /// 递归列出目录下的源码文件（`.rs` / `.ts`；相对 `src_dir()`，POSIX 分隔）。
    ///
    /// ⚠️ 2026-12-18：仓库存活代码已是 Rust（`src/**/*.rs`），原来只认 `.ts`
    ///    ⇒ `source_newest` 恒为空 ⇒ `/health` **永远报 fresh** ⇒ 自愈定时器
    ///    从 Rust 迁移后**再也没重启过**（生产跑了 2 小时的旧二进制都没被发现）。
    fn list_ts(&self, dir: &str) -> Vec<String>;
    /// 该文件的 mtime（epoch 秒）；拿不到 ⇒ None（跳过，不算 stale）
    fn mtime(&self, rel: &str) -> Option<f64>;
    /// 判据测试缝：固定 UTC 偏移（None ⇒ 本机时区）。生产实现保持 None。
    fn utc_offset(&self) -> Option<i64> {
        None
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Freshness {
    pub started_at: f64,
    pub started_at_iso: String,
    pub source_newest: f64,
    pub source_newest_iso: String,
    pub source_newest_files: Vec<String>,
    pub stale_files: Vec<String>,
    /// true/false；**拿不到启动时刻**时为 None。
    pub fresh: Option<bool>,
}

fn pad2(n: i64) -> String {
    if n < 10 {
        format!("0{n}")
    } else {
        n.to_string()
    }
}

/// 给定 UTC 偏移秒数格式化（判据固定偏移 ⇒ 不依赖宿主机时区）。
pub fn iso_local_with_offset(ts: f64, offset_secs: i64) -> String {
    if ts == 0.0 {
        return String::new();
    }
    let secs = (ts + offset_secs as f64) as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        libc::gmtime_r(&secs, &mut tm);
    }
    format!(
        "{:04}-{}-{} {}:{}:{}",
        tm.tm_year + 1900,
        pad2((tm.tm_mon + 1) as i64),
        pad2(tm.tm_mday as i64),
        pad2(tm.tm_hour as i64),
        pad2(tm.tm_min as i64),
        pad2(tm.tm_sec as i64)
    )
}

/// 判据用：给定偏移（None ⇒ 本机时区）。
pub fn iso_at(ts: f64, offset: Option<i64>) -> String {
    match offset {
        Some(off) => iso_local_with_offset(ts, off),
        None => iso_local(ts),
    }
}

/// Python `_iso(ts)`：本地时区；0 ⇒ 空串。
pub fn iso_local(ts: f64) -> String {
    if ts == 0.0 {
        return String::new();
    }
    let secs = ts as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        libc::localtime_r(&secs, &mut tm);
    }
    iso_local_with_offset(ts, tm.tm_gmtoff)
}

/// 进程启动的墙上时间（epoch 秒）；拿不到 ⇒ 0.0。
pub fn process_start_time(io: &dyn FreshIo) -> f64 {
    let up = io.uptime();
    if !up.is_finite() || up < 0.0 {
        return 0.0;
    }
    let started = io.now() - up;
    if started.is_finite() && started > 0.0 {
        started
    } else {
        0.0
    }
}

/// ⇒ `[(mtime, 相对路径)]`，按时间倒序（同 mtime 按名字升序 ⇒ 可复现）。
pub fn source_times(io: &dyn FreshIo) -> Vec<(f64, String)> {
    let mut rows: Vec<(f64, String)> = Vec::new();
    for rel in io.list_ts(&io.src_dir()) {
        if let Some(mt) = io.mtime(&rel) {
            rows.push((mt, rel));
        }
    }
    rows.sort_by(|a, b| {
        b.0.partial_cmp(&a.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.1.cmp(&b.1))
    });
    rows
}

/// ⇒ 新鲜度报告（可直接塞进 /health）。
pub fn freshness(io: &dyn FreshIo) -> Freshness {
    let started = process_start_time(io);
    let rows = source_times(io);
    let newest = rows.first().map(|r| r.0).unwrap_or(0.0);
    let stale: Vec<String> = rows
        .iter()
        .filter(|(mt, _)| started > 0.0 && *mt > started + TOLERANCE)
        .map(|(_, name)| name.clone())
        .collect();
    let off = io.utc_offset();
    Freshness {
        started_at: started,
        started_at_iso: iso_at(started, off),
        source_newest: newest,
        source_newest_iso: iso_at(newest, off),
        source_newest_files: rows
            .iter()
            .filter(|(mt, _)| *mt >= newest - TOLERANCE)
            .map(|(_, name)| name.clone())
            .collect(),
        fresh: if started > 0.0 {
            Some(stale.is_empty())
        } else {
            None
        },
        stale_files: stale,
    }
}

pub struct RealFreshIo {
    pub src_dir: String,
}

impl RealFreshIo {
    pub fn new(src_dir: impl Into<String>) -> Self {
        Self {
            src_dir: src_dir.into(),
        }
    }
}

impl FreshIo for RealFreshIo {
    fn now(&self) -> f64 {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
    }
    fn uptime(&self) -> f64 {
        // 进程启动时刻反推的替代：读 /proc/self/stat 的 starttime 并用 uptime 换算
        // （Linux；其它平台退回 0 ⇒ fresh=None）
        proc_uptime().unwrap_or(0.0)
    }
    fn src_dir(&self) -> String {
        self.src_dir.clone()
    }
    fn list_ts(&self, dir: &str) -> Vec<String> {
        let mut out: Vec<String> = Vec::new();
        walk(Path::new(dir), Path::new(dir), &mut out);
        out.sort();
        out
    }
    fn mtime(&self, rel: &str) -> Option<f64> {
        let p: PathBuf = Path::new(&self.src_dir).join(rel);
        let m = std::fs::metadata(p).ok()?;
        let t = m.modified().ok()?;
        Some(
            t.duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0),
        )
    }
}

/// 运行时源码后缀（Rust 是现役；`ts` 保留兼容旧分支的副本）。
fn is_source_file(p: &Path) -> bool {
    p.extension().is_some_and(|x| x == "rs" || x == "ts")
}

fn walk(root: &Path, dir: &Path, out: &mut Vec<String>) {
    let Ok(ents) = std::fs::read_dir(dir) else {
        return;
    };
    for e in ents.flatten() {
        let name = e.file_name().to_string_lossy().into_owned();
        if name.starts_with('.') {
            continue;
        }
        let p = dir.join(&name);
        let Ok(ft) = e.file_type() else { continue };
        if ft.is_dir() {
            walk(root, &p, out);
        } else if ft.is_file() && is_source_file(&p) {
            let rel = p.strip_prefix(root).unwrap_or(&p);
            out.push(rel.to_string_lossy().replace('\\', "/"));
        }
    }
}

/// 进程已运行秒数（Linux `/proc/uptime` 与 `/proc/self/stat` 的 starttime）。
fn proc_uptime() -> Option<f64> {
    let uptime = std::fs::read_to_string("/proc/uptime").ok()?;
    let up: f64 = uptime.split_whitespace().next()?.parse().ok()?;
    let stat = std::fs::read_to_string("/proc/self/stat").ok()?;
    // 字段 22（1-based）在 `)` 之后第 20 个空格分隔项
    let after = stat.rsplit_once(')')?.1;
    let parts: Vec<&str> = after.split_whitespace().collect();
    let starttime: f64 = parts.get(19)?.parse().ok()?;
    let hz = 100.0; // sysconf(_SC_CLK_TCK) 在 Linux 上恒为 100
    Some(up - starttime / hz)
}
