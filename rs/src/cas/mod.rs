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

    /// 40 张人工标注样本：求解结果必须等于标注算式的值。
    ///
    /// ⭐ 期望值来自 `labels.json`（人看图写下的算式），**不是**从模板库或
    /// solver 里取的 —— 否则模板表写错也会「通过」（纪律①：判据不能和被测对象共表）。
    #[test]
    fn solves_all_labeled_fixtures() {
        let raw = std::fs::read_to_string("tests/fixtures/cas_captcha/labels.json")
            .expect("缺 tests/fixtures/cas_captcha/labels.json");
        let labels: std::collections::BTreeMap<String, String> =
            serde_json::from_str(&raw).expect("labels.json 不是 {\"00\": \"8+2\"} 形式");
        // 样本数写死：fixtures 被截断/多拷时判据要红，而不是「少测几张也算过」。
        assert_eq!(labels.len(), 40, "标注样本数应为 40");

        for (name, expr) in &labels {
            let png = std::fs::read(format!("tests/fixtures/cas_captcha/{name}.png"))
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

    /// 与校方 CAS 前端 JS（node 执行同源 module）的输出**逐字节一致**。
    ///
    /// 这两个向量由真实页面代码生成（源头是 Ru41 `plugins/jwxt/src/source.rs`），
    /// 不是本实现自产自销 ⇒ 改坏打包/填充/limb 序任一环节都会红。
    #[test]
    fn ohdave_encrypt_matches_frontend_vectors() {
        assert_eq!(
            ohdave_encrypt("TESTPASS123", EXPONENT_HEX, MODULUS_HEX),
            "574f115af2fb253cc526e8cf990330391d9d1a91175839e77e6a7ca290318ea0e3dec3d3141c15dce4875b9b613df1b034e6bf66ab3a2e399d90b08abf5cfeb20e58a4460334b8413a8529741e1cf9ada3c1673fd4e6e6a33ff7871b91e0e3d275086469dab45b912a5b7236023acc0b9009a31d30872fb5169293b4217dd545"
        );
        assert_eq!(
            ohdave_encrypt("abc123", EXPONENT_HEX, MODULUS_HEX),
            "754a54d655d2c24a649ee9cba2e62348dffde8493adcfe7b78a9b3d499c7579b74013e5eda83b580f99a6060583ae9d57fba94b8a90496338a4fb3becb289194844d892f3e8af62f83f3e195ffe7b134b3dbc4a2c87cfe3f41b3e6436c1fdc76b696ddcd8bc1e5c5007784dbb87864bb0292859a5977997c470720b523387728"
        );
    }

    /// 分块与宽度：modulus 258 hex 字符 ⇒ 65 个 16-bit 组（首组 `00b5` 非零）
    /// ⇒ h = 64 ⇒ chunk = 2×64 = **128** 字符；密文每块宽度 = (最高非零 limb 下标+1)×4
    /// ⇒ **上限 260，但不补齐**（页面 JS 也不补：两张前端向量都是 256 字符，
    /// 说明最高 limb 为 0 时被裁掉，见 docs/jwxt-recon.md 密码加密第 4 条）。
    ///
    /// ⭐ 128 / 260 与下面那段 200 字符的密文都是**独立算出来的**（python 按 recon 的
    /// 4 条语义逐字节实现），不是从 `ohdave_encrypt` 里读的 —— 否则实现错成几块
    /// 就断言成几块（纪律①）。前端向量表仍是最高权威，这里补的是它没覆盖的**多块路径**。
    #[test]
    fn ohdave_encrypt_block_boundaries() {
        const CHUNK_CHARS: usize = 128;
        const MAX_BLOCK_HEX: usize = 260;

        let one = ohdave_encrypt(&"a".repeat(CHUNK_CHARS), EXPONENT_HEX, MODULUS_HEX);
        assert!(!one.contains(' '), "128 字符正好一块，不该出现分隔符");

        let two = ohdave_encrypt(&"a".repeat(200), EXPONENT_HEX, MODULUS_HEX);
        assert_eq!(
            two,
            "329db9f3f5eb0a717a8fd2c5774eb7622f2e504694990fb8e2fcfe104b532d69918308000137e6c3e27a4040f465505c664d4f8222ad430ffecfecd5db50fd0e58568c8fa2c64177961e8d1d94c8abd3ce1c99ee42e4460c241dedd7262dda0eb0dd58236a6b34b176b8c98ef654d68b82779a286a0b6ed576ca8d77bfbe4460 40d2f94561194c7a3594ccba319116c843cf2876c745f874ea79f5aaf4ecc5bc73afee15dfae1ef9e9d41b4da86230cf1118cb0aa3ac2a33106f0667855280a64887718d8b97e47a08340c6f0b3416fcf7c000b2398f791b4d2b22e2131e7f0fa0ecaddb62d16ad62e5b769f83954e5211338ff5eb40c38f5f08df948f5119db"
        );
        for b in two.split(' ') {
            assert!(
                b.len() % 4 == 0 && b.len() <= MAX_BLOCK_HEX,
                "每块是 16-bit limb 拼出来的：长度须为 4 的倍数且不超过 260，实得 {}",
                b.len()
            );
            assert!(b.chars().all(|c| c.is_ascii_hexdigit()));
        }
    }

    /// 算术求值器自身的边界（符号/未知运算符/减出负数都返回 None，不 panic）。
    #[test]
    fn evaluate_rejects_unknown_forms() {
        assert_eq!(evaluate("8+2=").as_deref(), Some("10"));
        assert_eq!(evaluate("9*2=").as_deref(), Some("18"));
        assert_eq!(evaluate("9×2=").as_deref(), Some("18"));
        assert_eq!(evaluate("1-9="), None, "负数结果不许返回");
        assert_eq!(evaluate("8/2="), None, "未知运算符不许返回");
        assert_eq!(evaluate("82="), None, "缺运算符不许返回");
    }
}
