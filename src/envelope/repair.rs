//! repair —— 协议**自我修复**（只修「有证据」的形状问题，绝不许猜内容）。
//!
//! 分类（都来自生产实证）：
//! - **A 类（字符级，零风险，总是做）**：官方 token 被写成全角竖线。
//!   只把紧跟 `<` 或紧接 `>` 的全角竖线还原成半角；正文里的全角竖线一个都不动。
//!   ⛔ 官方 DSML 分隔符 `｜DSML｜` 里的竖线**不许碰**（改了就把官方字节改坏，解析侧反而认不出）。
//! - **B 类（缺收尾但内容可证完整，开关控制）**：
//!   B1 块内参数都已收尾、只缺块收尾 ⇒ 补上；
//!   B2 最后一个参数没收尾，但它的值能完整 parse 成 JSON ⇒ 补参数收尾 + 块收尾；
//!   B3 参数开标签**缺 `>`** ⇒ 补 `>` 再按 B1/B2 判。
//!   ⛔ 只修**末尾那一块**（上游截断只会发生在末尾），且收尾之后只能是空白。
//! - **C 类（内容可能真被截断）** ⇒ **不修**，交给「上游重发一次」或维持拒派。
//!
//! ⚠️ 纪律③：修过必须留痕（`proto_normalized` / `proto_repaired`），由调用方写进 diag。

use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;

use super::tags::CpIndex;
use crate::protocol::pyjson::{PyVal, py_loads, py_strip};

const FULLWIDTH_BAR: char = '｜';

macro_rules! re {
    ($cell:ident, $pat:expr) => {{
        static $cell: OnceLock<Regex> = OnceLock::new();
        $cell.get_or_init(|| Regex::new($pat).expect("repair: 正则写错了"))
    }};
}

fn block_open_re() -> &'static Regex {
    re!(BLOCK_OPEN_RE, r"(?im)^[ \t]*<tool(?-u:\b)([^>]*)>")
}

fn block_close_re() -> &'static Regex {
    re!(
        BLOCK_CLOSE_RE,
        r"(?i)</\s*(?:tool|invoke|function|tool_call)\s*>"
    )
}

fn arg_close_re() -> &'static Regex {
    re!(ARG_CLOSE_RE, r"(?i)</\s*(?:arg[a-z]*|parameter)\s*>")
}

/// 参数开标签（**宽松版**：不要求收尾的 `>`，用来发现 B3「缺 >」）
fn arg_open_loose_re() -> &'static Regex {
    re!(
        ARG_OPEN_LOOSE_RE,
        r#"(?i)<(arg[a-z]*|parameter)((?:\s+[A-Za-z_][A-Za-z0-9_.-]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))*)"#
    )
}

fn dsml_sep_re() -> &'static Regex {
    re!(DSML_SEP_RE, r"[｜|]{1,2}\s*DSML\s*[｜|]{1,2}")
}

