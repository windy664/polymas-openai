//! catalog —— 自动探测课程与上游模型，生成跨学期稳定的别名（TS `src/catalog/catalog.ts`）。
//!
//! ⚠️ **本刀只搬 select 依赖的部分**（Python 语义辅助 + 别名表核心）：
//! `truthy` / `strOf` / `strOr` / `pyIter` / `pyIterStrict` / `CatalogPyError`。
//! 课程/模型别名（含 GB2312 拼音表）与 tier 选路留到 catalog 那一刀 ——
//! 它们依赖 `gb2312.ts` 的 7445 条区位表，必须单独对拍，别混在 select 里。

use crate::protocol::pyjson::PyVal;
use crate::protocol::pystr::py_str;

/// 带 Python 异常类名的错误（判据逐字比「抛不抛 + 类名」）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CatalogPyError {
    pub py_name: String,
    pub message: String,
}

impl CatalogPyError {
    pub fn new(py_name: &str, message: impl Into<String>) -> Self {
        Self {
            py_name: py_name.to_owned(),
            message: message.into(),
        }
    }
}

impl std::fmt::Display for CatalogPyError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{}: {}", self.py_name, self.message)
    }
}

impl std::error::Error for CatalogPyError {}

/// Python `bool(v)`。
///
/// ⚠️ 不直接用 `pystr::py_truthy`：它对 **NaN 返回 false**，而 Python
///    `bool(float("nan"))` 是 True。这里按 Python 语义本地覆盖。
pub fn truthy(v: &PyVal) -> bool {
    match v {
        PyVal::None => false,
        PyVal::Bool(b) => *b,
        PyVal::Str(s) => !s.is_empty(),
        PyVal::Num(n) => {
            if n.is_float {
                // ⚠️ NaN / ±Infinity 都是 truthy；只有 0.0 / -0.0 是 falsy
                n.raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(true)
            } else {
                n.raw != "0" && n.raw != "-0"
            }
        }
        PyVal::List(items) => !items.is_empty(),
        PyVal::Dict(d) => !d.is_empty(),
    }
}

/// Python `str(v)`（float 的 NaN / ±Infinity 必须是小写 nan / inf / -inf）。
pub fn str_of(v: &PyVal) -> String {
    if let PyVal::Num(n) = v
        && n.is_float
    {
        let f = n.raw.parse::<f64>().unwrap_or(f64::NAN);
        if f.is_nan() {
            return "nan".to_owned();
        }
        if f == f64::INFINITY {
            return "inf".to_owned();
        }
        if f == f64::NEG_INFINITY {
            return "-inf".to_owned();
        }
    }
    py_str(v)
}

/// Python `str(v or "")`。
pub fn str_or(v: &PyVal) -> String {
    if truthy(v) { str_of(v) } else { String::new() }
}

/// Python `for c in x`（`x or []`）⇒ 元素列表。
pub fn py_iter(v: &PyVal) -> Result<Vec<PyVal>, CatalogPyError> {
    if !truthy(v) {
        return Ok(Vec::new());
    }
    match v {
        PyVal::List(items) => Ok(items.clone()),
        PyVal::Dict(d) => Ok(d.keys().map(|k| PyVal::Str(k.clone())).collect()),
        PyVal::Str(s) => Ok(s.chars().map(|c| PyVal::Str(c.to_string())).collect()),
        PyVal::Bool(_) => Err(CatalogPyError::new(
            "TypeError",
            "'bool' object is not iterable",
        )),
        PyVal::Num(n) => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object is not iterable",
                if n.is_float { "float" } else { "int" }
            ),
        )),
        PyVal::None => Ok(Vec::new()),
    }
}

/// Python `for c in x`（**没有** `or []` 兜底）⇒ 元素列表。
pub fn py_iter_strict(v: &PyVal) -> Result<Vec<PyVal>, CatalogPyError> {
    match v {
        PyVal::List(items) => Ok(items.clone()),
        PyVal::Dict(d) => Ok(d.keys().map(|k| PyVal::Str(k.clone())).collect()),
        PyVal::Str(s) => Ok(s.chars().map(|c| PyVal::Str(c.to_string())).collect()),
        PyVal::None => Err(CatalogPyError::new(
            "TypeError",
            "'NoneType' object is not iterable",
        )),
        PyVal::Bool(_) => Err(CatalogPyError::new(
            "TypeError",
            "'bool' object is not iterable",
        )),
        PyVal::Num(n) => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object is not iterable",
                if n.is_float { "float" } else { "int" }
            ),
        )),
    }
}

pub mod speed;

// ── GB2312 拼音首字母（生成表见 `gb2312_table.rs`）────────────────────

pub mod gb2312_table;

use base64::Engine as _;

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;

use crate::protocol::pyjson::{PyDict, py_lower, py_strip};

