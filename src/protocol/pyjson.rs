//! pyjson —— Python `json` / `str` 语义的逐条移植（协议解析层的地基）。
//!
//! ⭐ 为什么不能直接用 `serde_json`：
//! 1. 这个网关一半的工作是「救非法 JSON」⇒ 必须知道 Python `json.loads` **拒绝什么**
//!    （裸控制字符 / 非法转义 / 尾逗号 / 单引号 / 前导零 / 多余数据 …）。
//! 2. args 字符串要**逐字**等于 Python 的 `json.dumps(ensure_ascii=False)`：
//!    分隔符是 `", "` / `": "`，float 的 repr 规则不同（2.10→2.1、13e2→1300.0、1e16→1e+16），
//!    int 是任意精度，dict 键序 = 插入序（重复键「首次位置、末次值」）。
//! 3. `len()` 数的是**码点**；`str.strip()` 的空白集合与 Rust 的 `trim()` 不同
//!    （Python 含 `\x1c`-`\x1f`、`\x85`，不含 `\ufeff`）。
//!
//! 判据：`tools/gen_pyjson_vectors.py` 用 **CPython 本身**生成期望表
//! （`tools/fixtures/pyjson_vectors.json`），集成判据见 `rs/tests/pyjson_vectors.rs`。
//!
//! ⚠️ 已知差异（唯一一处）：Python 允许字符串里出现**孤立代理**（`"\ud800"`），
//!    Rust 的 `String` 装不下 ⇒ 这里统一替换成 U+FFFD，并在解析结果里保留原样长度。

use indexmap::IndexMap;
use num_bigint::BigInt;
use std::str::FromStr;

// ── Python 空白 ─────────────────────────────────────────────────────────

/// Python `str.isspace()` 覆盖的字符。Rust 的 `char::is_whitespace` 覆盖其中大部分，
/// 但**不含** `\x1c`..`\x1f`（Python 认为它们是空白）；也**不含** `\ufeff`（两边一致）。
/// `tests::py_strip_matches_config` 会盯着这里与 `config::is_py_ws` 不漂移。
pub fn is_py_ws(c: char) -> bool {
    matches!(c, '\u{1c}'..='\u{1f}') || c.is_whitespace()
}

pub fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_ws)
}

pub fn py_lstrip(s: &str) -> &str {
    s.trim_start_matches(is_py_ws)
}

pub fn py_rstrip(s: &str) -> &str {
    s.trim_end_matches(is_py_ws)
}

/// Python `len(str)`：码点数（Rust 的 `chars().count()` 等价）。
pub fn py_len(s: &str) -> usize {
    s.chars().count()
}

/// Python `str.lower()`。
pub fn py_lower(s: &str) -> String {
    s.to_lowercase()
}

/// Python 字符串比较：按**码点**，前缀更短者更小。
///
/// UTF-8 的字节序与码点序一致 ⇒ 直接用 `Ord` 与 Python 的 `<` 等价。
pub fn py_cmp(a: &str, b: &str) -> std::cmp::Ordering {
    a.cmp(b)
}

/// Python `sorted(strings)`
pub fn py_sorted<S: AsRef<str>>(items: &[S]) -> Vec<String> {
    let mut out: Vec<String> = items.iter().map(|s| s.as_ref().to_owned()).collect();
    out.sort();
    out
}

// ── 值模型 ──────────────────────────────────────────────────────────────

/// Python dict：插入序 + 重复键「首次位置、末次值」（`IndexMap::insert` 正好是这个语义）。
#[derive(Debug, Clone, Default, PartialEq)]
pub struct PyDict {
    map: IndexMap<String, PyVal>,
}

impl PyDict {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn set(&mut self, key: impl Into<String>, value: PyVal) {
        self.map.insert(key.into(), value);
    }

    /// Python `dict.get(k)`：缺键返回 `None`。
    pub fn get(&self, key: &str) -> Option<&PyVal> {
        self.map.get(key)
    }

    pub fn has(&self, key: &str) -> bool {
        self.map.contains_key(key)
    }

    pub fn iter(&self) -> impl Iterator<Item = (&String, &PyVal)> {
        self.map.iter()
    }

