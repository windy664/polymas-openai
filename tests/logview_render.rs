//! 判据：`polymas log` 的渲染（宽度 / 对齐 / 颜色 / 失败原因 / 空答复留痕）。
//!
//! 2026-12-18 用户要求：日志查看器要在 Rust 二进制里，而且颜色与对齐要真的对。
use polymas::logview::{
    display_width, pad, render_line_colored, render_line_plain, render_trace_plain, truncate,
};
use polymas::protocol::pyjson::py_loads;

fn line(json: &str) -> polymas::protocol::pyjson::PyVal {
    py_loads(json).expect("fixture json")
}

fn strip_ansi(s: &str) -> String {
    let mut out = String::new();
    let mut it = s.chars();
    while let Some(c) = it.next() {
        if c == '\x1b' {
            if it.next() == Some('[') {
                for t in it.by_ref() {
                    if ('@'..='~').contains(&t) {
                        break;
                    }
                }
            }
            continue;
        }
        out.push(c);
    }
    out
}

#[test]
fn ansi_does_not_count_towards_width() {
    assert_eq!(display_width("网络"), 4);
    assert_eq!(
        display_width("\x1b[31m网络\x1b[0m"),
        4,
        "转义码被当成可见字符"
    );
    assert_eq!(display_width("abc"), 3);
}

#[test]
fn pad_is_display_width_not_char_count() {
    let p = pad("网络", 10, false);
    assert_eq!(display_width(&p), 10);
    assert_eq!(p, "网络      "); // 4 + 6 空格
    let r = pad("网络", 10, true);
    assert_eq!(display_width(&r), 10);
    assert!(r.starts_with("      "));
}

#[test]
fn truncate_keeps_ansi_and_marks_ellipsis() {
    let t = truncate("\x1b[36m这是一个很长的模型名字\x1b[0m", 8);
    assert!(t.contains('\x1b'), "转义被吃掉了");
    assert!(t.ends_with('…'));
    assert!(
        display_width(&t) <= 8,
        "截断后仍超宽：{}",
        display_width(&t)
    );
}

#[test]
fn colored_and_plain_lines_have_same_width() {
    let v = line(
        r#"{"ts":1797521542.0,"model":"网络空间安全导论/kimi-k3.1-pro","upstream":"kimi-k3.1-pro",
            "ms":174800,"ok":1,"prompt_chars":228000,"first_r_ms":82100,"think_ms":92800,
            "tokens_in":56900,"tokens_out":2900,"reasoning_chars":13000,"tool_calls":1}"#,
    );
    let plain = render_line_plain(&v);
    let colored = render_line_colored(&v);
    assert!(colored.contains('\x1b'), "彩版必须真的带颜色");
    assert_eq!(
        display_width(&strip_ansi(&colored)),
        display_width(&plain),
        "有色/无色两种渲染的可见宽度必须一致（否则终端里会错位）"
    );
}

#[test]
fn failure_shows_cross_and_reason_indented() {
    let v = line(
        r#"{"ts":1797521542.0,"model":"m","upstream":"m","ms":180000,"ok":0,
            "error":"TimeoutError: error sending request","status":502}"#,
    );
    let out = render_line_plain(&v);
    assert!(out.contains('✗'), "失败要用 ✗：{out}");
    assert!(
        out.contains("└─ FAIL TimeoutError"),
        "失败原因没换行缩进：{out}"
    );
}

#[test]
fn upstream_raw_trace_shows_shape_and_head() {
    let v = line(
        r#"{"ts":1797521542.0,"kind":"upstream_raw","len":41,
            "text":"{\"code\":500}\r\n","status":200,"bytes":41,"events":0,
            "content_type":"application/json","head_truncated":false}"#,
    );
    let out = render_trace_plain(&v, false);
    assert!(out.contains("上游原始响应"), "缺中文标签：{out}");
    assert!(out.contains("status=200"), "{out}");
    assert!(out.contains("bytes=41"), "{out}");
    assert!(out.contains("content-type=application/json"), "{out}");
    assert!(out.contains("{\"code\":500}"), "原文没转义成一行：{out}");
    assert!(out.contains(r"\r\n"), "换行没转义：{out}");
}