/// 单字符的 GB2312 区位码（不在表里 ⇒ None）。
pub fn gb_code(ch: char) -> Option<u32> {
    static MAP: OnceLock<HashMap<char, u16>> = OnceLock::new();
    let m = MAP.get_or_init(|| {
        let raw = base64::engine::general_purpose::STANDARD
            .decode(gb2312_table::CODES_B64)
            .expect("内置 base64");
        gb2312_table::CHARS
            .chars()
            .zip(
                raw.as_chunks::<2>()
                    .0
                    .iter()
                    .map(|b| u16::from_le_bytes(*b)),
            )
            .collect()
    });
    m.get(&ch).map(|c| *c as u32)
}

/// Python `_gb_code(s)`：编码后恰好 2 字节 ⇒ 区位码，否则 None。
///
/// ⚠️ 返回 **i64**：两个 ASCII 字符也凑满 2 字节，JS 侧 `(b0-0xa0)*100+(b1-0xa0)`
///    是**负数**（如 "ab" ⇒ -6362）；旧代码用 u32 相减会 overflow panic。
pub fn gb_code_str(s: &str) -> Option<i64> {
    let mut bytes: Vec<u8> = Vec::new();
    for ch in s.chars() {
        let cp = ch as u32;
        if cp < 0x80 {
            bytes.push(cp as u8);
            continue;
        }
        if let Some(code) = gb_code(ch) {
            bytes.push((code / 100) as u8 + 0xa0);
            bytes.push((code % 100) as u8 + 0xa0);
        }
    }
    if bytes.len() != 2 {
        return None;
    }
    Some((bytes[0] as i64 - 0xa0) * 100 + (bytes[1] as i64 - 0xa0))
}

/// 判据用：整张表按区位码升序。
pub fn gb_table_dump() -> Vec<(char, u16)> {
    let raw = base64::engine::general_purpose::STANDARD
        .decode(gb2312_table::CODES_B64)
        .expect("内置 base64");
    gb2312_table::CHARS
        .chars()
        .zip(
            raw.as_chunks::<2>()
                .0
                .iter()
                .map(|b| u16::from_le_bytes(*b)),
        )
        .collect()
}

fn py_is_ascii(s: &str) -> bool {
    s.is_ascii()
}

fn py_is_alnum_ascii(s: &str) -> bool {
    !s.is_empty() && s.chars().all(|c| c.is_ascii_alphanumeric())
}

fn ascii_upper(s: &str) -> String {
    s.chars()
        .map(|c| {
            if c.is_ascii_lowercase() {
                c.to_ascii_uppercase()
            } else {
                c
            }
        })
        .collect()
}

// ── 拼音首字母（GB2312 一级汉字按拼音排序 ⇒ 区位码二分）──────────────
//
// ⚠️ 参照字**必须是一级字**（区位码 ≤ 8794）：二级字码值巨大 ⇒ 破坏排序 ⇒ 二分全错。
const FIRST_TABLE: &[(char, char)] = &[
    ('A', '阿'),
    ('B', '八'),
    ('C', '擦'),
    ('D', '搭'),
    ('E', '蛾'),
    ('F', '发'),
    ('G', '噶'),
    ('H', '哈'),
    ('J', '击'),
    ('K', '喀'),
    ('L', '垃'),
    ('M', '妈'),
    ('N', '拿'),
    ('O', '哦'),
    ('P', '啪'),
    ('Q', '期'),
    ('R', '然'),
    ('S', '撒'),
    ('T', '塌'),
    ('W', '挖'),
    ('X', '昔'),
    ('Y', '压'),
    ('Z', '匝'),
];

struct Bound {
    keys: Vec<u32>,
    letters: Vec<char>,
}

fn bound() -> &'static Bound {
    static B: OnceLock<Bound> = OnceLock::new();
    B.get_or_init(|| {
        let mut items: Vec<(u32, char)> = Vec::new();
        for (letter, ch) in FIRST_TABLE {
            if let Some(code) = gb_code(*ch)
                && code != 0
            {
                items.push((code, *letter));
            }
        }
        items.sort();
        Bound {
            keys: items.iter().map(|x| x.0).collect(),
            letters: items.iter().map(|x| x.1).collect(),
        }
    })
}