    pub fn keys(&self) -> impl Iterator<Item = &String> {
        self.map.keys()
    }

    pub fn len(&self) -> usize {
        self.map.len()
    }

    pub fn is_empty(&self) -> bool {
        self.map.is_empty()
    }
}

/// Python int / float：**保留原文**，dump 时按 Python 规则重新格式化。
#[derive(Debug, Clone, PartialEq)]
pub struct PyNum {
    pub raw: String,
    pub is_float: bool,
}

impl PyNum {
    /// 按 Python 规则判定 int/float：带小数点或指数 ⇒ float；`NaN`/`Infinity` 也是 float。
    pub fn new(raw: impl Into<String>) -> Self {
        let raw = raw.into();
        let is_float = raw.contains('.')
            || raw.contains('e')
            || raw.contains('E')
            || raw == "NaN"
            || raw == "Infinity"
            || raw == "-Infinity";
        Self { raw, is_float }
    }

    pub fn from_i64(v: i64) -> Self {
        Self::new(v.to_string())
    }
}

/// Python 值。
#[derive(Debug, Clone, PartialEq)]
pub enum PyVal {
    None,
    Bool(bool),
    Num(PyNum),
    Str(String),
    List(Vec<PyVal>),
    Dict(PyDict),
}

impl PyVal {
    pub fn as_str(&self) -> Option<&str> {
        match self {
            Self::Str(s) => Some(s),
            _ => None,
        }
    }

    pub fn as_list(&self) -> Option<&[PyVal]> {
        match self {
            Self::List(v) => Some(v),
            _ => None,
        }
    }

    pub fn as_dict(&self) -> Option<&PyDict> {
        match self {
            Self::Dict(d) => Some(d),
            _ => None,
        }
    }

    pub fn as_num(&self) -> Option<&PyNum> {
        match self {
            Self::Num(n) => Some(n),
            _ => None,
        }
    }

    pub fn is_none(&self) -> bool {
        matches!(self, Self::None)
    }
}

// ── json.loads ──────────────────────────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LoadError {
    /// 文件开头有 UTF-8 BOM（Python: "Unexpected UTF-8 BOM"）
    Bom,
    /// 值还没读完就到头了
    UnexpectedEnd,
    /// 字面量不认（`tru` / `nul` / `NaNx` …）
    InvalidLiteral,
    /// 数字不合 JSON 文法（`01` / `1.` / `.5` / `+1` / `1e` …）
    InvalidNumber,
    /// 非法转义（`\q` / `\u12` …）
    InvalidEscape,
    /// 字符串里的裸控制字符（< 0x20）
    ControlChar,
    /// 值后面还有东西（`null x` / `01` 的第二位）
    TrailingData,
    /// 结构字符不对（`{"a" 1}` / `[,]` …）
    UnexpectedChar,
    /// 嵌套超过 1000 层（Python 的 C 扫描器会 RecursionError，被上层吞成「解析失败」）
    TooDeep,
}

impl std::fmt::Display for LoadError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let s = match self {
            Self::Bom => "unexpected UTF-8 BOM",
            Self::UnexpectedEnd => "unexpected end of input",
            Self::InvalidLiteral => "invalid literal",
            Self::InvalidNumber => "invalid number",
            Self::InvalidEscape => "invalid \\uXXXX escape",
            Self::ControlChar => "invalid control character in string",
            Self::TrailingData => "extra data",
            Self::UnexpectedChar => "unexpected character",
            Self::TooDeep => "too deeply nested",
        };
        f.write_str(s)
    }
}

impl std::error::Error for LoadError {}

/// Python 的 C 扫描器用递归实现，深层嵌套会 RecursionError。
const MAX_DEPTH: usize = 1000;

struct Parser {
    c: Vec<char>,
    i: usize,
    depth: usize,
}

impl Parser {
    fn peek(&self) -> Option<char> {
        self.c.get(self.i).copied()
    }

    fn peek_at(&self, off: usize) -> Option<char> {
        self.c.get(self.i + off).copied()
    }

    fn bump(&mut self) -> Option<char> {
        let c = self.peek()?;
        self.i += 1;
        Some(c)
    }

