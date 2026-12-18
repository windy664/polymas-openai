//! 命令行参数与路径。

use std::path::PathBuf;

// ── 开关 ─────────────────────────────────────────────────────────────────

#[derive(Clone, Copy, PartialEq)]
pub(crate) enum ColorMode {
    Auto,
    Always,
    Never,
}

pub(crate) struct Opts {
    pub(crate) log: PathBuf,
    pub(crate) trace: Option<PathBuf>,
    pub(crate) once: bool,
    pub(crate) last: usize,
    pub(crate) errors: bool,
    pub(crate) color: ColorMode,
    pub(crate) full: bool,
    /// `--level`：all / error / warn / slow / tools，可逗号组合（空 = all）。
    pub(crate) levels: Vec<String>,
    /// `--slow-ms`：`--level slow` 的阈值（默认 30s，与耗时配色一致）。
    pub(crate) slow_ms: i64,
}

pub(crate) fn home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

pub(crate) fn default_log() -> PathBuf {
    home().join(".local/share/polymas-openai/requests.jsonl")
}

pub(crate) fn default_trace() -> PathBuf {
    home().join(".local/share/polymas-openai/trace")
}

pub const USAGE: &str = "\
用法: polymas log [选项]

选项:
  --log PATH            请求日志（默认 ~/.local/share/polymas-openai/requests.jsonl）
  --once                不跟随，打印完就退出
  --follow              跟随（默认）
  --last N              先打印最后 N 条
  --errors              只看失败的（= --level warn）
  --level LIST          all|error|warn|slow|tools|ok，可逗号组合（如 warn,tools）
  --slow-ms N           --level slow 的阈值（默认 30000）
  --trace [DIR]         看上游全文（默认 ~/.local/share/polymas-openai/trace）
  --full                trace 模式打印全文（默认头 400 + 尾 220 字）
  --color auto|always|never
  -h, --help            显示本帮助
";

pub(crate) fn parse(args: &[String]) -> Result<Opts, String> {
    let mut o = Opts {
        log: default_log(),
        trace: None,
        once: false,
        last: 0,
        errors: false,
        color: ColorMode::Auto,
        full: false,
        levels: Vec::new(),
        slow_ms: 30_000,
    };
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--log" => {
                i += 1;
                o.log = PathBuf::from(args.get(i).ok_or("--log 需要一个路径")?);
            }
            "--once" => o.once = true,
            "--follow" => o.once = false,
            "--last" => {
                i += 1;
                o.last = args
                    .get(i)
                    .and_then(|s| s.parse().ok())
                    .ok_or("--last 需要一个数字")?;
            }
            "--errors" => o.errors = true,
            "--level" => {
                i += 1;
                let v = args
                    .get(i)
                    .ok_or("--level 需要 all|error|warn|slow|tools")?;
                o.levels = v
                    .split(',')
                    .map(|x| x.trim().to_lowercase())
                    .filter(|x| !x.is_empty())
                    .collect();
                for lv in &o.levels {
                    if !matches!(
                        lv.as_str(),
                        "all" | "error" | "warn" | "slow" | "tools" | "ok"
                    ) {
                        return Err(format!(
                            "--level 不认：{lv}（all|error|warn|slow|tools|ok）"
                        ));
                    }
                }
            }
            "--slow-ms" => {
                i += 1;
                o.slow_ms = args
                    .get(i)
                    .and_then(|s| s.parse().ok())
                    .ok_or("--slow-ms 需要一个数字（毫秒）")?;
            }
            "--trace" => {
                // 可选目录：下一个参数不以 - 开头就当成目录
                if let Some(next) = args.get(i + 1).filter(|s| !s.starts_with('-')) {
                    o.trace = Some(PathBuf::from(next));
                    i += 1;
                } else {
                    o.trace = Some(default_trace());
                }
            }
            "--full" => o.full = true,
            "--color" => {
                i += 1;
                o.color = match args.get(i).map(String::as_str) {
                    Some("always") => ColorMode::Always,
                    Some("never") => ColorMode::Never,
                    Some("auto") | None => ColorMode::Auto,
                    Some(other) => {
                        return Err(format!("--color 只认 auto|always|never（收到 {other}）"));
                    }
                };
            }
            "-h" | "--help" => return Err(String::new()),
            other => return Err(format!("未知参数：{other}")),
        }
        i += 1;
    }
    Ok(o)
}

pub(crate) fn color_on(mode: ColorMode) -> bool {
    match mode {
        ColorMode::Always => true,
        ColorMode::Never => false,
        // SAFETY: isatty 只读 fd 状态。
        ColorMode::Auto => unsafe { libc::isatty(1) == 1 },
    }
}