/// 单字的拼音首字母（未知字 ⇒ 空串）。
pub fn pinyin_initial(ch: char) -> String {
    let s = ch.to_string();
    if py_is_ascii(&s) {
        return if py_is_alnum_ascii(&s) {
            ascii_upper(&s)
        } else {
            String::new()
        };
    }
    let Some(c) = gb_code(ch) else {
        return String::new();
    };
    let b = bound();
    // bisect_right(keys, c) - 1
    let mut lo = 0usize;
    let mut hi = b.keys.len();
    while lo < hi {
        let mid = (lo + hi) / 2;
        if b.keys[mid] <= c {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    if lo == 0 {
        String::new()
    } else {
        b.letters[lo - 1].to_string()
    }
}

/// Python `pinyin_initials`。
pub fn pinyin_initials(s: &str) -> String {
    let mut out = String::new();
    for ch in s.chars() {
        out.push_str(&pinyin_initial(ch));
    }
    py_lower(&out)
}

// ── 学期前后缀剥离 ────────────────────────────────────────────────

const S_CLASS: &str = "[\\t\\n\\x0B\\x0C\\r \\u{1c}-\\u{1f}\\u{85}\\u{a0}\
\\u{1680}\\u{2000}-\\u{200a}\\u{2028}\\u{2029}\\u{202f}\\u{205f}\\u{3000}]";

fn term_tail() -> &'static [Regex] {
    static R: OnceLock<Vec<Regex>> = OnceLock::new();
    R.get_or_init(|| {
        let s = S_CLASS;
        vec![
            Regex::new(&format!(
                "{s}*\\p{{Nd}}{{4}}{s}*年[{}\\u{{4e00}}-\\u{{9fff}}]*学期[^\\n]*\\z",
                &s[1..s.len() - 1]
            ))
            .expect("内置正则"),
            Regex::new(&format!(
                "{s}*\\p{{Nd}}{{4}}-\\p{{Nd}}{{4}}-\\p{{Nd}}+[^\\n]*\\z"
            ))
            .expect("内置正则"),
            Regex::new(&format!("{s}*\\p{{Nd}}{{4}}/\\p{{Nd}}{{4}}[^\\n]*\\z")).expect("内置正则"),
        ]
    })
}

fn term_head() -> &'static [Regex] {
    static R: OnceLock<Vec<Regex>> = OnceLock::new();
    R.get_or_init(|| {
        let s = S_CLASS;
        vec![
            Regex::new(&format!(
                "^{s}*\\p{{Nd}}{{2}}-\\p{{Nd}}{{2}}{s}*[（(]{s}*\\p{{Nd}}+{s}*[）)]{s}*"
            ))
            .expect("内置正则"),
            Regex::new(&format!(
                "^{s}*\\p{{Nd}}{{2}}-\\p{{Nd}}{{2}}(-\\p{{Nd}}+)?{s}*[-－]?{s}*"
            ))
            .expect("内置正则"),
            Regex::new(&format!(
                "^{s}*\\p{{Nd}}{{2}}{s}*[-－]{s}*\\p{{Nd}}{{2}}{s}*"
            ))
            .expect("内置正则"),
        ]
    })
}

/// Python `re.sub(pattern, "", s)` 且 pattern 以 `(?=\n?$)` 收尾：
/// 结尾换行**不参与**匹配、也不被删掉 ⇒ 先摘下来、跑完再挂回去。
fn sub_tail(rx: &Regex, s: &str) -> String {
    match s.strip_suffix('\n') {
        Some(body) => rx.replace_all(body, "").into_owned() + "\n",
        None => rx.replace_all(s, "").into_owned(),
    }
}

fn strip_chars(s: &str, chars: &str) -> String {
    let set: HashSet<char> = chars.chars().collect();
    let cps: Vec<char> = s.chars().collect();
    let mut i = 0;
    let mut j = cps.len();
    while i < j && set.contains(&cps[i]) {
        i += 1;
    }
    while j > i && set.contains(&cps[j - 1]) {
        j -= 1;
    }
    if i == 0 && j == cps.len() {
        s.to_owned()
    } else {
        cps[i..j].iter().collect()
    }
}

fn lstrip_chars(s: &str, chars: &str) -> String {
    let set: HashSet<char> = chars.chars().collect();
    let cps: Vec<char> = s.chars().collect();
    let mut i = 0;
    while i < cps.len() && set.contains(&cps[i]) {
        i += 1;
    }
    if i == 0 {
        s.to_owned()
    } else {
        cps[i..].iter().collect()
    }
}

/// Python `str.isdigit()`（⊃ isdecimal，多 128 个非 Nd 码点）。
pub fn py_is_digit(s: &str) -> bool {
    if s.is_empty() {
        return false;
    }
    static ND: OnceLock<Regex> = OnceLock::new();
    let nd = ND.get_or_init(|| Regex::new("^\\p{Nd}$").expect("内置正则"));
    const DIGIT_EXTRA: &[(u32, u32)] = &[
        (178, 179),
        (185, 185),
        (4969, 4977),
        (6618, 6618),
        (8304, 8304),
        (8308, 8313),
        (8320, 8329),
        (9312, 9320),
        (9332, 9340),
        (9352, 9360),
        (9450, 9450),
        (9461, 9469),
        (9471, 9471),
        (10102, 10110),
        (10112, 10120),
        (10122, 10130),
        (68160, 68163),
        (69216, 69224),
        (69714, 69722),
        (127232, 127242),
    ];
    for ch in s.chars() {
        let c = ch.to_string();
        if nd.is_match(&c) {
            continue;
        }
        let cp = ch as u32;
        if !DIGIT_EXTRA.iter().any(|(a, b)| cp >= *a && cp <= *b) {
            return false;
        }
    }
    true
}

