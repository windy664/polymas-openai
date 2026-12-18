//! `polymas log` —— 网关日志查看器（Rust 版，替代 `tools/watch_log.py` 的主视图）。
//!
//! ⭐ 为什么放进二进制（2026-12-18 用户要求）：
//!   网关是 Rust，日志也是它自己写的；看日志却要另跑一个 Python 脚本
//!   ⇒ 「里面到底有没有 CLI」说不清。现在 `polymas log` 就是那个 CLI。
//!
//! 用法：
//!   polymas log                      # 跟随（默认），等价 tail -f + 渲染
//!   polymas log --once --last 20     # 只看最后 20 条
//!   polymas log --errors             # 只看失败的
//!   polymas log --trace              # 看上游全文（入站/提问/思考/答复/空答复留痕）
//!   polymas log --color always       # 强制上色（管道里也能看）
//!
//! ⚠️ 只读 JSONL，不碰网关状态（与 `watch_log.py` 完全同源、可互换）。

use std::io::{Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::protocol::pyjson::{PyVal, py_loads};

const RESET: &str = "\x1b[0m";

// ── 开关 ─────────────────────────────────────────────────────────────────

#[derive(Clone, Copy, PartialEq)]
enum ColorMode {
    Auto,
    Always,
    Never,
}

struct Opts {
    log: PathBuf,
    trace: Option<PathBuf>,
    once: bool,
    last: usize,
    errors: bool,
    color: ColorMode,
    full: bool,
    /// `--level`：all / error / warn / slow / tools，可逗号组合（空 = all）。
    levels: Vec<String>,
    /// `--slow-ms`：`--level slow` 的阈值（默认 30s，与耗时配色一致）。
    slow_ms: i64,
}

fn home() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."))
}

fn default_log() -> PathBuf {
    home().join(".local/share/polymas-openai/requests.jsonl")
}

