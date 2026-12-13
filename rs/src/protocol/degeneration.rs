//! degeneration —— 上游**退化输出**（成片孤立原生闭合标签 / 标签汤）的塌陷与熔断。
//!
//! TS `src/protocol/degeneration.ts`（208 行）的逐条移植（2026-12-13）。
//!
//! ⭐ 事故形状：上游吐**无限的** `</｜DSML｜>`（成百上千个无名闭合标签），
//! 旧兜底（只认块/信封 span）一个 span 都不产生 ⇒ 整坨当正文发客户端 ⇒ 存历史 ⇒
//! 下一轮当 `[助手]` 喂回上游 ⇒ **自我强化**。
//!
//! ⇒ 三条规则（全部保留原文里的时间线）：
//! ① 空白分隔的标签组里**含残片且 ≥3** ⇒ 整组删（合法嵌套里不会出现残片）；
//! ② 成片**空开标签**（`<｜DSML｜>` / `<｜DSML｜ calls>` 交替）⇒ 整组删；
//! ③ 剩下的按**嵌套深度**判孤儿：只有 `depth == 0` 的收口才算孤儿，
//!    合法三层嵌套的 3 个收口全在 `depth > 0`（曾因「连片就删」把合法块吃掉 ⇒ 502）。
//!
//! ⛔ 纪律⑦：塌陷**不留任何标记**，只把删掉的个数 `n` 交给日志。

use std::sync::OnceLock;

use regex::Regex;

/// 连写多少个孤立闭合标签才算「成片」⇒ 塌陷。
pub const STRAY_CLOSER_MIN_RUN: usize = 3;

/// 累计数到多少个孤立闭合标签 ⇒ 熔断（停止读上游）。
pub const LOOP_TRIP_CLOSERS: usize = 512;

/// 「垃圾字符」：夹在 `</` 与 `DSML` 之间、或 `DSML` 与 `>` 之间。
const JUNK: &str = r"[^<>\s\u{feff}]{0,4}";

const CLOSER_SRC: &str = r"<[/][ \t]*%J%DSML%J%[ \t]*>";
const OPEN_SRC: &str = r"<[ \t]*%J%DSML[^<>]*>";
const FRAG_SRC: &str = r"%J%DSML%J%[ \t]*>";

fn with_junk(src: &str) -> String {
    // `JUNK` 里含 `{0,4}`，用 replace 拼成完整正则（避免格式串把量词吃掉）。
    src.replace("%J%", JUNK)
}

fn stray_closer_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&with_junk(CLOSER_SRC)).expect("内置正则"))
}

fn token_src() -> String {
    format!(
        "(?:{}|{}|{})",
        with_junk(CLOSER_SRC),
        with_junk(OPEN_SRC),
        with_junk(FRAG_SRC)
    )
}

fn stray_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(&token_src()).expect("内置正则"))
}

fn bare_open_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(&format!(r"\A<[ \t]*{JUNK}DSML{JUNK}[ \t]*>\z")).expect("内置正则")
    })
}

/// 数一段文本里有多少个孤立闭合标签（只数，不改）。
pub fn count_stray_closers(text: &str) -> usize {
    if text.is_empty() || !text.contains("DSML") {
        return 0;
    }
    stray_closer_re().find_iter(text).count()
}

/// 数一段文本里有多少个退化记号（闭合标签 + 空开标签 + 残片）。
fn count_stray_tokens(text: &str) -> usize {
    stray_token_re().find_iter(text).count()
}

fn is_gap_ws(s: &str) -> bool {
    s.chars().all(|c| matches!(c, ' ' | '\t' | '\r' | '\n'))
}

fn is_ws_char(c: char) -> bool {
    matches!(c, ' ' | '\t' | '\r' | '\n')
}

/// 一个退化记号：起点 / 终点（字节）+ 类型（0 开标签 / 1 闭合标签 / 2 残片）。
struct Tok {
    start: usize,
    end: usize,
    kind: u8,
}