    /// JSON 的空白只有这四个（Python `json` 也只认这四个）
    fn skip_ws(&mut self) {
        while matches!(self.peek(), Some(' ' | '\t' | '\n' | '\r')) {
            self.i += 1;
        }
    }

    fn expect(&mut self, word: &str) -> Result<(), LoadError> {
        for want in word.chars() {
            if self.bump() != Some(want) {
                return Err(LoadError::InvalidLiteral);
            }
        }
        Ok(())
    }

    fn value(&mut self) -> Result<PyVal, LoadError> {
        match self.peek() {
            None => Err(LoadError::UnexpectedEnd),
            Some('{') => self.object(),
            Some('[') => self.array(),
            Some('"') => Ok(PyVal::Str(self.string()?)),
            Some('t') => {
                self.expect("true")?;
                Ok(PyVal::Bool(true))
            }
            Some('f') => {
                self.expect("false")?;
                Ok(PyVal::Bool(false))
            }
            Some('n') => {
                self.expect("null")?;
                Ok(PyVal::None)
            }
            Some('N') => {
                self.expect("NaN")?;
                Ok(PyVal::Num(PyNum::new("NaN")))
            }
            Some('I') => {
                self.expect("Infinity")?;
                Ok(PyVal::Num(PyNum::new("Infinity")))
            }
            Some('-') => {
                if self.starts_with("-Infinity") {
                    self.i += 9;
                    return Ok(PyVal::Num(PyNum::new("-Infinity")));
                }
                self.number()
            }
            Some(c) if c.is_ascii_digit() => self.number(),
            Some(_) => Err(LoadError::UnexpectedChar),
        }
    }

    fn starts_with(&self, word: &str) -> bool {
        word.chars()
            .enumerate()
            .all(|(off, want)| self.peek_at(off) == Some(want))
    }

    /// JSON 数字文法：`-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][-+]?\d+)?`
    fn number(&mut self) -> Result<PyVal, LoadError> {
        let start = self.i;
        if self.peek() == Some('-') {
            self.i += 1;
        }
        match self.peek() {
            Some('0') => self.i += 1,
            Some(c) if c.is_ascii_digit() => {
                while matches!(self.peek(), Some(d) if d.is_ascii_digit()) {
                    self.i += 1;
                }
            }
            _ => return Err(LoadError::InvalidNumber),
        }
        if self.peek() == Some('.') {
            self.i += 1;
            if !matches!(self.peek(), Some(d) if d.is_ascii_digit()) {
                return Err(LoadError::InvalidNumber);
            }
            while matches!(self.peek(), Some(d) if d.is_ascii_digit()) {
                self.i += 1;
            }
        }
        if matches!(self.peek(), Some('e' | 'E')) {
            self.i += 1;
            if matches!(self.peek(), Some('+' | '-')) {
                self.i += 1;
            }
            if !matches!(self.peek(), Some(d) if d.is_ascii_digit()) {
                return Err(LoadError::InvalidNumber);
            }
            while matches!(self.peek(), Some(d) if d.is_ascii_digit()) {
                self.i += 1;
            }
        }
        let raw: String = self.c[start..self.i].iter().collect();
        Ok(PyVal::Num(PyNum::new(raw)))
    }

