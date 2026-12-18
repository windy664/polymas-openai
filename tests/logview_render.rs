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
