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

## 四、CI 三平台实测抓到的（都是真的，不是「平台怪癖」）

| # | 症状 | 根因 | 修法 |
|---|---|---|---|
| 1 | 三平台全红：`tier_path_home_empty` 得到 `<HOME>/...`（进程家目录） | 我把「HOME 显式为空串」也当成「HOME 缺失」 | HOME **存在就原样用**（含空串），只有缺失才找 `USERPROFILE` |
| 2 | Windows 红：`tr_rotate_dir` 只剩 `{"upstream.jsonl":"!DIR"}` | 目录 `len()`：POSIX ≈4096、Windows = 0 ⇒ 判据走进「不轮转」分支 | 测试桩 `RtFsIo::getsize` 把目录归一成 POSIX 口径（生产只写普通文件） |
| 3 | 三个变异分片各 1 个「崩溃(锚点不唯一)」 | 变异锚点还写着重构前的 `libc` / `pad2` / `match env.get("HOME")` | 锚点跟到 `crate::sys::*` 与新分支；确认仍唯一命中、仍能被判据判红 |
| 4 | Windows 红：`0050/no_repair` 正文 1105 ≠ 1104 | Windows runner 默认 `core.autocrlf=true` ⇒ checkout 把语料 LF 变 CRLF | 加 `.gitattributes`：`* text=auto eol=lf`（本地把该文件转 CRLF 已复现同一报错） |
| 5 | Windows 红：`append-new-dirs` 文件集合不一致 | `strip_prefix` 后的相对路径在 Windows 带 `\` | 快照统一 `.replace('\\', "/")`（与 `fresh::walk` 同口径） |
| 6 | 变异分片 5 基线不绿：`pruning_keeps_the_newest_n` 左空 | 临时目录名只用 `pid+nanos`，并行测试拿到同一纳秒 ⇒ 互相 `remove_dir_all` | 临时目录名加进程内原子序号 |

> 教训与「判据纪律」同族：**判据里的临时目录 / 路径分隔符 / 换行 / 目录大小都是被测对象的一部分**，
> 平台一变就露出来；能本地复现的就本地复现（第 4 条），不能的就靠 CI matrix。

## 五、已知边界（不是 bug，写清楚免得误解）
1. **自愈定时器 `/health` 的 `code_fresh` 只有 Linux 精确**：macOS/Windows 用入口处记的启动时刻
   （差几毫秒），且生产自愈本来就是 systemd 用户单元的 Linux 专属装置。
2. **sidecar 续期要外部命令**：`ssh`（三平台都有 OpenSSH）与远端 `docker exec`，命令内容本身是 Linux 容器里的。
3. **0600 在 Windows 上不生效**（见上表），凭证文件仍落在用户目录下。
4. **`src_dir` 是编译期的 `CARGO_MANIFEST_DIR`**：`code_fresh` 是开发机 / 影子期判据；
   部署到别的机器时它指向构建机的路径（三平台一致的行为，与 Linux 现状相同）。