fn default_trace() -> PathBuf {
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

fn parse(args: &[String]) -> Result<Opts, String> {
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

fn color_on(mode: ColorMode) -> bool {
    match mode {
        ColorMode::Always => true,
        ColorMode::Never => false,
        // SAFETY: isatty 只读 fd 状态。
        ColorMode::Auto => unsafe { libc::isatty(1) == 1 },
    }
}

// ── 显示宽度（中文/全角算 2）────────────────────────────────────────────

/// 单个字符的终端显示宽度（East Asian Width 的 W/F ⇒ 2）。
pub fn char_width(c: char) -> usize {
    let u = c as u32;
    // 组合符（Unicode Mn/Me/Mc 的大致区间）不占位
    if (0x0300..=0x036F).contains(&u)
        || (0x1AB0..=0x1AFF).contains(&u)
        || (0x20D0..=0x20FF).contains(&u)
        || (0xFE20..=0xFE2F).contains(&u)
    {
        return 0;
    }
    let wide = (0x1100..=0x115F).contains(&u)          // 韩文字母
        || (0x2E80..=0x303E).contains(&u)              // CJK 部首/标点
        || (0x3041..=0x33FF).contains(&u)              // 假名/注音/CJK 兼容
        || (0x3400..=0x4DBF).contains(&u)              // CJK 扩展 A
        || (0x4E00..=0x9FFF).contains(&u)              // CJK 基本区
        || (0xA000..=0xA4CF).contains(&u)              // 彝文
        || (0xAC00..=0xD7A3).contains(&u)              // 韩文音节
        || (0xF900..=0xFAFF).contains(&u)              // CJK 兼容表意
        || (0xFE30..=0xFE4F).contains(&u)              // CJK 兼容形式
        || (0xFF00..=0xFF60).contains(&u)              // 全角 ASCII
        || (0xFFE0..=0xFFE6).contains(&u)              // 全角符号
        || (0x1F300..=0x1F64F).contains(&u)            // emoji
        || (0x1F900..=0x1F9FF).contains(&u)
        || (0x20000..=0x3FFFD).contains(&u); // CJK 扩展 B+
    if wide { 2 } else { 1 }
}

/// 字符串的**可见**显示宽度（跳过 ANSI SGR 转义序列）。
///
/// ⭐ 2026-12-18：上色后的字符串里含 `\x1b[36m`；按字符数算宽度会把
///   转义码当成可见字符 ⇒ 有颜色的行全部错位（Python 版也有同样的问题）。
pub fn display_width(s: &str) -> usize {
    let mut w = 0;
    let mut it = s.chars();
    while let Some(c) = it.next() {
        if c == '\x1b' {
            // CSI：ESC [ ... 终止字节（SGR 里是 'm'）
            if it.next() == Some('[') {
                for t in it.by_ref() {
                    if ('@'..='~').contains(&t) {
                        break;
                    }
                }
            }
            continue;
        }
        w += char_width(c);
    }
    w
}

/// 截到 `width` 显示列（超出用 `…`）；ANSI 转义**原样保留、不占宽度**。
pub fn truncate(s: &str, width: usize) -> String {
    if display_width(s) <= width {
        return s.to_owned();
    }
    let mut out = String::new();
    let mut w = 0;
    let mut it = s.chars();
    let mut cut = false;
    while let Some(ch) = it.next() {
        if ch == '\x1b' {
            out.push(ch);
            let mut seq = String::new();
            if it.next() == Some('[') {
                out.push('[');
                for t in it.by_ref() {
                    out.push(t);
                    if ('@'..='~').contains(&t) {
                        break;
                    }
                }
            }
            let _ = &mut seq;
            continue;
        }
        let cw = char_width(ch);
        if w + cw > width.saturating_sub(1) {
            cut = true;
            break;
        }
        out.push(ch);
        w += cw;
    }
    if cut {
        out.push('…');
    }
    out
}

/// 按显示宽度补齐（`right=true` ⇒ 右对齐）。
pub fn pad(s: &str, width: usize, right: bool) -> String {
    let s = truncate(s, width);
    let gap = width.saturating_sub(display_width(&s));
    if right {
        format!("{}{}", " ".repeat(gap), s)
    } else {
        format!("{}{}", s, " ".repeat(gap))
    }
}

// ── 颜色 ─────────────────────────────────────────────────────────────────

struct Painter {
    on: bool,
}

impl Painter {
    fn c(&self, text: &str, code: &str) -> String {
        if self.on {
            format!("\x1b[{code}m{text}{RESET}")
        } else {
            text.to_owned()
        }
    }
}

fn scale(n: i64) -> String {
    if n >= 10_000 {
        format!("{:.1}万", n as f64 / 10_000.0)
    } else {
        n.to_string()
    }
}

fn kfmt(n: i64) -> String {
    if n >= 1_000 {
        format!("{:.1}k", n as f64 / 1000.0)
    } else {
        n.to_string()
    }
}

/// 取字典里的键（不是字典/没有该键 ⇒ None）。
fn get<'a>(v: &'a PyVal, key: &str) -> Option<&'a PyVal> {
    v.as_dict().and_then(|d| d.get(key))
}

fn s_of(v: &PyVal, key: &str) -> String {
    match get(v, key) {
        Some(PyVal::Str(s)) => s.clone(),
        Some(PyVal::None) | None => String::new(),
        Some(other) => crate::protocol::pystr::py_str(other),
    }
}

fn i_of(v: &PyVal, key: &str) -> i64 {
    match get(v, key) {
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().map(|f| f as i64).unwrap_or(0),
        Some(PyVal::Bool(b)) => i64::from(*b),
        Some(PyVal::Str(s)) => s.parse().unwrap_or(0),
        _ => 0,
    }
}

fn f_of(v: &PyVal, key: &str) -> Option<f64> {
    match get(v, key) {
        Some(PyVal::Num(n)) => n.raw.parse().ok(),
        Some(PyVal::Str(s)) => s.parse().ok(),
        _ => None,
    }
}

/// 真值（日志里 `proto_broken` 可能是 0/1 也可能是 bool）。
fn b_of(v: &PyVal, key: &str) -> bool {
    match get(v, key) {
        Some(PyVal::Bool(b)) => *b,
        Some(PyVal::Num(n)) => n.raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(false),
        Some(PyVal::Str(s)) => !s.is_empty() && s != "0",
        _ => false,
    }
}

