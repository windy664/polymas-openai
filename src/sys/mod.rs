//! 跨平台系统能力（Linux / macOS / Windows）。
//!
//! ⭐ 平台差异**只允许出现在本模块内部**（`#[cfg(unix)]` / `#[cfg(windows)]`），
//!    其它模块一律不许直接 `libc::` 或写 `#[cfg(target_os = …)]`。
//!    这样「兼容三大平台」只有一处需要审。
//!
//! 提供：
//! - 时间：epoch 秒 ⇄ 年月日时分秒（纯 Rust 的 civil 换算，不依赖 libc）
//! - 本地时区偏移：Linux/macOS 用 `localtime_r`，Windows 用
//!   `SystemTimeToTzSpecificLocalTime`（会自动处理夏令时）
//! - 进程已运行秒数：Linux 读 `/proc`（精确）；其它平台用**启动时记下的墙上时间**
//!   （`mark_process_start()` 在入口处调用一次）
//! - 终端 / 控制台：`stdout_is_terminal()`（std 的跨平台实现）、Windows 的 UTF-8 + ANSI 开启
//! - `HOME` 的跨平台读法（Windows 还有 `USERPROFILE`）
//! - 跨平台「覆盖写」改名（Windows 的 `rename` 不允许目标已存在）

use std::sync::OnceLock;

// ── civil 日历换算（Howard Hinnant 的 days_from_civil / civil_from_days）──────
//
// ⭐ 手写而不是引 crate：本项目依赖纪律是「只加文档 §6.5 表里列过的」，
//    而这段算法是 20 行的纯整数运算，比多一个时间库更容易审。

/// 日历时间（本地或 UTC，由调用方决定）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Civil {
    pub year: i64,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
    pub second: u32,
}

impl Civil {
    /// `YYYY-MM-DD HH:MM:SS`（与 Python `strftime("%Y-%m-%d %H:%M:%S")` 同形）。
    pub fn stamp(&self) -> String {
        format!(
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        )
    }

    /// `YYYY-MM-DD`。
    pub fn date(&self) -> String {
        format!("{:04}-{:02}-{:02}", self.year, self.month, self.day)
    }
}

/// 1970-01-01 起的天数 ⇒ (年, 月, 日)。允许负数（1970 之前）。
pub fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32; // [1, 31]
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32; // [1, 12]
    (if m <= 2 { y + 1 } else { y }, m, d)
}

/// (年, 月, 日) ⇒ 1970-01-01 起的天数。
pub fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    let y = if month <= 2 { year - 1 } else { year };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400; // [0, 399]
    let mp = if month > 2 { month - 3 } else { month + 9 } as i64; // [0, 11]
    let doy = (153 * mp + 2) / 5 + day as i64 - 1; // [0, 365]
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy; // [0, 146096]
    era * 146_097 + doe - 719_468
}

/// epoch 秒 ⇒ **UTC** 日历。与原实现一致：小数秒**向零取整**（`ts as i64`）。
pub fn utc_parts(ts: f64) -> Civil {
    let secs = ts as i64;
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    Civil {
        year,
        month,
        day,
        hour: (rem / 3600) as u32,
        minute: ((rem % 3600) / 60) as u32,
        second: (rem % 60) as u32,
    }
}

/// 日历 ⇒ epoch 秒（按 UTC 解释）。
///
/// unix 上不走这里（偏移直接取 `tm_gmtoff`）；Windows 的 `local_offset_secs` 用它。
#[cfg_attr(not(windows), allow(dead_code))]
fn epoch_from_civil(c: &Civil) -> i64 {
    let days = days_from_civil(c.year, c.month, c.day);
    days * 86_400 + c.hour as i64 * 3600 + c.minute as i64 * 60 + c.second as i64
}

// ── 本地时区 ────────────────────────────────────────────────────────────

