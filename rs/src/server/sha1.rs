//! SHA-1（FIPS 180-4）。
//!
//! ⭐ 为什么自己写而不是加 `sha1` 依赖：`Cargo.toml` 顶部写着「依赖只加文档 §6.5 表里列过的」，
//!   而本层只用到「sha1 前 16 位十六进制」这一个用途（会话指纹）—— 为它引一棵依赖树不划算。
//!   判据用 **Node 的 crypto 产出**的向量（`tools/fixtures/server_vectors.json` 的 `sha1`），
//!   期望值与实现无关 ⇒ 手写错一个常数就会红。
//!
//! ⚠️ 只用它做**会话指纹**，不做任何安全用途（SHA-1 早已不适合抗碰撞场景）。

/// SHA-1 的原始摘要（20 字节）
pub fn sha1(data: &[u8]) -> [u8; 20] {
    let mut h: [u32; 5] = [
        0x6745_2301,
        0xEFCD_AB89,
        0x98BA_DCFE,
        0x1032_5476,
        0xC3D2_E1F0,
    ];

    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    // ⚠️ 长度已补齐到 64 的整数倍 ⇒ as_chunks 的余数必为空（debug_assert 兜住未来改动）。
    let (chunks, rest) = msg.as_chunks::<64>();
    debug_assert!(rest.is_empty(), "SHA-1 消息必须补齐到 64 字节整数倍");
    for chunk in chunks {
        let mut w = [0u32; 80];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }

        let (mut a, mut b, mut c, mut d, mut e) = (h[0], h[1], h[2], h[3], h[4]);
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A82_7999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9_EBA1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1B_BCDC),
                _ => (b ^ c ^ d, 0xCA62_C1D6),
            };
            let tmp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            // ⚠️ 顺序不能凭直觉写：规范是 c = ROTL30(b)、b = a。
            //    （写成 b = ROTL30(a)、c = b 会得到一个「自洽但错误」的哈希 ——
            //      正是靠 node:crypto 的向量当场抓到的。）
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

    let mut out = [0u8; 20];
    for (i, word) in h.iter().enumerate() {
        out[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
    }
    out
}

/// 40 位小写十六进制
pub fn sha1_hex(data: &[u8]) -> String {
    let mut s = String::with_capacity(40);
    for b in sha1(data) {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

/// 会话指纹用的形态：hex 的**前 16 位**（TS `digest("hex").slice(0, 16)`）
pub fn sha1_hex16(data: &[u8]) -> String {
    let mut s = sha1_hex(data);
    s.truncate(16);
    s
}