fn hhmmss(ts: f64) -> String {
    let s = crate::server::chat::now_stamp(ts);
    // "YYYY-MM-DD HH:MM:SS" ⇒ "HH:MM:SS"
    s.get(11..19).unwrap_or("??:??:??").to_owned()
}

fn secs(v: Option<f64>) -> String {
    match v {
        Some(x) if x != 0.0 => format!("{:5.1}", x / 1000.0),
        _ => "    -".to_owned(),
    }
}

/// 表头（列宽与 `fmt_line` 逐列一致）。
fn header(p: &Painter) -> String {
    let widths = [10usize, 7, 6, 6, 8, 5, 5, 6, 52];
    let labels = [
        "时间 ✓",
        "耗时",
        "首字",
        "思考",
        "上下文",
        "in",
        "out",
        "思考字",
        "模型 → 上游",
    ];
    widths
        .iter()
        .zip(labels)
        .enumerate()
        .map(|(i, (w, label))| p.c(&pad(label, *w, (1..=7).contains(&i)), "90"))
        .collect::<Vec<_>>()
        .join(" │ ")
}

/// 一行请求摘要（失败时追加一行原因）。
fn render_line(v: &PyVal, p: &Painter) -> String {
    let model = {
        let m = s_of(v, "model");
        if m.is_empty() { "-".to_owned() } else { m }
    };
    let up = {
        let u = s_of(v, "upstream");
        if u.is_empty() { "-".to_owned() } else { u }
    };
    let ms = i_of(v, "ms");
    let ok = i_of(v, "ok") != 0;
    let pc = i_of(v, "prompt_chars");

    let tcol = if ms >= 60_000 {
        "31"
    } else if ms >= 30_000 {
        "33"
    } else {
        "32"
    };
    let sev = severity(v);
    let mark = match sev {
        Sev::Ok => p.c("✓", "32"),
        Sev::Warn => p.c("⚠", "33"),
        Sev::Error => p.c("✗", "31"),
    };
    let _ = ok;

    let pair = if model == up {
        p.c(&model, "90")
    } else {
        format!(
            "{}{}{}",
            p.c(&model, "90"),
            p.c(" → ", "90"),
            p.c(&up, "36")
        )
    };

    let cells = vec![
        format!(
            "{} {}",
            p.c(&hhmmss(f_of(v, "ts").unwrap_or(0.0)), "90"),
            mark
        ),
        p.c(&format!("{:6.1}s", ms as f64 / 1000.0), tcol),
        format!("{} ", p.c(&secs(f_of(v, "first_r_ms")), "33")),
        format!("{} ", p.c(&secs(f_of(v, "think_ms")), "35")),
        p.c(&pad(&(scale(pc) + "字"), 8, true), "90"),
        p.c(&pad(&kfmt(i_of(v, "tokens_in")), 5, true), "90"),
        p.c(
            &pad(&kfmt(i_of(v, "tokens_out")), 5, true),
            if i_of(v, "tokens_out") != 0 {
                "32"
            } else {
                "90"
            },
        ),
        p.c(&pad(&scale(i_of(v, "reasoning_chars")), 6, true), "35"),
        pad(&pair, 52, false),
    ];

    let mut marks: Vec<String> = Vec::new();
    if i_of(v, "tool_calls") != 0 {
        marks.push(p.c(&format!("⚙{}", i_of(v, "tool_calls")), "36"));
    }
    if i_of(v, "ct") != 0 {
        marks.push(p.c("ⓘ游标", "36"));
    }
    if i_of(v, "auto") == 2 {
        marks.push(p.c("⇄接管", "31"));
    }
    if b_of(v, "proto_broken") {
        let shape = {
            let s = s_of(v, "proto_shape");
            if s.is_empty() { "?".to_owned() } else { s }
        };
        let names = match get(v, "tool_names").and_then(PyVal::as_list) {
            Some(a) => a
                .iter()
                .map(|x| x.as_str().unwrap_or("").to_owned())
                .collect::<Vec<_>>()
                .join(","),
            None => String::new(),
        };
        marks.push(p.c(
            &format!(
                "⚠协议[{}{}]",
                shape,
                if names.is_empty() {
                    String::new()
                } else {
                    format!("/{names}")
                }
            ),
            "31",
        ));
    }
    if b_of(v, "truncated") {
        marks.push(p.c("✂截断", "33"));
    }
    if b_of(v, "loose_json") {
        marks.push(p.c("~宽松JSON", "33"));
    }

    let mut line = cells.join(" │ ");
    if !marks.is_empty() {
        line.push_str("  ");
        line.push_str(&marks.join(" "));
    }
    if !ok {
        let err = {
            let e = s_of(v, "error");
            if e.is_empty() { s_of(v, "status") } else { e }
        };
        let err: String = err.chars().take(150).collect();
        line.push('\n');
        let (tag, col) = if sev == Sev::Warn {
            ("WARN", "33")
        } else {
            ("FAIL", "31")
        };
        line.push_str(&p.c(&format!("      └─ {tag} {err}"), col));
    }
    line
}