/// 剥掉课程名里的**学期前后缀** ⇒ 「跨学期稳定的课名」。
pub fn strip_term(name: &PyVal) -> String {
    let orig = str_or(name);
    let mut s = py_strip(&orig).to_owned();
    for rx in term_tail() {
        s = sub_tail(rx, &s);
    }
    for rx in term_head() {
        s = rx.replace_all(&s, "").into_owned();
    }
    // ⚠️ 只剥空白和连字符，**不能剥括号**（「高等数学I(理)」的括号要留着）
    let stripped = strip_chars(&s, " -－");
    if !stripped.is_empty() {
        stripped
    } else {
        py_strip(&orig).to_owned()
    }
}

// ── SHA-1（Python hashlib.sha1(…).hexdigest()）────────────────────────

fn sha1_hex(data: &[u8]) -> String {
    let mut h: [u32; 5] = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
    let mut msg = data.to_vec();
    let bit_len = (data.len() as u64).wrapping_mul(8);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    for chunk in msg.chunks(64) {
        let mut w = [0u32; 80];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let (mut a, mut b, mut c, mut d, mut e) = (h[0], h[1], h[2], h[3], h[4]);
        for (i, wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A827999),
                20..=39 => (b ^ c ^ d, 0x6ED9EBA1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDC),
                _ => (b ^ c ^ d, 0xCA62C1D6),
            };
            let tmp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(*wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = tmp;
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
    }
    h.iter().map(|x| format!("{x:08x}")).collect()
}

/// 课程的**跨学期稳定**短键（拼音首字母）。
pub fn course_stable_key(name: &PyVal) -> String {
    let base = strip_term(name);
    let mut key = pinyin_initials(&base);
    // 只剩 ASCII 数字/字母时直接用（英文课名）
    let ascii_part: String = base.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
    if !ascii_part.is_empty() && key.is_empty() {
        key = py_lower(&ascii_part);
    }
    if key.is_empty() {
        format!("c{}", &sha1_hex(base.as_bytes())[..6])
    } else {
        key
    }
}

// ── 课程别名 ─────────────────────────────────────────────────────

/// 有 AI 学伴的课程类型（翻转课 spocCourse **没有** AI ⇒ 排除）。
pub const AI_COURSE_TYPES: &[&str] = &["hikeAiCourse", "mapCourse"];

