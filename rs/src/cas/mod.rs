//! CAS 算术验证码离线求解器（联奕 kaptchaType=1：`个位数 ±× 个位数 =`）。
//!
//! 管线：PNG 解码 → 亮度二值化（<245，浅色字形可达 236）→ 列投影切割
//! （4 个字形槽位）→ 归一化 12×16 位图 → 模板库最近邻（汉明距离，
//! 超过 REJECT_DISTANCE 判为不确定返回 None，由调用方换新图重试）。
//!
//! 模板库见 cas_templates.rs，由 rs/tests/fixtures/cas_captcha/ 的 40 张
//! 人工标注样本生成（取自 Ru41 的 jwxt 模块，同一套联奕 CAS），LOO 交叉验证
//! 40/40。校方换验证码风格时：抓新样本、更新 fixtures 与模板库即可。
//!
//! 搬迁记录：本文件与 cas_templates.rs 自 Ru41 `src/adapters/` **零改动**搬入，
//! 唯一差异是下面这行 import 路径（`super::` → 同目录）与文末判据。

mod cas_templates;
pub mod rest;

use cas_templates::GLYPH_TEMPLATES;
use num_bigint::BigUint;
use num_traits::{Num, Zero};

/// 归一化网格尺寸。
pub const GRID_W: usize = 12;
pub const GRID_H: usize = 16;

/// 二值化亮度阈值：背景纯白，最浅的字形亮度约 236。
const INK_THRESHOLD: u8 = 245;
/// 列投影切割时，间隔不超过该值的碎片视为同一字形。
const GLYPH_GAP: u32 = 2;
/// 超过该汉明距离判为“不认识”（LOO 实测正确匹配 ≤31/192）。
const REJECT_DISTANCE: u32 = 48;

/// 求解算术验证码 PNG，返回答案字符串（如 "56"）；认不出返回 None。
pub fn solve(png_bytes: &[u8]) -> Option<String> {
    let (mask, w, h) = decode_and_binarize(png_bytes)?;
    let boxes = segment(&mask, w, h);
    if boxes.len() != 4 {
        return None;
    }
    let glyphs: Vec<Glyph> = boxes.iter().map(|b| normalize(&mask, w, h, *b)).collect();
    let mut chars = String::new();
    for glyph in &glyphs {
        chars.push(classify(glyph)?);
    }
    evaluate(&chars)
}

/// 位图字形（12×16=192 bit，u64×3 小端位序，与模板库一致）。
pub type Glyph = [u64; 3];

fn decode_and_binarize(png_bytes: &[u8]) -> Option<(Vec<bool>, usize, usize)> {
    let decoder = png::Decoder::new(png_bytes);
    let mut reader = decoder.read_info().ok()?;
    let mut buf = vec![0u8; reader.output_buffer_size()];
    let info = reader.next_frame(&mut buf).ok()?;
    let (w, h) = (info.width as usize, info.height as usize);
    let bytes = &buf[..info.buffer_size()];
    let channels = match info.color_type {
        png::ColorType::Rgb => 3,
        png::ColorType::Rgba => 4,
        png::ColorType::Grayscale => 1,
        png::ColorType::GrayscaleAlpha => 2,
        _ => return None,
    };
    let mut mask = vec![false; w * h];
    for (i, px) in bytes.chunks(channels).take(w * h).enumerate() {
        let lum = match channels {
            1 => px[0] as u32,
            _ => (px[0] as u32 + px[1] as u32 + px[2] as u32) / 3,
        };
        mask[i] = lum < INK_THRESHOLD as u32;
    }
    Some((mask, w, h))
}

fn segment(mask: &[bool], w: usize, h: usize) -> Vec<(usize, usize)> {
    let col_ink = |x: usize| (0..h).any(|y| mask[y * w + x]);
    let mut runs = Vec::new();
    let mut start = None;
    for x in 0..w {
        if col_ink(x) && start.is_none() {
            start = Some(x);
        } else if !col_ink(x)
            && let Some(s) = start
        {
            runs.push((s, x - 1));
            start = None;
        }
    }
    if let Some(s) = start {
        runs.push((s, w - 1));
    }
    let mut merged: Vec<(usize, usize)> = Vec::new();
    for r in runs {
        if let Some(last) = merged.last_mut()
            && r.0 as u32 - last.1 as u32 <= GLYPH_GAP + 1
        {
            last.1 = r.1;
            continue;
        }
        merged.push(r);
    }
    merged
}

