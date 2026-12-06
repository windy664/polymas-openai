// gb2312.ts —— 还原 Python `ch.encode("gb2312", errors="ignore")` 的区位码
//
// ⭐ 为什么不用字面量表：GB2312 有 7445 个已分配区位，嵌字面量会让文件膨胀且难维护。
//    改成「位图（gb2312_data.ts）+ TextDecoder(gbk) 一次性解码整块 + 2 条覆盖」。
//
// ⚠️⚠️ 三个必须记住的点（2026-12-06 实测）：
//   ① GBK 能解出 Python gb2312 **不认**的 733 个未分配区位 ⇒ 只解位图里置位的 7445 个；
//   ② GBK 与 Python gb2312 有 2 个区位解出的字符不同（a1a4 / a1aa）⇒ GB2312_OVERRIDES 覆盖；
//   ③ 表必须**恰好** 7445 条、无重复字符 ⇒ 建表时当场校验，不符就抛。
//
// ⚠️ 依赖 Node 自带 full-icu（TextDecoder("gbk")）。ICU 缺失时建表抛错，
//    pinyin_initial 随之抛 —— **不静默降级**（静默降级会让拼音别名整体漂移）。
import { GB2312_B64, GB2312_COUNT, GB2312_NL, GB2312_NT, GB2312_OVERRIDES } from "./gb2312_data.ts";

let TABLE: Map<string, number> | null = null;

function buildTable(): Map<string, number> {
  const buf = Buffer.from(GB2312_B64, "base64");
  const bytes: number[] = [];
  const keys: number[] = [];
  for (let l = 0; l < GB2312_NL; l++) {
    for (let t = 0; t < GB2312_NT; t++) {
      const i = l * GB2312_NT + t;
      if (((buf[i >> 3] >> (i & 7)) & 1) === 0) continue;
      bytes.push(0xa1 + l, 0xa1 + t);
      // 区位码 = (lead - 0xA0) * 100 + (trail - 0xA0)；l = lead - 0xA1 ⇒ lead - 0xA0 = l + 1
      keys.push((l + 1) * 100 + (t + 1));
    }
  }
  if (keys.length !== GB2312_COUNT) {
    throw new Error("gb2312 位图与 GB2312_COUNT 不符: " + keys.length + " vs " + GB2312_COUNT);
  }
  let dec: TextDecoder;
  try {
    dec = new TextDecoder("gbk");
  } catch (e) {
    throw new Error("当前 Node 缺少 full-icu（TextDecoder(gbk) 不可用），无法还原 GB2312 表");
  }
  const chars = Array.from(dec.decode(new Uint8Array(bytes)));
  if (chars.length !== keys.length) {
    throw new Error("gb2312 解码长度不符: " + chars.length + " vs " + keys.length);
  }
  const ov = new Map<number, string>();
  for (const [k, ch] of GB2312_OVERRIDES) ov.set(k, ch);
  const m = new Map<string, number>();
  for (let k = 0; k < chars.length; k++) {
    const ch = ov.get(keys[k]) ?? chars[k];
    if (m.has(ch)) {
      throw new Error("gb2312 表出现重复字符 U+" +
        (ch.codePointAt(0) as number).toString(16) + "（区位 " + keys[k] + " 与 " + m.get(ch) + "）");
    }
    m.set(ch, keys[k]);
  }
  if (m.size !== GB2312_COUNT) {
    throw new Error("gb2312 表大小不符: " + m.size + " vs " + GB2312_COUNT);
  }
  return m;
}

function table(): Map<string, number> {
  if (TABLE === null) TABLE = buildTable();
  return TABLE;
}

/**
 * Python `s.encode("gb2312", errors="ignore")` 的等价字节序列。
 * ⚠️ errors="ignore" ⇒ **编不上的码点直接丢掉**（不是报错、不是替换），
 *    所以多字符输入可能恰好剩 2 字节 ⇒ gbCode 照样返回区位码（与 Python 一致）。
 */
function gbBytes(s: string): number[] {
  const out: number[] = [];
  const t = table();
  for (const ch of s) {
    const cp = ch.codePointAt(0) as number;
    // ⚠️ gb2312 是 ASCII 兼容的 ⇒ ASCII 码点原样 1 字节
    if (cp < 0x80) {
      out.push(cp);
      continue;
    }
    const code = t.get(ch);
    if (code === undefined) continue;
    out.push(Math.floor(code / 100) + 0xa0, (code % 100) + 0xa0);
  }
  return out;
}

/** Python `_gb_code(s)`：编码后恰好 2 字节 ⇒ 区位码，否则 null */
export function gbCode(s: string): number | null {
  const b = gbBytes(s);
  if (b.length !== 2) return null;
  return (b[0] - 0xa0) * 100 + (b[1] - 0xa0);
}

/** 判据用：整张表按区位码升序 ⇒ [[字符, 区位码], ...] */
export function gbTableDump(): Array<[string, number]> {
  return Array.from(table().entries()).sort((a, b) => a[1] - b[1]);
}

/**
 * 判据用：扫 [from, to) 码点区间，返回所有「单字符 gbCode 非 null」的 [码点, 区位码]。
 * ⭐ 用来证明「表外没有别的码点能编出 2 字节」——只查表会漏掉这种分歧。
 */
export function gbScan(from: number, to: number): Array<[number, number]> {
  const out: Array<[number, number]> = [];
  for (let cp = from; cp < to; cp++) {
    const c = gbCode(String.fromCodePoint(cp));
    if (c !== null) out.push([cp, c]);
  }
  return out;
}