fn course_name(c: &PyVal) -> String {
    if let PyVal::Dict(d) = c {
        if let Some(a) = d.get("courseName")
            && truthy(a)
        {
            return str_of(a);
        }
        if let Some(b) = d.get("name")
            && truthy(b)
        {
            return str_of(b);
        }
        return String::new();
    }
    if truthy(c) { str_of(c) } else { String::new() }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CourseItem {
    pub key: String,
    pub name: String,
    pub cid: String,
}

/// ⇒ `[{稳定键, 课程全名, courseId}]`，**只含有 AI 学伴**的课。
pub fn course_items(courses: &PyVal) -> Result<Vec<CourseItem>, CatalogPyError> {
    let mut out: Vec<CourseItem> = Vec::new();
    for c in py_iter(courses)? {
        let PyVal::Dict(d) = &c else {
            continue;
        };
        let ct = d.get("courseType");
        let ct_str = match ct {
            Some(v) if truthy(v) => str_of(v),
            _ => String::new(),
        };
        if !AI_COURSE_TYPES.contains(&ct_str.as_str()) {
            continue;
        }
        let name = course_name(&c);
        if name.is_empty() {
            continue;
        }
        let cid_v = d.get("courseId");
        let app_v = d.get("appCode");
        let cid = match cid_v {
            Some(v) if truthy(v) => str_of(v),
            _ => match app_v {
                Some(v) if truthy(v) => str_of(v),
                _ => String::new(),
            },
        };
        out.push(CourseItem {
            key: course_stable_key(&PyVal::Str(name.clone())),
            name,
            cid,
        });
    }
    Ok(out)
}

/// 探测到的课程 ⇒ `{稳定别名: 课程全名}`。
pub fn build_course_aliases(courses: &PyVal) -> Result<PyDict, CatalogPyError> {
    let mut out = PyDict::new();
    let mut used: HashSet<String> = HashSet::new();
    let items = course_items(courses)?;
    // 稳定键相同 ⇒ 用 courseId 哈希消歧（保证**跨学期不变**）
    let mut seen: HashMap<String, usize> = HashMap::new();
    for it in &items {
        *seen.entry(it.key.clone()).or_insert(0) += 1;
    }
    for it in &items {
        let mut alias = it.key.clone();
        if seen.get(&it.key).copied().unwrap_or(0) > 1 {
            let src = if it.cid.is_empty() { &it.name } else { &it.cid };
            alias = format!("{}-{}", it.key, &sha1_hex(src.as_bytes())[..4]);
        }
        let base = alias.clone();
        let mut i = 2usize;
        while used.contains(&alias) {
            alias = format!("{base}-{i}");
            i += 1;
        }
        used.insert(alias.clone());
        out.set(alias, PyVal::Str(it.name.clone()));
    }
    Ok(out)
}

/// 课程全名 ⇒ 稳定别名（与别名表**同源**）。
pub fn build_course_index(courses: &PyVal) -> Result<PyDict, CatalogPyError> {
    let al = build_course_aliases(courses)?;
    let mut out = PyDict::new();
    for (alias, name) in al.iter() {
        out.set(str_of(name), PyVal::Str(alias.clone()));
    }
    Ok(out)
}

// ── 模型短名 ─────────────────────────────────────────────────────

/// ⭐ **锁定旧短名**（opencode 配置里已在用 ⇒ 不能变）。
pub static PREFERRED_MODEL_SHORT: &[(&str, &str)] = &[
    ("glm-5.3", "glm"),
    ("qwen3.8-max", "qwen"),
    ("doubao-seed-2.1-pro", "doubao"),
];

/// agent 场景的**模型优先级**（= `auto` 的冷启动先验，按实测延迟排）。
pub static MODEL_PRIORITY: &[&str] = &[
    "deepseek-v4.1-flash",
    "qwen3.8-flash",
    "qwen3.7-max",
    "doubao-seed-evolving",
    "Doubao-Seed-2.0-mini",
    "glm-5.3-flash",
    "Doubao-Seed-2.1-turbo",
    "Doubao-Seed-2.1-pro",
    "qwen3.8-max",
    "glm-5.3",
];

/// ⇒ `[家族, 版本, 变体]`。
pub fn split_model_code(code: &PyVal) -> (String, String, String) {
    let s = py_lower(&str_or(code))
        .replace("seed-", "")
        .replace('_', "-");
    // Python `^([a-z]+)(.*)$`：`.` 不跨 \n、`$` 允许结尾换行
    let bytes: Vec<char> = s.chars().collect();
    let mut fi = 0usize;
    while fi < bytes.len() && bytes[fi].is_ascii_lowercase() {
        fi += 1;
    }
    if fi == 0 {
        return (s, String::new(), String::new());
    }
    let fam: String = bytes[..fi].iter().collect();
    let mut rest: String = bytes[fi..].iter().collect();
    if let Some(pos) = rest.find('\n')
        && pos != rest.len() - 1
    {
        // 正文里有换行 ⇒ `$` 不匹配 ⇒ fullmatch 失败
        return (s, String::new(), String::new());
    }
    if rest.ends_with('\n') {
        rest.pop();
    }
    let rest = lstrip_chars(&rest, "-");
    if rest.is_empty() {
        return (fam, String::new(), String::new());
    }
    let (head, tail) = match rest.find('-') {
        Some(i) => (rest[..i].to_owned(), rest[i + 1..].to_owned()),
        None => (rest.clone(), String::new()),
    };
    static VER: OnceLock<Regex> = OnceLock::new();
    let ver = VER.get_or_init(|| Regex::new("^v?\\p{Nd}+(\\.\\p{Nd}+)?$").expect("内置正则"));
    if ver.is_match(&head) {
        (fam, lstrip_chars(&head, "v"), tail)
    } else {
        (fam, String::new(), rest)
    }
}

/// 上游模型码 ⇒ `{短名: 模型码}`。
pub fn build_model_aliases(model_codes: &PyVal) -> Result<PyDict, CatalogPyError> {
    let mut codes: Vec<String> = Vec::new();
    // ⚠️ Python 是 `[str(c) for c in model_codes if c]` —— **没有** `or []` 兜底
    for c in py_iter_strict(model_codes)? {
        if truthy(&c) {
            codes.push(str_of(&c));
        }
    }
    let mut lower: HashMap<String, String> = HashMap::new();
    for c in &codes {
        lower.insert(py_lower(c), c.clone());
    }
    let mut out = PyDict::new();
    let mut used: HashSet<String> = HashSet::new();

    // ① 优先表先占坑
    for &(code_low, short) in PREFERRED_MODEL_SHORT {
        if let Some(real) = lower.get(code_low)
            && !real.is_empty()
            && !out.has(short)
        {
            out.set(short, PyVal::Str(real.clone()));
            used.insert(short.to_owned());
        }
    }

    // ② 其余按家族聚合
    let pref_present: HashSet<String> = PREFERRED_MODEL_SHORT
        .iter()
        .filter(|(code_low, _)| lower.contains_key(*code_low))
        .map(|(code_low, _)| (*code_low).to_owned())
        .collect();
    let rest: Vec<String> = codes
        .iter()
        .filter(|c| !pref_present.contains(&py_lower(c)))
        .cloned()
        .collect();
    let mut fams: Vec<(String, Vec<String>)> = Vec::new();
    let mut fam_at: HashMap<String, usize> = HashMap::new();
    for c in &rest {
        let fam = split_model_code(&PyVal::Str(c.clone())).0;
        match fam_at.get(&fam).copied() {
            Some(i) => fams[i].1.push(c.clone()),
            None => {
                fam_at.insert(fam.clone(), fams.len());
                fams.push((fam, vec![c.clone()]));
            }
        }
    }

    let alloc = |cand: &str, used: &mut HashSet<String>| -> String {
        let mut alias = cand.to_owned();
        let mut i = 2usize;
        while used.contains(&alias) {
            alias = format!("{cand}-{i}");
            i += 1;
        }
        used.insert(alias.clone());
        alias
    };

    /// 按候选顺序取第一个没被占用的；全占 ⇒ 最后一个 + 序号
    fn first_free(
        cands: &[String],
        used: &mut HashSet<String>,
        alloc: &dyn Fn(&str, &mut HashSet<String>) -> String,
    ) -> String {
        if let Some(free) = cands.iter().find(|c| !used.contains(*c)) {
            return alloc(free, used);
        }
        alloc(cands.last().expect("候选非空"), used)
    }

    for (fam, group) in &fams {
        if group.len() == 1 {
            let c = &group[0];
            let (_, ver, vari) = split_model_code(&PyVal::Str(c.clone()));
            // ⚠️ 家族名可能被优先表占了（如 `glm`）⇒ 退回「家族+变体」
            let mut cands: Vec<String> = vec![fam.clone()];
            if !vari.is_empty() && !py_is_digit(&vari) {
                cands.push(format!("{fam}-{vari}"));
            }
            if !ver.is_empty() {
                cands.push(format!(
                    "{fam}-{}{}",
                    ver.replace('.', ""),
                    if vari.is_empty() {
                        String::new()
                    } else {
                        format!("-{vari}")
                    }
                ));
            }
            let alias = first_free(&cands, &mut used, &alloc);
            out.set(alias, PyVal::Str(c.clone()));
            continue;
        }
        for c in group {
            let (_, ver, vari) = split_model_code(&PyVal::Str(c.clone()));
            let mut cand = if !vari.is_empty() && !py_is_digit(&vari) {
                format!("{fam}-{vari}")
            } else {
                fam.clone()
            };
            if used.contains(&cand) {
                cand = format!(
                    "{fam}-{}{}",
                    ver.replace('.', ""),
                    if vari.is_empty() {
                        String::new()
                    } else {
                        format!("-{vari}")
                    }
                );
            }
            let alias = alloc(&cand, &mut used);
            out.set(alias, PyVal::Str(c.clone()));
        }
    }
    Ok(out)
}

/// 探测结果 ⇒ **合并别名表** `{别名: 目标}`。
///
/// ⚠️ **只有课代表课（hikeAiCourse）才有组合别名**：图谱课的 Dify workflow 固定模型 ⇒ 切不动。
pub fn build_combined_aliases(
    courses: &PyVal,
    model_codes: &PyVal,
) -> Result<PyDict, CatalogPyError> {
    let mut out = PyDict::new();
    let index = build_course_index(courses)?;
    let mal = build_model_aliases(model_codes)?;

    // ① 课程别名（Python: for name, alias in index.items(): out.setdefault(alias, name)）
    for (name, alias) in index.iter() {
        let alias_s = str_of(alias);
        if !out.has(&alias_s) {
            out.set(alias_s, PyVal::Str(name.clone()));
        }
    }
    // ② 裸模型短名
    for (short, target) in mal.iter() {
        if !out.has(short) {
            out.set(short.clone(), PyVal::Str(str_of(target)));
        }
    }
    // ③ 组合别名（课代表课 × 上游模型）
    for c in py_iter(courses)? {
        let PyVal::Dict(d) = &c else {
            continue;
        };
        let ct = d.get("courseType");
        let ct_str = match ct {
            Some(v) if truthy(v) => str_of(v),
            _ => String::new(),
        };
        if ct_str != "hikeAiCourse" {
            continue;
        }
        let name = course_name(&c);
        // ⚠️ PyDict.get 的缺键返回值与 null 撞车 ⇒ 必须用 has() 区分
        if !index.has(&name) {
            continue;
        }
        let calias = str_of(index.get(&name).unwrap());
        if calias.is_empty() {
            continue;
        }
        for (short, target) in mal.iter() {
            let key = format!("{calias}-{short}");
            if !out.has(&key) {
                out.set(key, PyVal::Str(format!("{name}/{}", str_of(target))));
            }
        }
    }
    Ok(out)
}

// ── 档位（聪明档 / 快档）───────────────────────────────────────────

/// ⭐ 显式清单（2026-12-03 用户给的事实；名字里的 max/pro/flash 不代表智能水平）。
pub static DEFAULT_SMART_MODELS: &[&str] = &["glm-5.3", "deepseek-v4.1-flash"];
pub static DEFAULT_FAST_MODELS: &[&str] = &[];
/// 档位文件的环境变量（默认在 XDG 配置目录）。
pub const TIER_FILE_ENV: &str = "POLYMAS_TIER_FILE";
/// **旗舰模型**（质量最高）⇒ 知识问答泳道优先选它。
pub static FLAGSHIP_MODELS: &[&str] = &["glm-5.3"];

#[derive(Debug, Clone, Default, PartialEq)]
pub struct TierCache {
    pub mtime: f64,
    pub smart: Option<Vec<String>>,
    pub fast: Option<Vec<String>>,
    /// load_tiers 吞掉的异常**次数**（Python 没有；纪律③：静默失败必须留痕）
    pub swallowed: usize,
}

/// Python 的模块级 `_TIER_CACHE` 初值。
pub fn new_tier_cache() -> TierCache {
    TierCache::default()
}

/// 档位文件 IO（判据用虚拟文件系统，生产读盘）。
pub trait CatalogIo {
    fn getmtime(&self, path: &str) -> Result<f64, String>;
    /// 严格 UTF-8 解码（非法字节 ⇒ 错误；**不吞 BOM**）
    fn read_text(&self, path: &str) -> Result<String, String>;
}

/// 生产读盘 IO（判据用虚拟文件系统，见 tests）。
pub struct RealCatalogIo;

impl CatalogIo for RealCatalogIo {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        let m = std::fs::metadata(path).map_err(|e| e.to_string())?;
        let t = m.modified().map_err(|e| e.to_string())?;
        Ok(t.duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0))
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        let bytes = std::fs::read(path).map_err(|e| e.to_string())?;
        decode_utf8_strict(&bytes)
    }
}