fn normalize(mask: &[bool], w: usize, h: usize, box_: (usize, usize)) -> Glyph {
    let (x0, x1) = box_;
    let mut y0 = h;
    let mut y1 = 0;
    for y in 0..h {
        for x in x0..=x1 {
            if mask[y * w + x] {
                y0 = y0.min(y);
                y1 = y1.max(y);
            }
        }
    }
    let (gh, gw) = (y1 - y0 + 1, x1 - x0 + 1);
    let mut glyph: Glyph = [0; 3];
    for gy in 0..GRID_H {
        for gx in 0..GRID_W {
            let sy = y0 + gy * gh / GRID_H;
            let sx = x0 + gx * gw / GRID_W;
            if mask[sy * w + sx] {
                let bit = gy * GRID_W + gx;
                glyph[bit / 64] |= 1u64 << (bit % 64);
            }
        }
    }
    glyph
}

fn classify(glyph: &Glyph) -> Option<char> {
    let (ch, distance) = GLYPH_TEMPLATES
        .iter()
        .map(|(ch, tpl)| (*ch, hamming(glyph, tpl)))
        .min_by_key(|(_, d)| *d)?;
    (distance <= REJECT_DISTANCE).then_some(ch)
}

fn hamming(a: &Glyph, b: &Glyph) -> u32 {
    a.iter().zip(b).map(|(x, y)| (x ^ y).count_ones()).sum()
}

/// "8+2=" / "9*2=" → 计算结果。
///
/// ⚠️ 与 Ru41 原版唯一的**行为差异**（2026-12-12 搬迁时改）：
/// 原版用 `split_at(1)`，而 `'×'` 是 2 字节 ⇒ 传入 "9×2=" 会 panic 在
/// 非字符边界上（Rust 的 str 切片按字节）。管线里 `classify` 只会产出
/// `0-9 + * =`，这条 panic 实际打不到，但「按字节切字符串」迟早会被下一次
/// 改动踩中 ⇒ 这里改成按字符迭代，语义不变、越界不可能。
/// 判据：`evaluate_rejects_unknown_forms` 里 `9×2=` 必须正常返回 Some("18")。
fn evaluate(chars: &str) -> Option<String> {
    let chars = chars.strip_suffix('=')?;
    let mut it = chars.chars();
    let a = it.next()?.to_digit(10)?;
    let op = it.next()?;
    let b = it.next()?.to_digit(10)?;
    // 多一个字符就是畸形算式（原版靠 `b.parse()` 失败兜住，这里显式拒绝）。
    if it.next().is_some() {
        return None;
    }
    let result = match op {
        '+' => a + b,
        '*' | '×' => a * b,
        '-' => a.checked_sub(b)?,
        _ => return None,
    };
    Some(result.to_string())
}

/// Ohdave BigInt RSA（联奕 CAS 前端加密，语义经页面 JS 逐字节对照）。
/// 密码按 chunkSize = 2×h(modulus) 字符分块，每块小端打包后 modPow；
/// 输出按 16-bit limb 自高到低每组 4 位 hex，多块以单空格连接。
/// 仅推荐 ASCII 密码（非 ASCII 字符的行为在原 JS 中即未定义）。
pub fn ohdave_encrypt(text: &str, exponent_hex: &str, modulus_hex: &str) -> String {
    let exponent = BigUint::from_str_radix(exponent_hex, 16).expect("invalid RSA exponent");
    let modulus = BigUint::from_str_radix(modulus_hex, 16).expect("invalid RSA modulus");
    // h(modulus)：最高非零 16-bit digit 下标（4 个 hex 字符一组，自高位起）
    let groups: Vec<u16> = modulus_hex
        .as_bytes()
        .chunks(4)
        .map(|chunk| {
            u16::from_str_radix(std::str::from_utf8(chunk).unwrap_or("0"), 16).unwrap_or(0)
        })
        .collect();
    let highest = groups.iter().rposition(|g| *g != 0).unwrap_or(0);
    let chunk = 2 * highest;

    let codes: Vec<u32> = text.chars().map(|c| c as u32).collect();
    let mut blocks = Vec::new();
    for offset in (0..codes.len()).step_by(chunk.max(1)) {
        let slice = &codes[offset..(offset + chunk).min(codes.len())];
        let mut bytes = vec![0u8; chunk];
        for (index, code) in slice.iter().enumerate() {
            bytes[index] = (*code & 0xFF) as u8;
        }
        let m = BigUint::from_bytes_le(&bytes);
        let c = m.modpow(&exponent, &modulus);
        blocks.push(limb_hex(&c));
    }
    blocks.join(" ")
}