/// 该时刻的本地 UTC 偏移（秒，东区为正）。
///
/// ⚠️ 拿不到时区 ⇒ 退回 0（UTC）：宁可时间戳差几个小时，也不让 `/health` 或日志崩掉。
pub fn local_offset_secs(ts: f64) -> i64 {
    platform::local_offset_secs(ts)
}

/// epoch 秒 ⇒ **本地**日历。
pub fn local_parts(ts: f64) -> Civil {
    utc_parts(ts + local_offset_secs(ts) as f64)
}

/// `YYYY-MM-DD HH:MM:SS`（本地时区）。
pub fn stamp_local(ts: f64) -> String {
    local_parts(ts).stamp()
}

/// `YYYY-MM-DD HH:MM:SS`（给定 UTC 偏移；判据用固定偏移对拍，不依赖宿主机时区）。
pub fn stamp_with_offset(ts: f64, offset_secs: i64) -> String {
    utc_parts(ts + offset_secs as f64).stamp()
}

/// `YYYY-MM-DD`（本地时区）。
pub fn date_local(ts: f64) -> String {
    local_parts(ts).date()
}

/// 墙上时间（epoch 秒）。
pub fn now_epoch() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

// ── 进程已运行秒数 ──────────────────────────────────────────────────────

static PROC_START: OnceLock<f64> = OnceLock::new();

/// 在入口处调用一次：记下「本进程开始跑」的墙上时间。
///
/// Linux 有 `/proc` 可用，这里只是兜底；macOS / Windows 靠它算 uptime。
pub fn mark_process_start() {
    let _ = PROC_START.get_or_init(now_epoch);
}

fn start_epoch() -> f64 {
    *PROC_START.get_or_init(now_epoch)
}

/// 进程已运行秒数；拿不到 ⇒ None（调用方 `fresh=None`，不当成「新鲜」）。
pub fn process_uptime_secs() -> Option<f64> {
    if let Some(up) = platform::proc_uptime() {
        return Some(up);
    }
    let now = now_epoch();
    if now >= start_epoch() {
        Some(now - start_epoch())
    } else {
        None
    }
}

// ── 终端 / 控制台 ───────────────────────────────────────────────────────

/// stdout 是不是终端（跨平台用 std 的 `IsTerminal`）。
pub fn stdout_is_terminal() -> bool {
    use std::io::IsTerminal as _;
    std::io::stdout().is_terminal()
}

/// 终端初始化（只做一次）：Windows 上打开 UTF-8 代码页 + ANSI 转义。
///
/// ⚠️ 旧版 conhost 默认不认 `\x1b[…m`，不打开的话日志查看器会打印原始转义码。
pub fn init_console() {
    platform::init_console();
}

// ── HOME ────────────────────────────────────────────────────────────────

/// 跨平台家目录：`HOME` → Windows 的 `USERPROFILE` → `HOMEDRIVE`+`HOMEPATH`。
pub fn home_dir_from(get: &dyn Fn(&str) -> Option<String>) -> Option<String> {
    fn nonempty(v: Option<String>) -> Option<String> {
        v.filter(|s| !s.is_empty())
    }
    if let Some(h) = nonempty(get("HOME")) {
        return Some(h);
    }
    if let Some(h) = nonempty(get("USERPROFILE")) {
        return Some(h);
    }
    match (nonempty(get("HOMEDRIVE")), nonempty(get("HOMEPATH"))) {
        (Some(d), Some(p)) => Some(format!("{d}{p}")),
        _ => None,
    }
}

/// 进程环境里的家目录（日志查看器等 CLI 用）。
pub fn home_dir() -> Option<String> {
    home_dir_from(&|k| std::env::var(k).ok())
}

// ── 文件 ────────────────────────────────────────────────────────────────

