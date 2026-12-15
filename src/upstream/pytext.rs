//! pytext —— 上游客户端额外需要的 Python **字节/文本**语义。
//!
//! ⚠️ 不重复造：strip / len / lower / json 一律用 `protocol::pyjson`。这里只补上游层新用到的：
//! - `bytes.decode(utf-8, replace)`（**逐行**解码，SSE 靠它）
//! - `str.splitlines()`（Python 的行边界集合比换行符多得多）
//! - `urllib.parse.unquote`（AI-POLY-UINFO 是 URL-encoded JSON）
//! - `base64.urlsafe_b64decode`（JWT payload；**非严格模式**）

// ── UTF-8 解码 ──────────────────────────────────────────────────────────

/// Python `bytes.decode("utf-8", "replace")`：每个「最大非法子序列」落一个 U+FFFD。
///
/// ⚠️ 这里**不用** `String::from_utf8_lossy`：两者对「最大子序列」的切法在少数病态字节上
/// 可能不同，而判据要的是**与 TS/Python 逐字相同** ⇒ 显式照抄算法。
pub fn py_decode_utf8_replace(bytes: &[u8]) -> String {
    let n = bytes.len();
    let mut out = String::with_capacity(n);
    let mut i = 0usize;
    while i < n {
        let b = bytes[i];
        if b < 0x80 {
            out.push(b as char);
            i += 1;
            continue;
        }
        // 起始字节 ⇒ 期望的续字节数 + **第二个字节**的合法区间
        let (need, lo, hi) = match b {
            0xc2..=0xdf => (1u8, 0x80u8, 0xbfu8),
            0xe0 => (2, 0xa0, 0xbf),
            0xe1..=0xec => (2, 0x80, 0xbf),
            0xed => (2, 0x80, 0x9f), // 代理区 ED A0..BF 非法
            0xee..=0xef => (2, 0x80, 0xbf),
            0xf0 => (3, 0x90, 0xbf),
            0xf1..=0xf3 => (3, 0x80, 0xbf),
            0xf4 => (3, 0x80, 0x8f), // > U+10FFFF 非法
            _ => {
                // 0x80-0xbf（孤立续字节）/ 0xc0 / 0xc1（过长编码）/ 0xf5-0xff
                out.push('\u{fffd}');
                i += 1;
                continue;
            }
        };
        let j0 = i + 1;
        if j0 >= n {
            out.push('\u{fffd}'); // 结尾截断：整段未完成序列 ⇒ 1 个 U+FFFD
            break;
        }
        let b2 = bytes[j0];
        if b2 < lo || b2 > hi {
            out.push('\u{fffd}'); // 最大子序列 = 起始字节本身
            i = j0;
            continue;
        }
        let mut j = j0 + 1;
        let mut truncated = false;
        while (j - j0) < need as usize {
            if j >= n {
                truncated = true;
                break;
            }
            let bk = bytes[j];
            if !(0x80..=0xbf).contains(&bk) {
                break;
            }
            j += 1;
        }
        if truncated {
            out.push('\u{fffd}');
            break;
        }
        if (j - j0) < need as usize {
            out.push('\u{fffd}'); // 中途遇到非法续字节 ⇒ 最大子序列 = bytes[i..j-1]
            i = j;
            continue;
        }
        let cp: u32 = match need {
            1 => (((b as u32) & 0x1f) << 6) | ((b2 as u32) & 0x3f),
            2 => {
                (((b as u32) & 0x0f) << 12)
                    | (((b2 as u32) & 0x3f) << 6)
                    | ((bytes[j - 1] as u32) & 0x3f)
            }
            _ => {
                (((b as u32) & 0x07) << 18)
                    | (((b2 as u32) & 0x3f) << 12)
                    | (((bytes[j - 2] as u32) & 0x3f) << 6)
                    | ((bytes[j - 1] as u32) & 0x3f)
            }
        };
        out.push(char::from_u32(cp).unwrap_or('\u{fffd}'));
        i = j;
    }
    out
}

/// 严格 UTF-8 解码（Python `open(encoding=utf-8)` / `json.loads(bytes)`）：失败返回 `None`
pub fn py_decode_utf8_strict(bytes: &[u8]) -> Option<String> {
    String::from_utf8(bytes.to_vec()).ok()
}

// ── str.splitlines ──────────────────────────────────────────────────────