    fn object(&mut self) -> Result<PyVal, LoadError> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return Err(LoadError::TooDeep);
        }
        self.i += 1; // {
        let mut d = PyDict::new();
        self.skip_ws();
        if self.peek() == Some('}') {
            self.i += 1;
            self.depth -= 1;
            return Ok(PyVal::Dict(d));
        }
        loop {
            self.skip_ws();
            if self.peek() != Some('"') {
                return Err(LoadError::UnexpectedChar);
            }
            let k = self.string()?;
            self.skip_ws();
            if self.peek() != Some(':') {
                return Err(LoadError::UnexpectedChar);
            }
            self.i += 1;
            self.skip_ws();
            let v = self.value()?;
            d.set(k, v);
            self.skip_ws();
            match self.peek() {
                Some(',') => {
                    self.i += 1;
                }
                Some('}') => {
                    self.i += 1;
                    break;
                }
                _ => return Err(LoadError::UnexpectedChar),
            }
        }
        self.depth -= 1;
        Ok(PyVal::Dict(d))
    }

    fn array(&mut self) -> Result<PyVal, LoadError> {
        self.depth += 1;
        if self.depth > MAX_DEPTH {
            return Err(LoadError::TooDeep);
        }
        self.i += 1; // [
        let mut out: Vec<PyVal> = Vec::new();
        self.skip_ws();
        if self.peek() == Some(']') {
            self.i += 1;
            self.depth -= 1;
            return Ok(PyVal::List(out));
        }
        loop {
            self.skip_ws();
            out.push(self.value()?);
            self.skip_ws();
            match self.peek() {
                Some(',') => {
                    self.i += 1;
                }
                Some(']') => {
                    self.i += 1;
                    break;
                }
                _ => return Err(LoadError::UnexpectedChar),
            }
        }
        self.depth -= 1;
        Ok(PyVal::List(out))
    }

    fn hex4(&mut self) -> Result<u32, LoadError> {
        let mut v: u32 = 0;
        for _ in 0..4 {
            let c = self.bump().ok_or(LoadError::InvalidEscape)?;
            let d = c.to_digit(16).ok_or(LoadError::InvalidEscape)?;
            v = v * 16 + d;
        }
        Ok(v)
    }

    fn string(&mut self) -> Result<String, LoadError> {
        self.i += 1; // 开引号
        let mut out = String::new();
        loop {
            match self.peek() {
                None => return Err(LoadError::UnexpectedEnd),
                Some('"') => {
                    self.i += 1;
                    return Ok(out);
                }
                Some('\\') => {
                    self.i += 1;
                    let e = self.bump().ok_or(LoadError::UnexpectedEnd)?;
                    match e {
                        '"' => out.push('"'),
                        '\\' => out.push('\\'),
                        '/' => out.push('/'),
                        'b' => out.push('\u{08}'),
                        'f' => out.push('\u{0c}'),
                        'n' => out.push('\n'),
                        'r' => out.push('\r'),
                        't' => out.push('\t'),
                        'u' => {
                            let hi = self.hex4()?;
                            if (0xd800..=0xdbff).contains(&hi) {
                                if self.peek() == Some('\\') && self.peek_at(1) == Some('u') {
                                    let save = self.i;
                                    self.i += 2;
                                    let lo = self.hex4()?;
                                    if (0xdc00..=0xdfff).contains(&lo) {
                                        let cp = 0x10000 + ((hi - 0xd800) << 10) + (lo - 0xdc00);
                                        out.push(
                                            char::from_u32(cp).ok_or(LoadError::InvalidEscape)?,
                                        );
                                    } else {
                                        // 低代理不配对：退回，让后面那个 \uXXXX 自己再算一次
                                        self.i = save;
                                        out.push('\u{fffd}');
                                    }
                                } else {
                                    out.push('\u{fffd}');
                                }
                            } else if (0xdc00..=0xdfff).contains(&hi) {
                                out.push('\u{fffd}');
                            } else {
                                out.push(char::from_u32(hi).ok_or(LoadError::InvalidEscape)?);
                            }
                        }
                        _ => return Err(LoadError::InvalidEscape),
                    }
                }
                Some(c) if (c as u32) < 0x20 => return Err(LoadError::ControlChar),
                Some(c) => {
                    self.i += 1;
                    out.push(c);
                }
            }
        }
    }
}

/// Python `json.loads(s)`（严格模式，不吞尾逗号/单引号）。
pub fn py_loads(text: &str) -> Result<PyVal, LoadError> {
    if text.starts_with('\u{feff}') {
        return Err(LoadError::Bom);
    }
    let mut p = Parser {
        c: text.chars().collect(),
        i: 0,
        depth: 0,
    };
    p.skip_ws();
    let v = p.value()?;
    p.skip_ws();
    if p.i != p.c.len() {
        return Err(LoadError::TrailingData);
    }
    Ok(v)
}

/// 只要 `成功/失败`（TS `pyLoads` 的 `{ok}` 形状）。
pub fn py_loads_ok(text: &str) -> Option<PyVal> {
    py_loads(text).ok()
}

