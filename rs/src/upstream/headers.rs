//! headers —— Upstream._headers()（含 sse 变体）+ urllib 上线时的两处改写。
//!
//! ⚠️⚠️ 两个**上线时才会发生**的改写（对拍必须覆盖，否则线上 header 名就错了）：
//! ① urllib 只允许 ASCII header ⇒ Python 用 `v.encode(latin-1, replace).decode(latin-1)`
//!    把非 ASCII 值（中文 cookie）落成 `?`；
//! ② urllib.request.Request.add_header 会 **capitalize()** 键名：
//!    `Content-Type → Content-type`、`accept → Accept`、`route → Route`、`User-Agent → User-agent`。

use super::config::UpstreamConfig;
use super::consts::{ORIGIN, ROUTE, USER_AGENT};

pub type HeaderList = Vec<(String, String)>;

/// Python `Upstream._headers`（**插入序 = 上线序**）
pub fn build_headers(cfg: &UpstreamConfig, sse: bool) -> HeaderList {
    vec![
        ("Cookie".to_owned(), cfg.cookie.clone()),
        ("Authorization".to_owned(), cfg.token.clone()),
        ("Zhsuid".to_owned(), cfg.zhsuid.clone()),
        (
            "Content-Type".to_owned(),
            "application/json;charset=UTF-8".to_owned(),
        ),
        (
            "accept".to_owned(),
            if sse {
                "text/event-stream"
            } else {
                "application/json, text/plain, */*"
            }
            .to_owned(),
        ),
        ("Accept-Language".to_owned(), "zh-CN".to_owned()),
        ("Origin".to_owned(), ORIGIN.to_owned()),
        ("Referer".to_owned(), ROUTE.to_owned()),
        ("route".to_owned(), ROUTE.to_owned()),
        ("User-Agent".to_owned(), USER_AGENT.to_owned()),
    ]
}

/// Python `_non_ascii(s)`：`any(ord(c) > 127)`
pub fn non_ascii(s: &str) -> bool {
    s.chars().any(|c| (c as u32) > 127)
}

/// Python `v.encode(latin-1, replace).decode(latin-1)`：>0xFF 的码点落成 `?`
pub fn latin1_safe(v: &str) -> String {
    v.chars()
        .map(|c| if (c as u32) > 0xff { '?' } else { c })
        .collect()
}

/// Python `str.capitalize()`：首字符 upper + 其余 lower（**不是** title()）
pub fn capitalize_header_name(k: &str) -> String {
    let mut chars = k.chars();
    match chars.next() {
        None => String::new(),
        Some(first) => {
            let mut out: String = first.to_uppercase().collect();
            out.push_str(&chars.as_str().to_lowercase());
            out
        }
    }
}

/// `_urllib_post/_urllib_post_stream` 真正发出去的 header（值 latin-1 兜底 + 键 capitalize）
pub fn wire_headers(h: &HeaderList) -> HeaderList {
    h.iter()
        .map(|(k, v)| {
            (
                capitalize_header_name(k),
                if non_ascii(v) {
                    latin1_safe(v)
                } else {
                    v.clone()
                },
            )
        })
        .collect()
}