/// 生产读盘 IO 的构造器（与 TS `realCatalogIo()` 同形）。
pub fn real_catalog_io() -> RealCatalogIo {
    RealCatalogIo
}

/// 严格 UTF-8 解码（非法字节抛错 ⇒ 对应 Python 的 UnicodeDecodeError）。
/// ⚠️ 不吞 BOM —— Python `open(encoding="utf-8")` 会保留 U+FEFF。
pub fn decode_utf8_strict(bytes: &[u8]) -> Result<String, String> {
    String::from_utf8(bytes.to_vec()).map_err(|_| "invalid utf-8".to_owned())
}

/// Python `open(…, encoding="utf-8")` 的 universal newlines：`\r\n` / `\r` ⇒ `\n`。
fn py_universal_newlines(s: &str) -> String {
    if !s.contains('\r') {
        return s.to_owned();
    }
    s.replace("\r\n", "\n").replace('\r', "\n")
}

/// Python `tier_file_path`（默认 `~/.config/polymas-openai/model_tiers.json`）。
pub fn tier_file_path(env: &dyn crate::config::Env) -> String {
    let raw = env.get(TIER_FILE_ENV).unwrap_or_default();
    let t = py_strip(&raw);
    if !t.is_empty() {
        return t.to_owned();
    }
    // ⚠️ HOME 存在时**原样用**（含空串）：与 TS 版一致（空串 ⇒ 路径以 `/` 开头），
    //    这也是判据 `tier_path_home_empty` 钉住的行为。只有 HOME 缺失才去找平台默认。
    let h = match env.get("HOME") {
        Some(v) => v,
        None => crate::sys::home_dir_from(&|k| env.get(k))
            .or_else(crate::sys::home_dir)
            .unwrap_or_default(),
    };
    format!("{h}/.config/polymas-openai/model_tiers.json")
}