// 让 `BigInt` 的导入在上面就用得上（int 任意精度 repr 在 py_num_repr 里）
#[allow(unused_imports)]
use num_bigint as _num_bigint_used;
#[allow(unused_imports)]
use std::str::FromStr as _;

// ── json.dumps(ensure_ascii=False) ──────────────────────────────────────

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DumpError {
    /// 数字原文不是 Python 能认的（不该出现；出现就是上游给了怪物）
    InvalidNumber(String),
}

impl std::fmt::Display for DumpError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidNumber(v) => write!(f, "invalid number for dumps: {v:?}"),
        }
    }
}

impl std::error::Error for DumpError {}

/// Python json 的字符串转义：只转义 `"` `\` 与 <0x20 的控制字符
/// （0x7f 与非 ASCII **原样**，这是 ensure_ascii=False 的行为）。
pub fn py_quote(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// Python `json.dumps` 对 float 的写法（等价于 `repr` 再按 json 的 inf/nan 规则）。
///
/// 规则：最短往返数字；**decpt <= -4 或 decpt > 16 走指数形式**（`1e+16` / `1e-05`），
/// 否则十进制（`1300.0` / `0.0001`），整数尾巴补 `.0`。
/// `-0.0` 保留负号（Python `repr(-0.0) == '-0.0'`）。
pub fn py_float_repr(f: f64) -> String {
    if f.is_nan() {
        return "NaN".to_owned();
    }
    if f.is_infinite() {
        return if f > 0.0 { "Infinity" } else { "-Infinity" }.to_owned();
    }
    let neg = f.is_sign_negative();
    // Rust 的 {:e} 与 JS toExponential() 一样给「最短往返数字」
    let s = format!("{:e}", f.abs());
    let (mant, exp_s) = s.split_once('e').unwrap_or((s.as_str(), "0"));
    let exp: i32 = exp_s.parse().unwrap_or(0);
    let digits: String = mant.chars().filter(|c| *c != '.').collect();
    let decpt = exp + 1;
    let body: String = if decpt <= -4 || decpt > 16 {
        let m = if digits.len() > 1 {
            format!("{}.{}", &digits[..1], &digits[1..])
        } else {
            digits.clone()
        };
        let sign = if exp < 0 { '-' } else { '+' };
        format!("{}e{}{:02}", m, sign, exp.abs())
    } else if decpt <= 0 {
        format!("0.{}{}", "0".repeat((-decpt) as usize), digits)
    } else if decpt as usize >= digits.len() {
        format!("{}{}.0", digits, "0".repeat(decpt as usize - digits.len()))
    } else {
        format!(
            "{}.{}",
            &digits[..decpt as usize],
            &digits[decpt as usize..]
        )
    };
    if neg { format!("-{body}") } else { body }
}

/// Python `repr(num)` / `json.dumps` 里的数字。
pub fn py_num_repr(n: &PyNum) -> Result<String, DumpError> {
    if !n.is_float {
        // Python int 任意精度：JS 侧用 BigInt，Rust 侧用 num-bigint（已依赖）
        return BigInt::from_str(&n.raw)
            .map(|v| v.to_string())
            .map_err(|_| DumpError::InvalidNumber(n.raw.clone()));
    }
    match n.raw.as_str() {
        "NaN" => return Ok("NaN".to_owned()),
        "Infinity" => return Ok("Infinity".to_owned()),
        "-Infinity" => return Ok("-Infinity".to_owned()),
        _ => {}
    }
    let f: f64 = n
        .raw
        .parse()
        .map_err(|_| DumpError::InvalidNumber(n.raw.clone()))?;
    Ok(py_float_repr(f))
}

/// Python `json.dumps(v, ensure_ascii=False)`
pub fn py_dumps(v: &PyVal) -> Result<String, DumpError> {
    let mut out = String::new();
    write_value(v, &mut out)?;
    Ok(out)
}

fn write_value(v: &PyVal, out: &mut String) -> Result<(), DumpError> {
    match v {
        PyVal::None => out.push_str("null"),
        PyVal::Bool(true) => out.push_str("true"),
        PyVal::Bool(false) => out.push_str("false"),
        PyVal::Num(n) => out.push_str(&py_num_repr(n)?),
        PyVal::Str(s) => out.push_str(&py_quote(s)),
        PyVal::List(items) => {
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push_str(", ");
                }
                write_value(item, out)?;
            }
            out.push(']');
        }
        PyVal::Dict(d) => {
            out.push('{');
            for (idx, (k, val)) in d.iter().enumerate() {
                if idx > 0 {
                    out.push_str(", ");
                }
                out.push_str(&py_quote(k));
                out.push_str(": ");
                write_value(val, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

// ── Python str 语义（upstream 层用得到）─────────────────────────────────

/// Python `s[start:end]`（**按码点**，支持负数下标；end 可省）。
///
/// - 负数从尾部倒数；
/// - start 超过长度 ⇒ 空串；end 超过长度 ⇒ 截到长度；
/// - start >= end ⇒ 空串。
pub fn py_slice(s: &str, start: i64, end: Option<i64>) -> String {
    let chars: Vec<char> = s.chars().collect();
    let len = chars.len() as i64;
    let norm = |i: i64| -> i64 { if i < 0 { (len + i).max(0) } else { i.min(len) } };
    let a = norm(start);
    let b = end.map(norm).unwrap_or(len);
    if a >= b {
        return String::new();
    }
    chars[a as usize..b as usize].iter().collect()
}

/// Python 的真值判定（`if v:`）：0 / "" / [] / {} / None / False 都是假。
pub fn py_truthy(v: &PyVal) -> bool {
    match v {
        PyVal::None => false,
        PyVal::Bool(b) => *b,
        PyVal::Num(n) => {
            if n.is_float {
                // ⚠️ 与 TS `pyTruthy` 逐字对齐：TS 走 `Number(raw)`，
                //    能认 `NaN` / `Infinity` / `-Infinity` 三个字面量；Rust 的
                //    `parse::<f64>()` 不认它们 ⇒ 必须先分开判，否则 Infinity 会被判成假。
                //    `NaN` 在 Python 里是**假**（`Number('NaN') !== 0` 为真，这条得自己排掉）。
                match n.raw.as_str() {
                    "NaN" => false,
                    "Infinity" | "-Infinity" => true,
                    raw => raw.parse::<f64>().map(|f| f != 0.0).unwrap_or(false),
                }
            } else {
                // TS 是字符串比较（`raw !== "0" && raw !== "-0"`），逐字照抄。
                n.raw != "0" && n.raw != "-0"
            }
        }
        PyVal::Str(s) => !s.is_empty(),
        PyVal::List(l) => !l.is_empty(),
        PyVal::Dict(d) => !d.is_empty(),
    }
}

/// Python `str(v)`（够用版：只覆盖协议层会遇到的类型）
pub fn py_str(v: &PyVal) -> String {
    match v {
        PyVal::Str(s) => s.clone(),
        PyVal::None => "None".to_owned(),
        PyVal::Bool(true) => "True".to_owned(),
        PyVal::Bool(false) => "False".to_owned(),
        PyVal::Num(n) => n.raw.clone(),
        other => py_dumps(other).unwrap_or_default(),
    }
}

/// Python `json.dumps(v, ensure_ascii=False, separators=(",", ":"))`
///
/// ⚠️ kgcrypto 的明文**必须**用这个：`json.dumps` 的默认分隔符是 `", "` / `": "`，
/// 而 2.js 那条链用的是紧凑分隔符 ⇒ 用错一个字节，服务端就解不出来。
pub fn py_dumps_compact(v: &PyVal) -> Result<String, DumpError> {
    let mut out = String::new();
    write_value_compact(v, &mut out)?;
    Ok(out)
}

fn write_value_compact(v: &PyVal, out: &mut String) -> Result<(), DumpError> {
    match v {
        PyVal::List(items) => {
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_value_compact(item, out)?;
            }
            out.push(']');
        }
        PyVal::Dict(d) => {
            out.push('{');
            for (idx, (k, val)) in d.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                out.push_str(&py_quote(k));
                out.push(':');
                write_value_compact(val, out)?;
            }
            out.push('}');
        }
        other => write_value(other, out)?,
    }
    Ok(())
}