fn is_line_break(c: char) -> bool {
    matches!(
        c,
        '\n' | '\r'
            | '\u{0b}'
            | '\u{0c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// Python `str.splitlines()`：CRLF 算**一个**边界；末尾边界不产生空尾项。
pub fn py_splitlines(s: &str) -> Vec<String> {
    let cps: Vec<char> = s.chars().collect();
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    let mut i = 0usize;
    while i < cps.len() {
        let ch = cps[i];
        if is_line_break(ch) {
            if ch == '\r' && cps.get(i + 1) == Some(&'\n') {
                i += 1;
            }
            out.push(std::mem::take(&mut cur));
        } else {
            cur.push(ch);
        }
        i += 1;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

// ── urllib.parse.unquote ────────────────────────────────────────────────

fn hex_val(c: u8) -> Option<u8> {
    match c {
        b'0'..=b'9' => Some(c - b'0'),
        b'a'..=b'f' => Some(c - b'a' + 10),
        b'A'..=b'F' => Some(c - b'A' + 10),
        _ => None,
    }
}

/// Python `urllib.parse.unquote_to_bytes`（str 输入）
pub fn py_unquote_to_bytes(s: &str) -> Vec<u8> {
    let enc = s.as_bytes();
    if !enc.contains(&b'%') {
        return enc.to_vec();
    }
    // Python: bits = string.split(b"%")
    let mut bits: Vec<Vec<u8>> = Vec::new();
    let mut cur: Vec<u8> = Vec::new();
    for &b in enc {
        if b == b'%' {
            bits.push(std::mem::take(&mut cur));
        } else {
            cur.push(b);
        }
    }
    bits.push(cur);
    if bits.len() == 1 {
        return enc.to_vec();
    }
    let mut out: Vec<u8> = Vec::new();
    out.extend_from_slice(&bits[0]);
    for item in bits.iter().skip(1) {
        let h0 = item.first().copied().and_then(hex_val);
        let h1 = item.get(1).copied().and_then(hex_val);
        match (item.len() >= 2, h0, h1) {
            (true, Some(v0), Some(v1)) => {
                out.push((v0 << 4) | v1);
                out.extend_from_slice(&item[2..]);
            }
            // Python: except KeyError ⇒ 原样保留 % + item
            _ => {
                out.push(b'%');
                out.extend_from_slice(item);
            }
        }
    }
    out
}

/// Python `urllib.parse.unquote(s)`（encoding=utf-8, errors=replace）
pub fn py_unquote(s: &str) -> String {
    if !s.contains('%') {
        return s.to_owned();
    }
    // Python: bits = _asciire.split(s)（_asciire = ([\x00-\x7f]+)，**带捕获组**）
    //   ⇒ 结果是 [前缀, ASCII段1, 中间, ASCII段2, …, 后缀]；bits[0] 是第一个 ASCII 段之前的部分
    let cps: Vec<char> = s.chars().collect();
    let mut runs: Vec<String> = Vec::new();
    let mut prefix = String::new();
    let mut i = 0usize;
    while i < cps.len() && (cps[i] as u32) > 0x7f {
        prefix.push(cps[i]);
        i += 1;
    }
    runs.push(prefix);
    while i < cps.len() {
        let mut ascii = String::new();
        while i < cps.len() && (cps[i] as u32) <= 0x7f {
            ascii.push(cps[i]);
            i += 1;
        }
        let mut rest = String::new();
        while i < cps.len() && (cps[i] as u32) > 0x7f {
            rest.push(cps[i]);
            i += 1;
        }
        runs.push(ascii);
        runs.push(rest);
    }
    let mut out = runs.first().cloned().unwrap_or_default();
    let mut k = 1usize;
    while k < runs.len() {
        out.push_str(&py_decode_utf8_replace(&py_unquote_to_bytes(&runs[k])));
        if k + 1 < runs.len() {
            out.push_str(&runs[k + 1]);
        }
        k += 2;
    }
    out
}

// ── base64.urlsafe_b64decode（非严格）───────────────────────────────────

fn b64_val(c: u8) -> Option<u8> {
    match c {
        b'A'..=b'Z' => Some(c - b'A'),
        b'a'..=b'z' => Some(c - b'a' + 26),
        b'0'..=b'9' => Some(c - b'0' + 52),
        b'+' => Some(62),
        b'/' => Some(63),
        _ => None,
    }
}

/// Python `base64.urlsafe_b64decode(s)` ⇒ `binascii.a2b_base64(validate=False)`
///
/// 非严格模式：**跳过**字母表外的字符；padding 补足一个 quad 就收工；
/// 末尾 quad 残留 1 个字符 ⇒ `binascii.Error`（这里返回 `None`）。
pub fn py_b64_url_decode(s: &str) -> Option<Vec<u8>> {
    let mut out: Vec<u8> = Vec::new();
    let mut quad = 0u32;
    let mut acc: u32 = 0;
    let mut pads = 0u32;
    let flush_partial = |quad: u32, acc: u32, out: &mut Vec<u8>| {
        if quad == 2 {
            out.push(((acc >> 4) & 0xff) as u8);
        } else if quad == 3 {
            out.push(((acc >> 10) & 0xff) as u8);
            out.push(((acc >> 2) & 0xff) as u8);
        }
    };
    for &b in s.as_bytes() {
        if b == b'=' {
            pads += 1;
            if quad >= 2 && quad + pads >= 4 {
                flush_partial(quad, acc, &mut out);
                return Some(out);
            }
            continue;
        }
        let Some(v) = b64_val(b) else {
            continue; // 非严格：跳过非法字符
        };
        pads = 0;
        acc = (acc << 6) | v as u32;
        quad += 1;
        if quad == 4 {
            out.push(((acc >> 16) & 0xff) as u8);
            out.push(((acc >> 8) & 0xff) as u8);
            out.push((acc & 0xff) as u8);
            acc = 0;
            quad = 0;
        }
    }
    if quad == 1 {
        return None; // Incorrect padding
    }
    flush_partial(quad, acc, &mut out);
    Some(out)
}