/// ⇒ `[聪明档, 快档]`；优先读档位文件（改了即时生效），否则用内置默认。
pub fn load_tiers(
    cache: &mut TierCache,
    env: &dyn crate::config::Env,
    io: &dyn CatalogIo,
) -> (Vec<String>, Vec<String>) {
    let path = tier_file_path(env);
    let default_smart: Vec<String> = DEFAULT_SMART_MODELS
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    let default_fast: Vec<String> = DEFAULT_FAST_MODELS
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    let Ok(mtime) = io.getmtime(&path) else {
        cache.mtime = 0.0;
        cache.smart = Some(default_smart.clone());
        cache.fast = Some(default_fast.clone());
        return (default_smart, default_fast);
    };
    if cache.mtime != mtime || cache.smart.is_none() {
        let mut smart = default_smart.clone();
        let mut fast = default_fast.clone();
        let parsed = io.read_text(&path).and_then(|text| {
            crate::protocol::pyjson::py_loads(&py_universal_newlines(&text))
                .map_err(|_| "JSONDecodeError".to_owned())
        });
        match parsed {
            Ok(PyVal::Dict(j)) => {
                if let Some(PyVal::List(sj)) = j.get("smart") {
                    smart = sj.iter().map(str_of).collect();
                }
                if let Some(PyVal::List(fj)) = j.get("fast") {
                    fast = fj.iter().map(str_of).collect();
                }
            }
            Ok(_) => {}
            Err(_) => {
                // ⚠️ 照搬 Python 的 `except Exception: pass`（行为一致），但留痕。
                cache.swallowed += 1;
            }
        }
        cache.mtime = mtime;
        cache.smart = Some(smart);
        cache.fast = Some(fast);
    }
    (
        cache.smart.clone().unwrap_or_default(),
        cache.fast.clone().unwrap_or_default(),
    )
}