/// 把**孤儿**退化记号成片删掉（连带片内空白）。
///
/// 返回 `out` = 清洗后的文本；`n` = **删掉的退化记号个数**（纪律③：吞掉必须能看见）。
pub fn collapse_stray_closers(text: &str) -> (String, usize) {
    if text.is_empty() || !text.contains("DSML") {
        return (text.to_owned(), 0);
    }
    let toks: Vec<Tok> = stray_token_re()
        .find_iter(text)
        .map(|m| {
            let s = m.as_str();
            let kind = if s.starts_with("</") {
                1
            } else if s.starts_with('<') {
                0
            } else {
                2
            };
            Tok {
                start: m.start(),
                end: m.end(),
                kind,
            }
        })
        .collect();
    if toks.is_empty() {
        return (text.to_owned(), 0);
    }

    // ① 先按「空白分隔的标签组」切：组里含残片且 ≥3 ⇒ 整组删；成片空开标签也删。
    let mut deleted = vec![0u8; toks.len()];
    {
        let mut i = 0usize;
        while i < toks.len() {
            let mut j = i;
            while j + 1 < toks.len() && is_gap_ws(&text[toks[j].end..toks[j + 1].start]) {
                j += 1;
            }
            let size = j - i + 1;
            let mut frags = 0usize;
            let mut opens = 0usize;
            let mut bare = 0usize;
            for k in i..=j {
                if toks[k].kind == 2 {
                    frags += 1;
                }
                if toks[k].kind == 0 {
                    opens += 1;
                    if bare_open_re().is_match(&text[toks[k].start..toks[k].end]) {
                        bare += 1;
                    }
                }
            }
            // ⭐ 成片的**空开标签**（一个闭合都没有、也没有残片）
            let open_soup = size >= STRAY_CLOSER_MIN_RUN && opens == size && bare > 0;
            if (size >= STRAY_CLOSER_MIN_RUN && frags > 0) || open_soup {
                for d in deleted.iter_mut().take(j + 1).skip(i) {
                    *d = 1;
                }
            }
            i = j + 1;
        }
    }

    // ② 剩下的按嵌套深度判孤儿：只有 depth == 0 的收口才算孤儿。
    let mut depth = 0i64;
    for i in 0..toks.len() {
        if deleted[i] != 0 {
            continue;
        }
        let k = toks[i].kind;
        if k == 0 {
            depth += 1;
            continue;
        }
        if k == 1 && depth > 0 {
            depth -= 1;
            continue;
        }
        if k == 1 {
            deleted[i] = 2; // 2 = 孤儿收口（待成片判定）
        }
    }

    let mut cuts: Vec<(usize, usize)> = Vec::new();
    {
        let mut i = 0usize;
        while i < toks.len() {
            if deleted[i] == 0 {
                i += 1;
                continue;
            }
            let mut j = i;
            while j + 1 < toks.len()
                && deleted[j + 1] != 0
                && is_gap_ws(&text[toks[j].end..toks[j + 1].start])
            {
                j += 1;
            }
            let size = j - i + 1;
            // ① 的整组删除已经满足阈值；② 的孤儿组仍要求 ≥ STRAY_CLOSER_MIN_RUN
            let whole_group = deleted[i] == 1 && deleted[j] == 1;
            if whole_group || size >= STRAY_CLOSER_MIN_RUN {
                // 连带前面的空白一起删（与旧实现「(?:空白*标签){3,}」口径一致）
                let mut s = toks[i].start;
                while s > 0 {
                    let Some((idx, c)) = text[..s].char_indices().next_back() else {
                        break;
                    };
                    if is_ws_char(c) {
                        s = idx;
                    } else {
                        break;
                    }
                }
                cuts.push((s, toks[j].end));
            }
            i = j + 1;
        }
    }
    if cuts.is_empty() {
        return (text.to_owned(), 0);
    }

    let mut out = String::new();
    let mut last = 0usize;
    let mut n = 0usize;
    for (s, e) in cuts {
        out.push_str(&text[last..s]);
        n += count_stray_tokens(&text[s..e]);
        last = e;
    }
    out.push_str(&text[last..]);
    (out, n)
}

/// 熔断器：边收边数，累计到 `limit` 就 tripped ⇒ 调用方 **停止读上游**。
///
/// ⚠️ 只数不塌陷（塌陷由 [`collapse_stray_closers`] 做），所以两条流式路径都能共用。
#[derive(Debug, Clone)]
pub struct NativeLoopGuard {
    /// 累计数到的孤立闭合标签数
    pub seen: usize,
    /// 到阈值了：上游在退化输出，别再等它
    pub tripped: bool,
    limit: usize,
}

impl NativeLoopGuard {
    pub fn new(limit: usize) -> Self {
        Self {
            seen: 0,
            tripped: false,
            limit: if limit > 0 { limit } else { LOOP_TRIP_CLOSERS },
        }
    }

    /// 数一个 chunk；返回 tripped。
    pub fn scan(&mut self, chunk: &str) -> bool {
        if self.tripped {
            return true;
        }
        if chunk.is_empty() || !chunk.contains("DSML") {
            return false;
        }
        self.seen += count_stray_closers(chunk);
        if self.seen >= self.limit {
            self.tripped = true;
        }
        self.tripped
    }
}

impl Default for NativeLoopGuard {
    fn default() -> Self {
        Self::new(LOOP_TRIP_CLOSERS)
    }
}