/// DSML 分隔符里**所有竖线**的码点位置（一个都不许被 A 类还原改写）
fn dsml_separator_bars(text: &str) -> HashSet<usize> {
    let idx = CpIndex::new(text);
    let mut bars = HashSet::new();
    for m in dsml_sep_re().find_iter(text) {
        let (s, e) = (m.start(), m.end());
        for (byte, ch) in text.char_indices() {
            if byte < s || byte >= e {
                continue;
            }
            if ch == FULLWIDTH_BAR || ch == '|' {
                bars.insert(idx.of(byte));
            }
        }
    }
    bars
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NormalizeResult {
    pub text: String,
    /// 还原的全角官方 token 数
    pub n: usize,
}

/// A 类：官方 token 的全角竖线还原（`<｜` → `<|`，`｜>` → `|>`）；其余全角竖线不动。
pub fn normalize_proto_tokens(text: &str) -> NormalizeResult {
    let bars = dsml_separator_bars(text);
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut n = 0usize;
    for (i, ch) in chars.iter().enumerate() {
        if *ch == FULLWIDTH_BAR && !bars.contains(&i) {
            let prev = if i > 0 { Some(chars[i - 1]) } else { None };
            let next = chars.get(i + 1).copied();
            if prev == Some('<') || next == Some('>') {
                out.push('|');
                n += 1;
                continue;
            }
        }
        out.push(*ch);
    }
    NormalizeResult { text: out, n }
}

/// C 类（字符级、有证据）：上游把**收尾**写成 `｜DSML｜>`——丢了 `</`。
///
/// 生产实证（2026-12-15）：`block_until_ms ...>60000｜DSML｜>` ⇒ 值里混进标签碎片，
/// 客户端拿到 `"60000｜DSML｜>"` 直接 `Failed to parse arguments`。
///
/// 判据（三条同时成立，宁少修不乱修）：
/// ① 碎片前面**紧贴**一个非空白、非 `<`、非 `/`、非 `>` 的字符（= 黏在参数值后面）；
/// ② 碎片本身只有分隔符、**没有标签名**，且后面紧跟 `>`；
/// ③ 不是正常收尾 `</…>`（靠排除前面的 `/` 保证）。
pub fn fix_glued_close(text: &str) -> (String, usize) {
    let mut out = String::with_capacity(text.len() + 8);
    let mut n = 0usize;
    let mut pos = 0usize;
    for m in dsml_sep_re().find_iter(text) {
        let (s, e) = (m.start(), m.end());
        if s < pos {
            continue;
        }
        let prev = text[..s].chars().next_back();
        let after = text[e..].trim_start();
        // 碎片后面允许跟标签名（实证：`90000｜DSML｜parameter>` —— `<` 和 `/` 一起丢了）
        let named = ["parameter", "invoke", "calls"].iter().any(|n| {
            after
                .strip_prefix(n)
                .is_some_and(|r| r.trim_start().starts_with('>'))
        });
        let glued =
            matches!(prev, Some(c) if !c.is_whitespace() && c != '<' && c != '/' && c != '>');
        if !glued || !(after.starts_with('>') || named) {
            continue;
        }
        out.push_str(&text[pos..s]);
        out.push_str("</");
        pos = s;
        n += 1;
    }
    out.push_str(&text[pos..]);
    (out, n)
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RepairBlockResult {
    pub text: String,
    pub fixed_tags: usize,
    pub closed_args: usize,
    pub closed_blocks: usize,
}

fn no_repair(text: &str) -> RepairBlockResult {
    RepairBlockResult {
        text: text.to_owned(),
        fixed_tags: 0,
        closed_args: 0,
        closed_blocks: 0,
    }
}

struct OpenTag {
    index: usize,
    end: usize,
    tag: String,
}

/// B 类：只补「内容可证完整」的收尾；只修末尾那一块；修不了就**原样返回**。
pub fn repair_trailing_block(text: &str) -> RepairBlockResult {
    let mut last_end: Option<usize> = None;
    for m in block_open_re().find_iter(text) {
        last_end = Some(m.end());
    }
    let Some(last_end) = last_end else {
        return no_repair(text);
    };

    let head = &text[..last_end];
    let body = &text[last_end..];
    if block_close_re().is_match(body) {
        return no_repair(text); // 块本来就收尾了
    }

    // ── 扫参数开标签（顺便把缺的尖括号补进 work）──
    let mut opens: Vec<OpenTag> = Vec::new();
    let mut work = String::new();
    let mut cursor = 0usize;
    let mut fixed_tags = 0usize;
    for m in arg_open_loose_re().captures_iter(body) {
        let whole = m.get(0).expect("group 0");
        let match_end = whole.end();
        let has_gt = body[match_end..].starts_with('>');
        let start_in_work = work.len() + (whole.start() - cursor);
        work.push_str(&body[cursor..match_end]);
        work.push('>');
        if has_gt {
            cursor = match_end + 1;
        } else {
            fixed_tags += 1;
            cursor = match_end;
        }
        opens.push(OpenTag {
            index: start_in_work,
            end: work.len(),
            tag: m
                .get(1)
                .map(|g| g.as_str().to_lowercase())
                .unwrap_or_default(),
        });
    }
    if opens.is_empty() {
        return no_repair(text); // 没参数 ⇒ 补了也只会 arg_ambiguous，不修
    }
    work.push_str(&body[cursor..]);

    let closes: Vec<(usize, usize)> = arg_close_re()
        .find_iter(&work)
        .map(|m| (m.start(), m.end()))
        .collect();

    // 每个参数开标签之后、下一个参数开标签之前必须有收尾
    let mut unclosed: Vec<usize> = Vec::new();
    for (i, open) in opens.iter().enumerate() {
        let from = open.end;
        let to = opens.get(i + 1).map(|o| o.index).unwrap_or(work.len());
        let hit = closes.iter().any(|(c, _)| *c >= from && *c < to);
        if !hit {
            unclosed.push(i);
        }
    }

    if unclosed.is_empty() {
        // B1：参数全收尾，只缺块收尾；且最后一个收尾之后只能是空白
        let last_close_end = closes.iter().map(|(_, e)| *e).max().unwrap_or(0);
        if last_close_end == 0 {
            return no_repair(text);
        }
        if !py_strip(&work[last_close_end..]).is_empty() {
            return no_repair(text); // 收尾后还有正文 ⇒ 不修
        }
        return RepairBlockResult {
            text: format!("{head}{work}</tool>"),
            fixed_tags,
            closed_args: 0,
            closed_blocks: 1,
        };
    }

    if unclosed.len() > 1 {
        return no_repair(text);
    }
    let i = unclosed[0];
    if i != opens.len() - 1 {
        return no_repair(text); // ⛔ 中间的参数没收尾 ⇒ 内容边界不明
    }

    // B2：最后一个参数的值必须能完整 parse 成 JSON（= 内容完整的证据）
    let val_end = work.len();
    let value = py_strip(&work[opens[i].end..val_end]);
    if value.is_empty() {
        return no_repair(text);
    }
    let ok = matches!(py_loads(value), Ok(PyVal::Dict(_)) | Ok(PyVal::List(_)));
    if !ok {
        return no_repair(text);
    }
    RepairBlockResult {
        text: format!("{head}{work}</{}{}</tool>", opens[i].tag, ">",),
        fixed_tags,
        closed_args: 1,
        closed_blocks: 1,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RepairResult {
    pub text: String,
    pub normalized: usize,
    pub fixed_tags: usize,
    pub closed_args: usize,
    pub closed_blocks: usize,
}

/// 总入口：归一化总是做；补收尾由开关控制
pub fn repair_answer(text: &str, allow_close: bool) -> RepairResult {
    let norm = normalize_proto_tokens(text);
    let (norm_text, glued) = fix_glued_close(&norm.text);
    let normalized = norm.n + glued;
    if !allow_close {
        return RepairResult {
            text: norm_text,
            normalized,
            fixed_tags: 0,
            closed_args: 0,
            closed_blocks: 0,
        };
    }
    let rep = repair_trailing_block(&norm_text);
    RepairResult {
        text: rep.text,
        normalized,
        fixed_tags: rep.fixed_tags,
        closed_args: rep.closed_args,
        closed_blocks: rep.closed_blocks,
    }
}
