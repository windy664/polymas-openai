//! desc —— 工具描述的约束感知压缩（TS `src/prompt/desc.ts`，389 行）。
//!
//! ⭐ 压缩器**不认工具名**，只认文本结构；本模块只搬实现，判据在独立期望表里。
//!
//! ⚠️ 语义坑（与 TS 文件头逐条对应）：
//! ① Python 的 `\b` 是 **Unicode** 词边界 ⇒ 用 [`is_word`] 手判（Rust regex 无环视）；
//! ② Python 的 `\s` 覆盖 `\x1c-\x1f` / `\x85` / `\u2028` 等 ⇒ 用 [`S_CLASS`]，不能用 `\s`；
//! ③ Python 的 `$` 还匹配「结尾换行之前」⇒ 本层里 `NAME_LIKE` 的输入已 strip，按 `\z` 处理；
//! ④ 正则量词在 Python 数**码点**
//! ⑤ `re.split` / `sorted` 的**稳定性**必须保住（Rust 的 `sort_by` / `sort_by_key` 稳定）
//! ⑥ `len()` 数码点

use std::sync::OnceLock;

use regex::{Regex, RegexBuilder};

use crate::protocol::pyjson::is_py_ws;
use crate::protocol::pystr::{
    py_last_char, py_len, py_rfind, py_rstrip, py_rstrip_chars, py_slice, py_strip,
};

pub const LEAD_CAP: i64 = 120;

/// Python `\s` 的字符类（TS `PY_S_CLASS`，逐字）。
const S_CLASS: &str = r"[\t\n\v\f\r \x1c-\x1f\x{85}\x{a0}\x{1680}\x{2000}-\x{200a}\x{2028}\x{2029}\x{202f}\x{205f}\x{3000}]";
/// Python 的 Unicode 词类（TS `PY_WORD_CLASS`）。
const W_CLASS: &str = r"[\p{L}\p{N}_]";

fn ci(pattern: &str) -> Regex {
    RegexBuilder::new(pattern)
        .case_insensitive(true)
        .build()
        .expect("内置正则")
}

fn strong_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(
            "must(?: not)?|never|only|do not|don'?t|does not|doesn'?t|cannot|can'?t|unavailable|not available|exactly|verbatim|raw|unique|current year|read-only|fresh|ignore",
        )
    })
}

fn weak_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(&format!(
            "required|requires?|unless|instead|prefer|fails?|failed|no{S_CLASS}+[a-z`]|not{S_CLASS}+part{S_CLASS}+of"
        ))
    })
}

/// `_LITERAL` 的四条分支：反引号 / 词+冒号+JSON 字面量（需词边界）/ 括号 Recommended / 尖括号名。
fn literal_tick_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| ci(r"`[^`]{1,40}`"))
}

fn literal_word_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(&format!(
            "{W_CLASS}{{3,20}}{S_CLASS}*:{S_CLASS}*(?:true|false|null)"
        ))
    })
}

fn literal_paren_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| ci(&format!(r"\({S_CLASS}*Recommended{S_CLASS}*\)")))
}

fn literal_angle_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| ci(r"<[A-Za-z_][\p{L}\p{N}_-]{0,20}>"))
}

fn name_like_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^[A-Za-z][A-Za-z0-9_.-]{0,30}\z").expect("内置正则"))
}

fn list_line_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(&format!(
            "^{S_CLASS}*(?:[-*+]{S_CLASS}+|\\d+[.)]{S_CLASS}+)"
        ))
        .expect("内置正则")
    })
}

fn para_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!(r"\n{S_CLASS}*\n")).expect("内置正则"))
}

fn clause_split_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!(r";{S_CLASS}+|\.{S_CLASS}+")).expect("内置正则"))
}

fn example_re_0() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(&format!(
            r"{S_CLASS}*\((?:e\.g\.|eg\.|i\.e\.|for example)[^)]*\)"
        ))
    })
}

fn example_re_1() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(&format!(
            r"{S_CLASS}+(?:such as|for example|e\.g\.|eg\.|i\.e\.)({S_CLASS}+`[^`]+`)"
        ))
    })
}