// ── trace ────────────────────────────────────────────────────────────────

fn kind_style(kind: &str) -> (&'static str, &'static str, &'static str) {
    match kind {
        "incoming" => ("⇥", "36", "入站"),
        "question" => ("?", "33", "网关提问"),
        "reasoning" => ("∴", "35", "思考"),
        "answer" => ("✓", "32", "答复"),
        "retry" => ("↻", "33", "重试"),
        "upstream_raw" => ("▣", "31", "上游原始响应（空答复留痕）"),
        _ => ("•", "90", "其它"),
    }
}

fn clip(text: &str, head: usize, tail: usize) -> String {
    let n = text.chars().count();
    if n <= head + tail {
        return text.to_owned();
    }
    let h: String = text.chars().take(head).collect();
    let t: String = text.chars().skip(n - tail).collect();
    format!("{h}\n│ …（中略 {} 字）…\n│ {t}", n - head - tail)
}

fn render_trace(v: &PyVal, p: &Painter, full: bool) -> String {
    let kind = s_of(v, "kind");
    let (icon, col, label) = kind_style(&kind);
    let text = s_of(v, "text");
    let len = {
        let l = i_of(v, "len");
        if l != 0 {
            l
        } else {
            text.chars().count() as i64
        }
    };
    let mut out = vec![format!(
        "{} {}  {} {}  {} 字",
        p.c("━━", col),
        p.c(&hhmmss(f_of(v, "ts").unwrap_or(0.0)), "90"),
        p.c(icon, col),
        p.c(label, col),
        len
    )];
    if kind == "upstream_raw" {
        out.push(format!(
            "│ 形状: status={} bytes={} events={} content-type={}{}",
            i_of(v, "status"),
            i_of(v, "bytes"),
            i_of(v, "events"),
            {
                let ct = s_of(v, "content_type");
                if ct.is_empty() {
                    "(空)".to_owned()
                } else {
                    ct
                }
            },
            if b_of(v, "head_truncated") {
                " ［头部可能被截断］"
            } else {
                ""
            }
        ));
        let body: String = text
            .chars()
            .take(if full { usize::MAX } else { 400 })
            .collect();
        out.push(format!(
            "│ 原文: {}",
            body.replace('\r', "\\r").replace('\n', "\\n")
        ));
        return out.join("\n");
    }
    let body = if full {
        text.clone()
    } else {
        clip(&text, 400, 220)
    };
    out.extend(body.split('\n').map(|ln| format!("│ {ln}")));
    out.join("\n")
}

// ── 文件读取 / 跟随 ─────────────────────────────────────────────────────

fn file_for(o: &Opts) -> PathBuf {
    match &o.trace {
        Some(d) => d.join("upstream.jsonl"),
        None => o.log.clone(),
    }
}

struct Tail {
    f: std::fs::File,
    buf: Vec<u8>,
    pos: u64,
}

