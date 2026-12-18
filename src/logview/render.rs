//! 请求摘要 / trace 渲染。

use super::*;
use crate::protocol::pyjson::PyVal;

/// 表头（列宽与 `fmt_line` 逐列一致）。
pub(crate) fn header(p: &Painter) -> String {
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
pub(crate) fn render_line(v: &PyVal, p: &Painter) -> String {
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
        let names = match crate::protocol::pyval_ext::get(v, "tool_names").and_then(PyVal::as_list)
        {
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

pub(crate) fn kind_style(kind: &str) -> (&'static str, &'static str, &'static str) {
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

pub(crate) fn clip(text: &str, head: usize, tail: usize) -> String {
    let n = text.chars().count();
    if n <= head + tail {
        return text.to_owned();
    }
    let h: String = text.chars().take(head).collect();
    let t: String = text.chars().skip(n - tail).collect();
    format!("{h}\n│ …（中略 {} 字）…\n│ {t}", n - head - tail)
}

pub(crate) fn render_trace(v: &PyVal, p: &Painter, full: bool) -> String {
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