/// BigUint → 按 16-bit limb 自高到低的 4 位 hex（每 limb 恒 4 字符，宽度 =
/// (最高非零 limb 下标+1)×4），对齐 Ohdave u(m) 的输出。
fn limb_hex(value: &BigUint) -> String {
    if value.is_zero() {
        return "0000".to_owned();
    }
    let bytes = value.to_bytes_le();
    let mut limbs = Vec::new();
    for chunk in bytes.chunks(2) {
        let low = chunk[0] as u16;
        let high = chunk.get(1).map(|b| (*b as u16) << 8).unwrap_or(0);
        limbs.push(low | high);
    }
    while limbs.last() == Some(&0) {
        limbs.pop();
    }
    limbs
        .iter()
        .rev()
        .map(|limb| format!("{limb:04x}"))
        .collect()
}

/// 校方 CAS 前端配置的 RSA 公钥（与浏览器内 2.js 同源，密文可被服务端解密）。
/// 波次 1 收编排进 `config` 模块后，这里改为从配置读；此刻先与 Ru41 保持逐字节相同。
pub const MODULUS_HEX: &str = "00b5eeb166e069920e80bebd1fea4829d3d1f3216f2aabe79b6c47a3c18dcee5fd22c2e7ac519cab59198ece036dcf289ea8201e2a0b9ded307f8fb704136eaeb670286f5ad44e691005ba9ea5af04ada5367cd724b5a26fdb5120cc95b6431604bd219c6b7d83a6f8f24b43918ea988a76f93c333aa5a20991493d4eb1117e7b1";
/// 固定 65537。
pub const EXPONENT_HEX: &str = "010001";

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// 期望表：**由 tools/gen_cas_vectors.py 独立生成**（不读 rs/ 任何代码）。
    /// 路径相对 crate 根（`cargo test` 的工作目录就是 `rs/`）。
    const TABLE: &str = "../tools/fixtures/cas_vectors.json";

    fn table() -> Value {
        let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
            panic!("读不到 {TABLE}：{e}（跑 python3 tools/gen_cas_vectors.py 生成）")
        });
        serde_json::from_str(&raw).expect("期望表不是合法 JSON")
    }

    /// 把 `{ch, n}` 展开成 n 个相同字符（多块向量靠它表达，避免在 JSON 里塞 200 个 a）。
    fn expand(v: &Value) -> String {
        if let Some(t) = v.get("text").and_then(|x| x.as_str()) {
            return t.to_owned();
        }
        let rep = v.get("repeat").expect("向量既没有 text 也没有 repeat");
        let ch = rep
            .get("ch")
            .and_then(|x| x.as_str())
            .and_then(|s| s.chars().next())
            .expect("repeat.ch 必须是单字符");
        let n = rep.get("n").and_then(|x| x.as_u64()).expect("repeat.n") as usize;
        std::iter::repeat_n(ch, n).collect()
    }

    /// 40 张人工标注样本：求解结果必须等于标注算式的值。
    ///
    /// ⭐ 期望值来自 `labels.json`（人看图写下的算式），**不是**从模板库或 solver 取的
    /// ——否则模板表写错也会「通过」（纪律①：判据不能和被测对象共表）。
    #[test]
    fn captcha_matches_table() {
        let t = table();
        let cap = &t["captcha"];
        let dir = cap["samples_dir"].as_str().expect("captcha.samples_dir");
        let labels_path = cap["labels_file"].as_str().expect("captcha.labels_file");
        let want = cap["count"].as_u64().expect("captcha.count") as usize;

        // 表里的路径相对**仓库根**（Python 侧也读同一张表）；cargo test 的 cwd 是 rs/。
        let raw = std::fs::read_to_string(format!("../{labels_path}"))
            .unwrap_or_else(|e| panic!("读不到 ../{labels_path}：{e}"));
        let labels: std::collections::BTreeMap<String, String> =
            serde_json::from_str(&raw).expect("labels.json 不是 {\"00\": \"8+2\"} 形式");
        // 样本数写死：fixtures 被截断/多拷时判据要红，而不是「少测几张也算过」。
        assert_eq!(labels.len(), want, "标注样本数与期望表不一致");

        for (name, expr) in &labels {
            let png = std::fs::read(format!("../{dir}/{name}.png"))
                .unwrap_or_else(|e| panic!("fixture {name}.png 读不出：{e}"));
            let expected = evaluate(&format!("{expr}="))
                .unwrap_or_else(|| panic!("标注算式 {name}={expr} 的期望值都算不出来"));
            let got = solve(&png).unwrap_or_else(|| panic!("fixture {name}（{expr}）未识别"));
            assert_eq!(got, expected, "fixture {name}（{expr}）解错");
        }
    }

    /// 非 PNG / 空输入只许返回 None，不许 panic（调用方靠 None 换图重试）。
    #[test]
    fn garbage_returns_none_not_panic() {
        assert_eq!(solve(b"not a png"), None);
        assert_eq!(solve(&[]), None);
    }

    /// 加密向量逐字节对拍：前两张来自**页面 JS 实测**，其余由生成器独立算出（覆盖多块）。
    #[test]
    fn rsa_vectors_match_table() {
        let t = table();
        let rsa = &t["rsa"];
        let modulus = rsa["modulus_hex"].as_str().unwrap();
        let exponent = rsa["exponent_hex"].as_str().unwrap();

        // 一致性交叉检查（不是期望来源）：表里的公钥必须与代码里的常量一致。
        assert_eq!(
            modulus, MODULUS_HEX,
            "期望表的 modulus 与 cas::MODULUS_HEX 不一致"
        );
        assert_eq!(
            exponent, EXPONENT_HEX,
            "期望表的 exponent 与 cas::EXPONENT_HEX 不一致"
        );

        let vectors = rsa["vectors"].as_array().unwrap();
        assert!(vectors.len() >= 5, "向量数不能少（含 2 张前端 + 3 张多块）");
        for v in vectors {
            let id = v["id"].as_str().unwrap_or("?");
            let text = expand(v);
            let want = v["ciphertext"]
                .as_str()
                .unwrap_or_else(|| panic!("{id} 缺 ciphertext"));
            let got = ohdave_encrypt(&text, exponent, modulus);
            assert_eq!(got, want, "向量 {id} 不一致");
        }
    }

    /// 分块参数与块宽：表里的 `chunk_chars` / `max_block_hex` 必须等于
    /// **按 modulus 独立算出来**的值（h = 最高非零 16-bit 组下标 ⇒ chunk=2h、宽=(h+1)×4）。
    ///
    /// ⚠️ 宽度**不补齐**：页面 JS 也不补（两张前端向量都是 256 字符，说明最高 limb 为 0 时被裁掉）。
    #[test]
    fn rsa_block_params_match_table() {
        let t = table();
        let rsa = &t["rsa"];
        let modulus = rsa["modulus_hex"].as_str().unwrap();
        let chunk_want = rsa["chunk_chars"].as_u64().unwrap() as usize;
        let max_width = rsa["max_block_hex"].as_u64().unwrap() as usize;

        let groups: Vec<u16> = modulus
            .as_bytes()
            .chunks(4)
            .map(|c| u16::from_str_radix(std::str::from_utf8(c).unwrap_or("0"), 16).unwrap_or(0))
            .collect();
        let h = groups.iter().rposition(|g| *g != 0).unwrap();
        assert_eq!(chunk_want, 2 * h, "chunk_chars 与 modulus 推出来的不一致");
        assert_eq!(
            max_width,
            (h + 1) * 4,
            "max_block_hex 与 modulus 推出来的不一致"
        );

        // 块数 = ceil(len/chunk)：用一个正好跨块的向量验它（多块路径前端向量没覆盖）。
        let text = "a".repeat(chunk_want + 1);
        let enc = ohdave_encrypt(&text, EXPONENT_HEX, MODULUS_HEX);
        let blocks: Vec<&str> = enc.split(' ').collect();
        assert_eq!(blocks.len(), 2, "{chunk_want}+1 个字符必须切成 2 块");
        for b in &blocks {
            assert!(
                b.len() % 4 == 0 && b.len() <= max_width,
                "每块是 16-bit limb 拼出来的：长度须为 4 的倍数且 ≤{max_width}，实得 {}",
                b.len()
            );
            assert!(b.chars().all(|c| c.is_ascii_hexdigit()));
        }
    }

    /// 算式求值：表里的每条都必须对上（含「减出负数 / 未知运算符 / 多余字符」这类拒绝用例）。
    #[test]
    fn evaluate_matches_table() {
        let t = table();
        let cases = t["evaluate"].as_array().unwrap();
        assert!(cases.len() >= 6, "拒绝用例不能被删光");
        for c in cases {
            let expr = c["expr"].as_str().unwrap();
            let want = c["expected"].as_str().map(|s| s.to_owned());
            let got = evaluate(&format!("{expr}="));
            assert_eq!(got, want, "算式 {expr} 结果不一致");
        }
    }

    /// 期望表的元信息要自洽：`meta.count` 是条数总和 ⇒ 表被截断/手改漏项时红。
    #[test]
    fn table_is_self_consistent() {
        let t = table();
        let vectors = t["rsa"]["vectors"].as_array().unwrap().len();
        let evals = t["evaluate"].as_array().unwrap().len();
        assert_eq!(
            t["meta"]["count"].as_u64().unwrap() as usize,
            vectors + evals,
            "meta.count 与向量/用例数不一致（表被手改过？）"
        );
    }
}