impl Tail {
    fn open(path: &Path) -> Result<Self, String> {
        let mut f =
            std::fs::File::open(path).map_err(|e| format!("打不开 {}：{e}", path.display()))?;
        let pos = f.seek(SeekFrom::Start(0)).map_err(|e| e.to_string())?;
        Ok(Self {
            f,
            buf: Vec::new(),
            pos,
        })
    }

    /// ⇒ 新读到的完整行（半行留在缓冲里）。
    fn poll(&mut self) -> Vec<String> {
        let mut chunk = Vec::new();
        if let Ok(n) = self.f.read_to_end(&mut chunk) {
            if n == 0 {
                return Vec::new();
            }
            self.pos += n as u64;
            self.buf.extend_from_slice(&chunk);
        }
        let mut lines = Vec::new();
        while let Some(idx) = self.buf.iter().position(|b| *b == b'\n') {
            let raw: Vec<u8> = self.buf.drain(..=idx).collect();
            let s = String::from_utf8_lossy(&raw).trim_end().to_owned();
            if !s.is_empty() {
                lines.push(s);
            }
        }
        lines
    }
}

/// 一行请求的严重级（决定图标与颜色）。
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Sev {
    Ok,
    /// 网关/客户端**可解释**的非致命结果：客户端取消、熔断快速失败、
    /// 已拦截的半截工具调用（网关主动保护）。
    Warn,
    /// 真失败：上游空答复 / 超时 / 协议坏了没救回来。
    Error,
}

/// 判定严重级（`client_gone` 不是网关故障 ⇒ Warn）。
pub fn severity(v: &PyVal) -> Sev {
    if i_of(v, "ok") != 0 {
        return Sev::Ok;
    }
    let e = s_of(v, "error").to_lowercase();
    let status = i_of(v, "status");
    if e.starts_with("client_gone") || status == 429 {
        return Sev::Warn;
    }
    if e.contains("上游暂时不可用") || e.starts_with("truncated_tool_call") {
        return Sev::Warn;
    }
    Sev::Error
}

/// `--level` 过滤（`levels` 为空 = all）。
pub fn level_match(v: &PyVal, levels: &[String], slow_ms: i64) -> bool {
    if levels.is_empty() || levels.iter().any(|x| x == "all") {
        return true;
    }
    let sev = severity(v);
    let ms = i_of(v, "ms");
    levels.iter().any(|lv| match lv.as_str() {
        "error" => sev == Sev::Error,
        "warn" => matches!(sev, Sev::Warn | Sev::Error),
        "ok" => sev == Sev::Ok,
        "slow" => ms >= slow_ms,
        "tools" => i_of(v, "tool_calls") > 0,
        _ => true,
    })
}

fn wants(o: &Opts, v: &PyVal) -> bool {
    if o.trace.is_some() {
        return true;
    }
    if o.errors && i_of(v, "ok") != 0 {
        return false;
    }
    level_match(v, &o.levels, o.slow_ms)
}

fn show(o: &Opts, p: &Painter, line: &str) {
    let Ok(v) = py_loads(line) else {
        return;
    };
    if !wants(o, &v) {
        return;
    }
    let out = if o.trace.is_some() {
        render_trace(&v, p, o.full)
    } else {
        render_line(&v, p)
    };
    if !out.is_empty() {
        println!("{out}");
    }
}

fn legend(p: &Painter) -> String {
    p.c(
        "# ⚙工具 ⓘ游标 ⇄接管 ⚠协议 ✂截断 ~宽松JSON ｜ ✓成功 ⚠可解释 ✗真失败 ｜ 耗时 绿<30s 黄<60s 红≥60s ｜ --level error|warn|slow|tools",
        "90",
    )
}