#[test]
fn zero_byte_empty_stream_is_legible() {
    let v = line(
        r#"{"ts":1797521542.0,"kind":"upstream_raw","len":0,
            "text":"","status":200,"bytes":0,"events":0,"content_type":""}"#,
    );
    let out = render_trace_plain(&v, false);
    assert!(out.contains("bytes=0"), "{out}");
    assert!(out.contains("content-type=(空)"), "{out}");
}

// ── 严重级 / --level ─────────────────────────────────────────────────────

use polymas::logview::{Sev, level_match, severity};

fn sev_of(json: &str) -> Sev {
    severity(&line(json))
}

#[test]
fn client_cancel_is_warn_not_error() {
    let v =
        line(r#"{"ts":1.0,"ok":0,"status":499,"error":"client_gone: BrokenPipeError","ms":1000}"#);
    assert_eq!(severity(&v), Sev::Warn, "客户端取消不该算网关错误");
    let out = render_line_plain(&v);
    assert!(out.contains('⚠'), "{out}");
    assert!(out.contains("└─ WARN"), "{out}");
}

#[test]
fn real_failure_is_error() {
    let v = line(
        r#"{"ts":1.0,"ok":0,"status":502,"error":"TimeoutError: error sending request","ms":180000}"#,
    );
    assert_eq!(severity(&v), Sev::Error);
    let out = render_line_plain(&v);
    assert!(out.contains('✗'), "{out}");
    assert!(out.contains("└─ FAIL"), "{out}");
}

#[test]
fn truncated_tool_call_is_warn() {
    // 网关主动拦下「半截命令」不是故障，是保护
    assert_eq!(
        sev_of(r#"{"ts":1.0,"ok":0,"status":502,"error":"truncated_tool_call: …","ms":500}"#),
        Sev::Warn
    );
    assert_eq!(
        sev_of(r#"{"ts":1.0,"ok":0,"status":502,"error":"empty_answer: …","ms":500}"#),
        Sev::Error
    );
}

#[test]
fn level_filter_selects_the_right_rows() {
    let fast_ok = line(r#"{"ts":1.0,"ok":1,"status":200,"ms":1200,"tool_calls":0}"#);
    let slow_ok = line(r#"{"ts":1.0,"ok":1,"status":200,"ms":90000,"tool_calls":0}"#);
    let tools = line(r#"{"ts":1.0,"ok":1,"status":200,"ms":500,"tool_calls":2}"#);
    let warn = line(r#"{"ts":1.0,"ok":0,"status":499,"error":"client_gone: x","ms":10}"#);
    let err = line(r#"{"ts":1.0,"ok":0,"status":502,"error":"empty_answer: x","ms":10}"#);

    let lv = |s: &str| vec![s.to_owned()];
    assert!(level_match(&fast_ok, &lv("all"), 30000));
    assert!(level_match(&fast_ok, &[], 30000), "空 = all");

    assert!(!level_match(&fast_ok, &lv("error"), 30000));
    assert!(level_match(&err, &lv("error"), 30000));
    assert!(
        !level_match(&warn, &lv("error"), 30000),
        "warn 不该混进 error"
    );

    assert!(level_match(&warn, &lv("warn"), 30000));
    assert!(level_match(&err, &lv("warn"), 30000), "warn 档要包含 error");

    assert!(level_match(&slow_ok, &lv("slow"), 30000));
    assert!(!level_match(&fast_ok, &lv("slow"), 30000), "慢阈值失效");
    assert!(level_match(&fast_ok, &lv("slow"), 1000), "--slow-ms 没生效");

    assert!(level_match(&tools, &lv("tools"), 30000));
    assert!(!level_match(&fast_ok, &lv("tools"), 30000));

    // 组合：warn,tools
    let combo = vec!["warn".to_owned(), "tools".to_owned()];
    assert!(level_match(&warn, &combo, 30000));
    assert!(level_match(&tools, &combo, 30000));
    assert!(!level_match(&fast_ok, &combo, 30000));
}