/// 「覆盖写」改名：Unix 是原子 `rename`；Windows 目标存在时会失败 ⇒ 先删再改。
pub fn replace_file(from: &str, to: &str) -> std::io::Result<()> {
    match std::fs::rename(from, to) {
        Ok(()) => Ok(()),
        Err(e) => {
            // Windows：dst 已存在（PermissionDenied/AlreadyExists）⇒ 删掉重试一次
            if std::path::Path::new(to).exists() {
                std::fs::remove_file(to)?;
                return std::fs::rename(from, to);
            }
            Err(e)
        }
    }
}

/// 把文件收紧到「只有属主可读写」：Unix 是 `chmod 0600`。
///
/// ⚠️ Windows 没有 POSIX 权限位：文件本身落在用户目录下，这里**什么也不做**
///    （要更严只能上 ACL，超出本项目的需要）。
pub fn restrict_file(path: &str) {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt as _;
        let _ = std::fs::set_permissions(path, std::fs::Permissions::from_mode(0o600));
    }
    #[cfg(not(unix))]
    {
        let _ = path;
    }
}

// ── 平台实现 ────────────────────────────────────────────────────────────

#[cfg(unix)]
mod platform {
    /// `localtime_r` 的 `tm_gmtoff`（Linux 与 macOS 都有这个字段）。
    pub fn local_offset_secs(ts: f64) -> i64 {
        let secs = ts as libc::time_t;
        let mut tm: libc::tm = unsafe { std::mem::zeroed() };
        // SAFETY: localtime_r 只写我们栈上的 tm。
        let ret = unsafe { libc::localtime_r(&secs, &mut tm) };
        if ret.is_null() {
            return 0; // 拿不到时区 ⇒ 按 UTC（不让时间戳把 /health 搞崩）
        }
        tm.tm_gmtoff as i64
    }

    #[cfg(target_os = "linux")]
    pub fn proc_uptime() -> Option<f64> {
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

    #[cfg(not(target_os = "linux"))]
    pub fn proc_uptime() -> Option<f64> {
        None
    }

    pub fn init_console() {}
}

#[cfg(windows)]
mod platform {
    //! Windows 只用到 kernel32 的四个函数；手写声明比引 `windows-sys` 便宜
    //! （本项目依赖纪律：只加文档 §6.5 表里列过的 crate）。

    #[repr(C)]
    #[derive(Default)]
    struct SystemTime {
        year: u16,
        month: u16,
        day_of_week: u16,
        day: u16,
        hour: u16,
        minute: u16,
        second: u16,
        milliseconds: u16,
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn SystemTimeToTzSpecificLocalTime(
            tz_info: *const core::ffi::c_void,
            utc: *const SystemTime,
            local: *mut SystemTime,
        ) -> i32;
        fn GetConsoleMode(handle: *mut core::ffi::c_void, mode: *mut u32) -> i32;
        fn GetStdHandle(which: u32) -> *mut core::ffi::c_void;
        fn SetConsoleMode(handle: *mut core::ffi::c_void, mode: u32) -> i32;
        fn SetConsoleOutputCP(cp: u32) -> i32;
        fn SetConsoleCP(cp: u32) -> i32;
    }

    const STD_OUTPUT_HANDLE: u32 = -11i32 as u32;
    const ENABLE_VIRTUAL_TERMINAL_PROCESSING: u32 = 0x0004;
    const CP_UTF8: u32 = 65001;

    pub fn local_offset_secs(ts: f64) -> i64 {
        let utc = super::utc_parts(ts);
        let in_st = SystemTime {
            year: utc.year as u16,
            month: utc.month as u16,
            day_of_week: 0,
            day: utc.day as u16,
            hour: utc.hour as u16,
            minute: utc.minute as u16,
            second: utc.second as u16,
            milliseconds: 0,
        };
        let mut out = SystemTime::default();
        // SAFETY: 两个指针都指向我们自己栈上的 SYSTEMTIME；null TZ = 当前时区。
        let ok = unsafe { SystemTimeToTzSpecificLocalTime(std::ptr::null(), &in_st, &mut out) };
        if ok == 0 {
            return 0;
        }
        let local = super::Civil {
            year: out.year as i64,
            month: out.month as u32,
            day: out.day as u32,
            hour: out.hour as u32,
            minute: out.minute as u32,
            second: out.second as u32,
        };
        super::epoch_from_civil(&local) - ts as i64
    }