/// CLI 入口：⇒ 退出码。
pub fn run(args: &[String]) -> i32 {
    let o = match parse(args) {
        Ok(o) => o,
        Err(e) if e.is_empty() => {
            print!("{USAGE}");
            return 0;
        }
        Err(e) => {
            eprintln!("{e}");
            print!("{USAGE}");
            return 2;
        }
    };
    let p = Painter {
        on: color_on(o.color),
    };
    let path = file_for(&o);
    if let Some(dir) = &o.trace {
        println!(
            "# {}   （Ctrl-C 退出）",
            dir.join("upstream.jsonl").display()
        );
    } else {
        println!("{}", header(&p));
        println!("{}", legend(&p));
    }
    let _ = std::io::stdout().flush();

    // ⭐ 2026-12-18（用户实测「--trace 像是没反应」）：
    //   trace 文件 160MB+，旧实现**先整份读进内存再打印** ⇒ 几秒无输出。
    //   现在按模式分流：
    //   · 跟随且没给 --last ⇒ **一行历史都不读**，直接从 EOF 开始（= tail -f）；
    //   · 给了 --last ⇒ 从文件**尾部倒着**只读够 N 行；
    //   · --once 且没给 --last ⇒ 从头**流式**打印（边读边出，不攒内存）。
    if o.last > 0 {
        for line in read_last_lines(&path, o.last) {
            show(&o, &p, &line);
        }
    } else if o.once {
        match stream_file(&path, |line| {
            show(&o, &p, line);
            let _ = std::io::stdout().flush();
        }) {
            Ok(()) => {}
            Err(e) => {
                eprintln!("{e}");
                return 1;
            }
        }
        return 0;
    }
    if o.once {
        return 0;
    }
    let mut tail = match Tail::open(&path) {
        Ok(t) => t,
        Err(e) => {
            eprintln!("{e}");
            return 1;
        }
    };
    loop {
        for line in tail.poll() {
            show(&o, &p, &line);
        }
        let _ = std::io::stdout().flush();
        std::thread::sleep(std::time::Duration::from_millis(300));
    }
}

/// 从文件尾部**倒着**读最后 `n` 行（大文件也不整份读；最多回退 64MB）。
pub fn read_last_lines(path: &Path, n: usize) -> Vec<String> {
    use std::io::Read as _;
    if n == 0 {
        return Vec::new();
    }
    let Ok(mut f) = std::fs::File::open(path) else {
        return Vec::new();
    };
    let Ok(size) = f.metadata().map(|m| m.len()) else {
        return Vec::new();
    };
    let mut buf: Vec<u8> = Vec::new();
    let mut pos = size;
    let mut newlines = 0usize;
    while pos > 0 && newlines <= n && buf.len() < 64 * 1024 * 1024 {
        let step = (256 * 1024).min(pos);
        pos -= step;
        if f.seek(SeekFrom::Start(pos)).is_err() {
            break;
        }
        let mut chunk = vec![0u8; step as usize];
        if f.read_exact(&mut chunk).is_err() {
            break;
        }
        newlines += chunk.iter().filter(|b| **b == b'\n').count();
        chunk.extend_from_slice(&buf);
        buf = chunk;
    }
    let text = String::from_utf8_lossy(&buf).into_owned();
    let mut lines: Vec<String> = text
        .split('\n')
        .map(str::trim_end)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .collect();
    // 读到的是文件中间 ⇒ 第一行可能是半行，丢掉
    if pos > 0 && !lines.is_empty() {
        lines.remove(0);
    }
    if lines.len() > n {
        lines.split_off(lines.len() - n)
    } else {
        lines
    }
}

/// 从头流式读（逐行回调），不把整个文件攒进内存。
pub fn stream_file<F: FnMut(&str)>(path: &Path, mut f: F) -> Result<(), String> {
    use std::io::{BufRead as _, BufReader};
    let file = std::fs::File::open(path).map_err(|e| format!("打不开 {}：{e}", path.display()))?;
    for line in BufReader::new(file).lines() {
        let line = line.map_err(|e| e.to_string())?;
        if !line.trim().is_empty() {
            f(&line);
        }
    }
    Ok(())
}

/// 判据用：只渲染、不读文件。
pub fn render_line_colored(v: &PyVal) -> String {
    render_line(v, &Painter { on: true })
}

/// 判据用：关闭颜色。
pub fn render_line_plain(v: &PyVal) -> String {
    render_line(v, &Painter { on: false })
}

/// 判据用：trace 渲染（关闭颜色）。
pub fn render_trace_plain(v: &PyVal, full: bool) -> String {
    render_trace(v, &Painter { on: false }, full)
}
