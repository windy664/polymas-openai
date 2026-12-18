//! 显示宽度 / 颜色 / 取值小工具。

pub(crate) const RESET: &str = "\x1b[0m";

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

pub(crate) struct Painter {
    pub(crate) on: bool,
}

impl Painter {
    pub(crate) fn c(&self, text: &str, code: &str) -> String {
        if self.on {
            format!("\x1b[{code}m{text}{RESET}")
        } else {
            text.to_owned()
        }
    }
}

pub(crate) fn scale(n: i64) -> String {
    if n >= 10_000 {
        format!("{:.1}万", n as f64 / 10_000.0)
    } else {
        n.to_string()
    }
}

pub(crate) fn kfmt(n: i64) -> String {
    if n >= 1_000 {
        format!("{:.1}k", n as f64 / 1000.0)
    } else {
        n.to_string()
    }
}

// 取值口径统一（2026-12-18 重构 P3）：不再各模块各写一份。
pub(crate) use crate::protocol::pyval_ext::{
    bool_of as b_of, f64_of as f_of, i64_of as i_of, str_of as s_of,
};

pub(crate) fn hhmmss(ts: f64) -> String {
    let s = crate::server::chat::now_stamp(ts);
    // "YYYY-MM-DD HH:MM:SS" ⇒ "HH:MM:SS"
    s.get(11..19).unwrap_or("??:??:??").to_owned()
}

pub(crate) fn secs(v: Option<f64>) -> String {
    match v {
        Some(x) if x != 0.0 => format!("{:5.1}", x / 1000.0),
        _ => "    -".to_owned(),
    }
}