    pub fn proc_uptime() -> Option<f64> {
        None
    }

    pub fn init_console() {
        // SAFETY: 这些调用只改本进程的控制台状态，失败也无害（重定向时 GetConsoleMode 直接失败）。
        unsafe {
            let h = GetStdHandle(STD_OUTPUT_HANDLE);
            let mut mode: u32 = 0;
            if !h.is_null() && GetConsoleMode(h, &mut mode) != 0 {
                SetConsoleMode(h, mode | ENABLE_VIRTUAL_TERMINAL_PROCESSING);
                SetConsoleOutputCP(CP_UTF8);
                SetConsoleCP(CP_UTF8);
            }
        }
    }
}

#[cfg(not(any(unix, windows)))]
mod platform {
    pub fn local_offset_secs(_ts: f64) -> i64 {
        0
    }
    pub fn proc_uptime() -> Option<f64> {
        None
    }
    pub fn init_console() {}
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn civil_roundtrip_known_dates() {
        assert_eq!(civil_from_days(0), (1970, 1, 1));
        assert_eq!(days_from_civil(1970, 1, 1), 0);
        assert_eq!(days_from_civil(2000, 3, 1), 11_017);
        assert_eq!(civil_from_days(11_017), (2000, 3, 1));
        // 闰日
        assert_eq!(days_from_civil(2024, 2, 29), 19_782);
        assert_eq!(civil_from_days(19_782), (2024, 2, 29));
        // 1970 之前
        let (y, m, d) = civil_from_days(-1);
        assert_eq!((y, m, d), (1969, 12, 31));
        assert_eq!(days_from_civil(1969, 12, 31), -1);
    }

    #[test]
    fn utc_parts_matches_known_epochs() {
        assert_eq!(
            utc_parts(0.0),
            Civil {
                year: 1970,
                month: 1,
                day: 1,
                hour: 0,
                minute: 0,
                second: 0
            }
        );
        assert_eq!(utc_parts(1_700_000_000.0).stamp(), "2023-11-14 22:13:20");
    }

    #[test]
    fn offset_formatting_is_pure() {
        assert_eq!(stamp_with_offset(0.0, 0), "1970-01-01 00:00:00");
        assert_eq!(stamp_with_offset(0.0, 8 * 3600), "1970-01-01 08:00:00");
        assert_eq!(stamp_with_offset(0.0, -5 * 3600), "1969-12-31 19:00:00");
    }

    #[test]
    fn home_dir_prefers_home_then_userprofile() {
        let home = |k: &str| -> Option<String> {
            match k {
                "HOME" => None,
                "USERPROFILE" => Some("/users/torin".to_owned()),
                _ => None,
            }
        };
        assert_eq!(
            home_dir_from(&home).as_deref(),
            Some("/users/torin"),
            "Windows 只有 USERPROFILE 时必须能取到"
        );
        let both = |k: &str| -> Option<String> {
            match k {
                "HOME" => Some("/home/torin".to_owned()),
                "USERPROFILE" => Some("/users/torin".to_owned()),
                _ => None,
            }
        };
        assert_eq!(home_dir_from(&both).as_deref(), Some("/home/torin"));
    }

    #[test]
    fn replace_file_overwrites() {
        let dir = std::env::temp_dir().join(format!(
            "polymas-sys-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let a = dir.join("a.txt");
        let b = dir.join("b.txt");
        std::fs::write(&a, "new").unwrap();
        std::fs::write(&b, "old").unwrap();
        replace_file(a.to_str().unwrap(), b.to_str().unwrap()).unwrap();
        assert_eq!(std::fs::read_to_string(&b).unwrap(), "new");
        assert!(!a.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }
}