/// ⇒ 这个模型属于哪一档：`"smart"` 或 `"fast"`。
pub fn model_tier(
    code: &PyVal,
    cache: &mut TierCache,
    env: &dyn crate::config::Env,
    io: &dyn CatalogIo,
) -> String {
    let c = py_strip(&str_or(code)).to_owned();
    if c.is_empty() {
        return "fast".to_owned();
    }
    let (smart, fast) = load_tiers(cache, env, io);
    if smart.contains(&c) {
        return "smart".to_owned();
    }
    if fast.contains(&c) {
        return "fast".to_owned();
    }
    // 未知模型 ⇒ 保守算快档（聪明档只放**已确认**的）
    "fast".to_owned()
}

/// ⇒ `[聪明档列表, 快档列表]`（保持传入顺序）。
pub fn split_by_tier(
    codes: &PyVal,
    cache: &mut TierCache,
    env: &dyn crate::config::Env,
    io: &dyn CatalogIo,
) -> Result<(Vec<PyVal>, Vec<PyVal>), CatalogPyError> {
    let mut smart: Vec<PyVal> = Vec::new();
    let mut fast: Vec<PyVal> = Vec::new();
    for c in py_iter(codes)? {
        if model_tier(&c, cache, env, io) == "smart" {
            smart.push(c);
        } else {
            fast.push(c);
        }
    }
    Ok((smart, fast))
}

/// 按**优先级表**挑一个模型码（表里没有的 ⇒ 用探测到的第一个）。
pub fn pick_model(model_codes: &PyVal, priority: Option<&PyVal>) -> Result<PyVal, CatalogPyError> {
    let pri: PyVal = match priority {
        Some(p) => p.clone(),
        None => PyVal::List(
            MODEL_PRIORITY
                .iter()
                .map(|s| PyVal::Str((*s).to_owned()))
                .collect(),
        ),
    };
    let mut lower = PyDict::new();
    // ⚠️ 两处都没有 `or []` 兜底
    for c in py_iter_strict(model_codes)? {
        lower.set(py_lower(&str_of(&c)), c);
    }
    for p in py_iter_strict(&pri)? {
        if let Some(hit) = lower.get(&py_lower(&str_of(&p)))
            && truthy(hit)
        {
            return Ok(hit.clone());
        }
    }
    // Python: `str(model_codes[0]) if model_codes else ""`
    if !truthy(model_codes) {
        return Ok(PyVal::Str(String::new()));
    }
    Ok(PyVal::Str(str_of(&py_index0(model_codes)?)))
}

/// 候选里有没有**旗舰**（质量最高）⇒ 有就返回它。
pub fn pick_flagship(model_codes: &PyVal) -> Result<PyVal, CatalogPyError> {
    let mut lower = PyDict::new();
    // ⚠️ 没有 `or []` 兜底
    for c in py_iter_strict(model_codes)? {
        lower.set(py_lower(&str_of(&c)), c);
    }
    for f in FLAGSHIP_MODELS {
        if let Some(hit) = lower.get(&py_lower(f))
            && truthy(hit)
        {
            return Ok(hit.clone());
        }
    }
    Ok(PyVal::Str(String::new()))
}

/// Python `x[0]`（x 已确认为真值）。
/// Python `v[0]`（list / str / dict 三种；其余 TypeError，缺失 IndexError/KeyError）。
fn py_index0(v: &PyVal) -> Result<PyVal, CatalogPyError> {
    match v {
        PyVal::List(items) => items
            .first()
            .cloned()
            .ok_or_else(|| CatalogPyError::new("IndexError", "list index out of range")),
        PyVal::Str(s) => s
            .chars()
            .next()
            .map(|c| PyVal::Str(c.to_string()))
            .ok_or_else(|| CatalogPyError::new("IndexError", "string index out of range")),
        PyVal::Dict(d) => d
            .get("0")
            .cloned()
            .ok_or_else(|| CatalogPyError::new("KeyError", "0")),
        other => Err(CatalogPyError::new(
            "TypeError",
            format!(
                "'{}' object is not subscriptable",
                crate::gateway::runtime::py_type_name(other)
            ),
        )),
    }
}