fn example_re_2() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        ci(&format!(
            r"{S_CLASS}+(?:such as|for example|e\.g\.|eg\.|i\.e\.){S_CLASS}+[^,.;]*[.,;]?"
        ))
    })
}

fn clean_ws_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!("{S_CLASS}{{2,}}")).expect("内置正则"))
}

fn clean_punct_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&format!("{S_CLASS}+([.,;:])")).expect("内置正则"))
}

// ── 优先级 ──────────────────────────────────────────────────────────────

pub const P_FACT: i64 = 45;
pub const P_STRONG: i64 = 80;
pub const P_LITERAL: i64 = 70;
pub const P_CATALOG_LABEL: i64 = 65;
pub const P_CATALOG_HEAD: i64 = 60;
pub const P_WEAK: i64 = 50;
pub const P_LIST_PROSE: i64 = 20;
pub const P_LIST_BODY: i64 = 15;

const TIERS: [&[i64]; 5] = [
    &[P_STRONG],
    &[P_LITERAL, P_CATALOG_LABEL, P_CATALOG_HEAD],
    &[P_WEAK],
    &[P_FACT],
    &[P_LIST_PROSE],
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DescUnit {
    pub kind: String,
    pub text: String,
    pub prio: i64,
}

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct DescSeg {
    pub lead: String,
    pub units: Vec<DescUnit>,
}

// ── 词边界 / 分类 ───────────────────────────────────────────────────────

/// Python `\w` 的够用近似：Unicode 字母或数字，或下划线。
fn is_word(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

/// 正则匹配 + 手判 Unicode 词边界（替代 Python 的 `\b…\b`，Rust regex 无环视）。
fn has_bounded(re: &Regex, text: &str) -> bool {
    for m in re.find_iter(text) {
        let before_ok = text[..m.start()]
            .chars()
            .next_back()
            .is_none_or(|c| !is_word(c));
        let after_ok = text[m.end()..].chars().next().is_none_or(|c| !is_word(c));
        if before_ok && after_ok {
            return true;
        }
    }
    false
}

fn has_literal(text: &str) -> bool {
    literal_tick_re().is_match(text)
        || has_bounded(literal_word_re(), text)
        || literal_paren_re().is_match(text)
        || literal_angle_re().is_match(text)
}

fn has_strong(text: &str) -> bool {
    has_bounded(strong_re(), text)
}

fn has_weak(text: &str) -> bool {
    has_bounded(weak_re(), text)
}

// ── 基础函数 ────────────────────────────────────────────────────────────

/// `_clean_example`：去掉「举例尾巴」。
pub fn clean_example(text: &str) -> String {
    let mut out = text.to_owned();
    for re in [example_re_0(), example_re_1(), example_re_2()] {
        out = re.replace_all(&out, " ").into_owned();
    }
    out = py_strip(&clean_ws_re().replace_all(&out, " ")).to_owned();
    // ⭐ 去掉标点前的空格（"preserve bracket notation ." ⇒ "…notation."）
    out = clean_punct_re().replace_all(&out, "${1}").into_owned();
    py_strip(&out).to_owned()
}

/// `_truncate_words`：按词边界截断（不切半个单词）；优先切在逗号/冒号处。
pub fn truncate_words(text: &str, limit: i64) -> String {
    if limit <= 0 {
        return String::new();
    }
    if py_len(text) as i64 <= limit {
        return text.to_owned();
    }
    let mut cut = py_slice(text, 0, Some(limit));
    for sep in [", ", ": ", "; "] {
        let p = py_rfind(&cut, sep);
        if p as f64 > limit as f64 * 0.5 {
            return format!(
                "{}…",
                py_rstrip_chars(&py_slice(&cut, 0, Some(p)), " ,;:.—-")
            );
        }
    }
    let sp = py_rfind(&cut, " ");
    if sp as f64 > limit as f64 * 0.6 {
        cut = py_slice(&cut, 0, Some(sp));
    }
    format!("{}…", py_rstrip_chars(&cut, " ,;:.—-"))
}

/// `_split_clauses`：长约束句 → 子句。
pub fn split_clauses(sent: &str) -> Vec<String> {
    let parts: Vec<String> = clause_split_re()
        .split(sent)
        .map(|p| py_strip(p).to_owned())
        .filter(|p| !p.is_empty())
        .collect();
    if parts.len() <= 1 {
        return vec![sent.to_owned()];
    }
    let keep: Vec<String> = parts
        .into_iter()
        .filter(|p| has_strong(p) || has_weak(p) || has_literal(p))
        .collect();
    if keep.is_empty() {
        vec![sent.to_owned()]
    } else {
        keep
    }
}

/// `_classify`：按内容给一句/一条定优先级（0 = 没有硬标记）。
pub fn classify(text: &str) -> i64 {
    if has_strong(text) {
        return P_STRONG;
    }
    if has_literal(text) {
        return P_LITERAL;
    }
    if has_weak(text) {
        return P_WEAK;
    }
    0
}

/// `_item_label` ⇒ `(label, is_name)`。
pub fn item_label(body: &str) -> (String, bool) {
    if let Some(colon) = body.find(':') {
        let n = body[..colon].chars().count();
        if (1..=40).contains(&n) {
            let cand = py_strip(&body[..colon]);
            if name_like_re().is_match(cand) {
                return (cand.to_owned(), true);
            }
        }
    }
    (truncate_words(body, 44), false)
}

/// `_render_lead`。
pub fn render_lead(seg: &DescSeg) -> String {
    seg.lead.clone()
}

/// `_sentences`：把单元拼成读得通的句子（缺句号就补上）。
pub fn sentences(parts: &[String]) -> Vec<String> {
    let mut out = Vec::new();
    for p in parts {
        let mut t = py_strip(p).to_owned();
        if t.is_empty() {
            continue;
        }
        if !".!?:;".contains(&py_last_char(&t)) {
            t.push('.');
        }
        out.push(t);
    }
    out
}

// ── 切句（替代 SENT_RE 的环视）──────────────────────────────────────────

/// TS `SENT_RE`：`(?<=[.!?])<S>+(?=[A-Z"'(\`\[])` 的 split。
fn split_sent(text: &str) -> Vec<String> {
    let chars: Vec<(usize, char)> = text.char_indices().collect();
    let mut parts = Vec::new();
    let mut seg_start = 0usize;
    let mut i = 0usize;
    while i < chars.len() {
        if is_py_ws(chars[i].1) {
            let run_start = i;
            let mut j = i;
            while j < chars.len() && is_py_ws(chars[j].1) {
                j += 1;
            }
            if run_start > 0 && j < chars.len() {
                let prev = chars[run_start - 1].1;
                let next = chars[j].1;
                let next_ok = next.is_ascii_uppercase() || "\"'(`[".contains(next);
                if matches!(prev, '.' | '!' | '?') && next_ok {
                    parts.push(text[seg_start..chars[run_start].0].to_owned());
                    seg_start = chars[j].0;
                }
            }
            i = j;
        } else {
            i += 1;
        }
    }
    parts.push(text[seg_start..].to_owned());
    parts
}

// ── segment ─────────────────────────────────────────────────────────────

/// `segment`：把描述切成结构单元（纯结构，不看工具名）。
pub fn segment(desc: &str) -> DescSeg {
    let mut out = DescSeg::default();
    if py_strip(desc).is_empty() {
        return out;
    }
    let mut units: Vec<DescUnit> = Vec::new();
    let paras: Vec<&str> = para_re()
        .split(desc)
        .filter(|p| !py_strip(p).is_empty())
        .collect();
    for (pi, para) in paras.iter().enumerate() {
        let lines: Vec<&str> = para
            .split('\n')
            .filter(|ln| !py_strip(ln).is_empty())
            .collect();
        let list_hits = lines
            .iter()
            .filter(|ln| list_line_re().is_match(ln))
            .count();
        let listy = lines.len() >= 2 && list_hits >= 2.max(lines.len() - 1);
        if listy {
            let bodies: Vec<String> = lines
                .iter()
                .filter(|ln| list_line_re().is_match(ln))
                .map(|ln| py_strip(&list_line_re().replace(ln, "")).to_owned())
                .collect();
            let named = bodies.iter().filter(|b| item_label(b).1).count();
            let catalog = !bodies.is_empty() && named >= 1.max(bodies.len() / 2);
            let head = if list_line_re().is_match(lines[0]) {
                ""
            } else {
                lines[0]
            };
            // ⭐ 列表块的首行常常就是 lead ⇒ 首行要拆开：前半当 lead，后半当列表头
            let mut head_rest = head.to_owned();
            if !head.is_empty() && pi == 0 && out.lead.is_empty() {
                let sents: Vec<String> = split_sent(head)
                    .iter()
                    .map(|s| py_strip(s).to_owned())
                    .filter(|s| !s.is_empty())
                    .collect();
                out.lead =
                    truncate_words(sents.first().map(String::as_str).unwrap_or(""), LEAD_CAP);
                head_rest = py_strip(&sents.iter().skip(1).cloned().collect::<Vec<_>>().join(" "))
                    .to_owned();
            }
            if catalog && !bodies.is_empty() {
                let labels: Vec<String> = bodies.iter().map(|b| item_label(b).0).collect();
                let mut prefix = head_rest.clone();
                if !prefix.is_empty() && !py_rstrip(&prefix).ends_with(':') {
                    prefix.push(':');
                }
                let merged = if prefix.is_empty() {
                    labels.join(", ")
                } else {
                    format!("{prefix} {}", labels.join(", "))
                };
                units.push(DescUnit {
                    kind: "catalog".to_owned(),
                    text: merged,
                    prio: P_CATALOG_HEAD,
                });
            } else if !head_rest.is_empty() {
                units.push(DescUnit {
                    kind: "list_head".to_owned(),
                    text: py_strip(&head_rest).to_owned(),
                    prio: P_LIST_PROSE,
                });
            }
            for body in &bodies {
                let (label, is_name) = item_label(body);
                let prio = classify(body);
                if is_name {
                    if !catalog {
                        units.push(DescUnit {
                            kind: "catalog_label".to_owned(),
                            text: label,
                            prio: P_CATALOG_LABEL,
                        });
                    }
                    if prio != 0 {
                        units.push(DescUnit {
                            kind: "list_constraint".to_owned(),
                            text: body.clone(),
                            prio,
                        });
                    }
                } else if prio != 0 {
                    units.push(DescUnit {
                        kind: "list_constraint".to_owned(),
                        text: body.clone(),
                        prio,
                    });
                } else {
                    units.push(DescUnit {
                        kind: "list_prose".to_owned(),
                        text: body.clone(),
                        prio: P_LIST_PROSE,
                    });
                }
                units.push(DescUnit {
                    kind: "list_body".to_owned(),
                    text: body.clone(),
                    prio: P_LIST_BODY,
                });
            }
            continue;
        }
        let sents: Vec<String> = split_sent(py_strip(para))
            .iter()
            .map(|s| py_strip(s).to_owned())
            .filter(|s| !s.is_empty())
            .collect();
        for (si, s) in sents.iter().enumerate() {
            if pi == 0 && si == 0 {
                out.lead = truncate_words(s, LEAD_CAP);
                continue;
            }
            let cleaned = clean_example(s);
            let prio = classify(s);
            if prio == 0 {
                units.push(DescUnit {
                    kind: "fact".to_owned(),
                    text: cleaned,
                    prio: P_FACT,
                });
                continue;
            }
            if py_len(&cleaned) > 170 {
                for cl in split_clauses(&cleaned) {
                    units.push(DescUnit {
                        kind: "constraint".to_owned(),
                        text: cl,
                        prio,
                    });
                }
            } else {
                units.push(DescUnit {
                    kind: "constraint".to_owned(),
                    text: cleaned,
                    prio,
                });
            }
        }
    }
    out.units = units;
    out
}

// ── compress_all ────────────────────────────────────────────────────────

/// `compress_all`：压缩一整批描述（总长度 ≤ `total_budget`；约束原子；分层预算）。
pub fn compress_all(descs: &[String], total_budget: i64) -> Vec<String> {
    let segs: Vec<DescSeg> = descs.iter().map(|d| segment(d)).collect();
    let n = segs.len();
    if n == 0 {
        return Vec::new();
    }
    let leads: Vec<String> = segs.iter().map(render_lead).collect();
    let lead_total: i64 = leads.iter().map(|x| py_len(x) as i64).sum();
    if lead_total > total_budget {
        // 连 lead 都放不下 ⇒ 按比例压（极端情况）
        let scale = total_budget as f64 / 1f64.max(lead_total as f64);
        return leads
            .iter()
            .map(|l| {
                if l.is_empty() {
                    String::new()
                } else {
                    let lim = 8.max((py_len(l) as f64 * scale).trunc() as i64);
                    truncate_words(l, lim)
                }
            })
            .collect();
    }

    let units_per: Vec<Vec<DescUnit>> = segs
        .iter()
        .map(|seg| {
            seg.units
                .iter()
                .filter(|u| u.kind != "list_body" && !u.text.is_empty())
                .cloned()
                .collect()
        })
        .collect();
    let mut parts: Vec<Vec<String>> = leads
        .iter()
        .map(|l| {
            if l.is_empty() {
                vec![]
            } else {
                vec![l.clone()]
            }
        })
        .collect();
    let mut picked: Vec<Vec<usize>> = vec![Vec::new(); n];
    let mut remaining = total_budget - lead_total;

    for tier in TIERS {
        let tier_units: Vec<Vec<usize>> = units_per
            .iter()
            .map(|us| {
                us.iter()
                    .enumerate()
                    .filter(|(_, u)| tier.contains(&u.prio))
                    .map(|(i, _)| i)
                    .collect()
            })
            .collect();
        let demand: Vec<i64> = (0..n)
            .map(|i| {
                tier_units[i]
                    .iter()
                    .map(|&j| py_len(&units_per[i][j].text) as i64 + 1)
                    .sum()
            })
            .collect();
        let total_demand: i64 = demand.iter().sum();
        if total_demand <= 0 || remaining <= 0 {
            continue;
        }
        let tier_budget = remaining.min(total_demand);
        let mut share = vec![0i64; n];
        let mut extra = tier_budget;
        for i in 0..n {
            let take = tier_budget * demand[i] / total_demand;
            share[i] = take;
            extra -= take;
        }
        // ⚠️ 稳定排序（按 -demand 升序 = demand 降序）
        let mut order: Vec<usize> = (0..n).collect();
        order.sort_by(|a, b| demand[*b].cmp(&demand[*a]));
        let mut k = 0usize;
        while extra > 0 && !order.is_empty() {
            share[order[k % order.len()]] += 1;
            extra -= 1;
            k += 1;
        }
        for i in 0..n {
            if tier_units[i].is_empty() {
                continue;
            }
            let mut used: i64 = parts[i].iter().map(|p| py_len(p) as i64).sum();
            // ⚠️ 上限 = 当前已用 + 本层分到的额度（不是 lead 长度 + 额度）
            let cap = used + share[i];
            let mut idxs = tier_units[i].clone();
            if *tier == [P_FACT] {
                idxs.sort_by_key(|&j| py_len(&units_per[i][j].text));
            }
            for j in idxs {
                let c = py_len(&units_per[i][j].text) as i64 + 1;
                if used + c > cap {
                    continue;
                }
                picked[i].push(j);
                used += c;
            }
        }
        remaining -= tier_budget;
    }

    // ⭐⭐ 按**文档顺序**输出（不是按层顺序！）
    for i in 0..n {
        let mut order = picked[i].clone();
        order.sort_unstable();
        for j in order {
            parts[i].push(units_per[i][j].text.clone());
        }
    }
    parts.iter().map(|p| sentences(p).join(" ")).collect()
}

// ── 触发条件保底 ────────────────────────────────────────────────────────

/// 压缩后每个工具描述的保底字数（码点）。
pub const DESC_MIN_CHARS: i64 = 220;

/// 触发词：命中即视为「什么时候该用」句。⚠️ 不认工具名，只认文本结构。
const TRIGGER_WORDS: [&str; 14] = [
    "when",
    "if you",
    "use it",
    "proactively",
    "in doubt",
    "ask the user",
    "clarify",
    "ambiguous",
    "prefer",
    "must",
    "当",
    "需要",
    "必须",
    "如果",
];

/// JS 的 `\s`（含 `\ufeff`，不含 `\x1c-\x1f`）。
fn is_js_ws(c: char) -> bool {
    matches!(
        c,
        '\t' | '\n' | '\u{0b}' | '\u{0c}' | '\r' | ' ' | '\u{a0}' | '\u{1680}' | '\u{2000}'
            ..='\u{200a}'
                | '\u{2028}'
                | '\u{2029}'
                | '\u{202f}'
                | '\u{205f}'
                | '\u{3000}'
                | '\u{feff}'
    )
}

/// 按句切分（英文 `.!?` / 中文句号 + 空白，或换行）。
fn split_sentences(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    for chunk in text.split('\n') {
        // ⚠️ 不在「数字 + 点」后面切（否则 "1. Gather ..." 会被切成 "1." + "Gather ..."）
        let chars: Vec<(usize, char)> = chunk.char_indices().collect();
        let mut seg_start = 0usize;
        let mut i = 0usize;
        while i < chars.len() {
            if is_js_ws(chars[i].1) {
                let run_start = i;
                let mut j = i;
                while j < chars.len() && is_js_ws(chars[j].1) {
                    j += 1;
                }
                if run_start > 0 {
                    let prev = chars[run_start - 1].1;
                    let digit_dot =
                        prev == '.' && run_start >= 2 && chars[run_start - 2].1.is_ascii_digit();
                    if matches!(prev, '.' | '!' | '?' | '。' | '！' | '？') && !digit_dot {
                        let s = py_strip(&chunk[seg_start..chars[run_start].0]);
                        if !s.is_empty() {
                            out.push(s.to_owned());
                        }
                        seg_start = chars[j].0;
                    }
                }
                i = j;
            } else {
                i += 1;
            }
        }
        let s = py_strip(&chunk[seg_start..]);
        if !s.is_empty() {
            out.push(s.to_owned());
        }
    }
    out
}

/// 注意：`TRIGGER_WORDS` 里混了中文词，`to_lowercase` 对它们无影响。
fn has_trigger(s: &str) -> bool {
    let low = s.to_lowercase();
    TRIGGER_WORDS.iter().any(|w| low.contains(w))
}

/// 压缩后补回「触发条件」，直到描述 ≥ `min_chars`。
///
/// - 只补**压缩结果里还没有**的句子 ⇒ 不重复；
/// - 先补含触发词的句子，再按原文顺序补其余；
/// - 已经 ≥ `min_chars` ⇒ 原样返回（一个字都不动）。
pub fn keep_trigger(orig: &str, compressed: &str, min_chars: i64) -> String {
    if orig.is_empty() || py_len(compressed) as i64 >= min_chars {
        return compressed.to_owned();
    }
    let cands: Vec<String> = split_sentences(orig)
        .into_iter()
        .filter(|s| {
            let head = py_slice(s, 0, Some(24.min(py_len(s) as i64)));
            !head.is_empty() && !compressed.contains(&head)
        })
        .collect();
    let first: Vec<&String> = cands.iter().filter(|s| has_trigger(s)).collect();
    let rest: Vec<&String> = cands.iter().filter(|s| !has_trigger(s)).collect();
    let mut out = compressed.to_owned();
    for s in first.into_iter().chain(rest) {
        if py_len(&out) as i64 >= min_chars {
            break;
        }
        out = format!("{} {}", py_strip(&out), s);
    }
    out
}
