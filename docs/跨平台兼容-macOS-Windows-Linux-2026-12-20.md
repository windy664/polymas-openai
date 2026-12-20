# 跨平台兼容：macOS / Windows / Linux（2026-12-20）

用户要求：「让整个 Rust 程序兼容 macOS、Windows、Linux」。

## 一、原则：平台差异只允许出现在 `src/sys/`

- 业务模块**不许**直接 `libc::`、不许写 `#[cfg(target_os = …)]`、不许 `use std::os::unix`。
- 全部集中在 `src/sys/mod.rs`：
  | 能力 | Linux | macOS | Windows |
  |---|---|---|---|
  | epoch ⇄ 年月日 | 纯 Rust（Hinnant `civil_from_days` / `days_from_civil`） | 同左 | 同左 |
  | 本地时区偏移 | `libc::localtime_r` 的 `tm_gmtoff` | 同左 | `kernel32!SystemTimeToTzSpecificLocalTime`（自动处理夏令时） |
  | 进程已运行秒数 | `/proc/uptime` + `/proc/self/stat`（精确） | 入口处 `mark_process_start()` 记的墙上时间 | 同 macOS |
  | stdout 是否终端 | `std::io::IsTerminal` | 同左 | 同左 |
  | 控制台 UTF-8 / ANSI | 无需处理 | 无需处理 | `SetConsoleOutputCP(65001)` + `ENABLE_VIRTUAL_TERMINAL_PROCESSING` |
  | 家目录 | `HOME` | `HOME` | `HOME` → `USERPROFILE` → `HOMEDRIVE`+`HOMEPATH` |
  | 覆盖写改名 | 原子 `rename` | 同左 | 目标存在时先删再改（Windows 的 `rename` 不允许覆盖） |
  | 文件收紧 0600 | `chmod` | 同左 | 无操作（文件在用户目录下；要更严需 ACL） |

## 二、这次消掉的硬编码

- 四处 `libc::localtime_r` / `gmtime_r`：`runtime/fresh.rs`、`log/rotate.rs`、`server/chat.rs`
  ⇒ 改成 `sys::stamp_local` / `sys::stamp_with_offset` / `sys::date_local`（纯 Rust civil 换算）。
- `libc::isatty`（`logview/args.rs`）⇒ `std::io::IsTerminal`。
- `libc` 依赖从 `[dependencies]` 挪到 `[target.'cfg(unix)'.dependencies]`（Windows 不再编译它）。
- `HOME` 唯一来源（5 处）⇒ `sys::home_dir_from`（含 Windows 的 `USERPROFILE`）。
- `std::fs::rename`（5 处）⇒ `sys::replace_file`（Windows 可覆盖）。
- `chmod 0600`（2 处）⇒ `sys::restrict_file`。
- 判据里写死的 `/tmp/opencode/...` ⇒ `std::env::temp_dir()`。

## 三、验证

- `cargo fmt --all -- --check` / `cargo clippy --all-targets -- -D warnings` / `cargo test --all-targets`
  在 **Linux（ubuntu-latest）** 由 `rust` 作业跑；
- `.github/workflows/tests.yml` 新增 **`cross_platform`** 作业：`macos-latest` + `windows-latest`
  上跑同一组三条命令（真编 + 真跑判据）。这是「三平台兼容」的机械证明。
- `src/sys` 自带 5 条判据（civil 往返、已知 epoch、固定偏移格式、HOME 选择顺序、覆盖改名）。

## 四、已知边界（不是 bug，写清楚免得误解）

1. **自愈定时器 `/health` 的 `code_fresh` 只有 Linux 精确**：macOS/Windows 用入口处记的启动时刻
   （差几毫秒），且生产自愈本来就是 systemd 用户单元的 Linux 专属装置。
2. **sidecar 续期要外部命令**：`ssh`（三平台都有 OpenSSH）与远端 `docker exec`，命令内容本身是 Linux 容器里的。
3. **0600 在 Windows 上不生效**（见上表），凭证文件仍落在用户目录下。
4. **`src_dir` 是编译期的 `CARGO_MANIFEST_DIR`**：`code_fresh` 是开发机 / 影子期判据；
   部署到别的机器时它指向构建机的路径（三平台一致的行为，与 Linux 现状相同）。
