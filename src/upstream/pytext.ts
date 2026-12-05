// pytext.ts —— 上游客户端额外需要的 Python **字节/文本**语义
//
// ⚠️ 不重复造：str.strip / len / lower / json.loads / json.dumps 一律用
//    protocol/pyjson.ts 与 prompt/pystr.ts。这里只补上游层新用到的：
//    · bytes.decode(utf-8, replace)（**逐行**解码，SSE 靠它）
//    · str.splitlines()（Python 的行边界集合比换行符多得多）
//    · urllib.parse.unquote（AI-POLY-UINFO 是 URL-encoded JSON）
//    · base64.urlsafe_b64decode（JWT payload；非严格模式）

/** Python bytes.decode(utf-8, replace)：每个「最大非法子序列」落一个 U+FFFD */
export function pyDecodeUtf8Replace(bytes: Uint8Array): string {
  const n = bytes.length;
  let out = "";
  let i = 0;
  while (i < n) {
    const b = bytes[i];
    if (b < 0x80) {
      out += String.fromCharCode(b);
      i++;
      continue;
    }
    // 起始字节 ⇒ 期望的续字节数与**第二个字节**的合法区间
    let need = 0;
    let lo = 0x80;
    let hi = 0xbf;
    if (b >= 0xc2 && b <= 0xdf) {
      need = 1;
    } else if (b === 0xe0) {
      need = 2;
      lo = 0xa0;
    } else if (b >= 0xe1 && b <= 0xec) {
      need = 2;
    } else if (b === 0xed) {
      need = 2;
      hi = 0x9f; // 代理区 ED A0..BF 非法
    } else if (b === 0xee || b === 0xef) {
      need = 2;
    } else if (b === 0xf0) {
      need = 3;
      lo = 0x90;
    } else if (b >= 0xf1 && b <= 0xf3) {
      need = 3;
    } else if (b === 0xf4) {
      need = 3;
      hi = 0x8f; // > U+10FFFF 非法
    } else {
      // 0x80-0xbf（孤立续字节）/ 0xc0 / 0xc1（过长编码）/ 0xf5-0xff
      out += "\ufffd";
      i++;
      continue;
    }
    const j0 = i + 1;
    if (j0 >= n) {
      out += "\ufffd"; // 结尾截断：整段未完成序列 ⇒ 1 个 U+FFFD
      i = n;
      continue;
    }
    const b2 = bytes[j0];
    if (b2 < lo || b2 > hi) {
      out += "\ufffd"; // 最大子序列 = 起始字节本身
      i = j0;
      continue;
    }
    let j = j0 + 1;
    let truncated = false;
    while (j - j0 < need) {
      if (j >= n) {
        truncated = true;
        break;
      }
      const bk = bytes[j];
      if (bk < 0x80 || bk > 0xbf) break;
      j++;
    }
    if (truncated) {
      out += "\ufffd";
      i = n;
      continue;
    }
    if (j - j0 < need) {
      out += "\ufffd"; // 中途遇到非法续字节 ⇒ 最大子序列 = bytes[i..j-1]
      i = j;
      continue;
    }
    let cp: number;
    if (need === 1) cp = ((b & 0x1f) << 6) | (b2 & 0x3f);
    else if (need === 2) cp = ((b & 0x0f) << 12) | ((b2 & 0x3f) << 6) | (bytes[j - 1] & 0x3f);
    else {
      cp =
        ((b & 0x07) << 18) |
        ((b2 & 0x3f) << 12) |
        ((bytes[j - 2] & 0x3f) << 6) |
        (bytes[j - 1] & 0x3f);
    }
    out += String.fromCodePoint(cp);
    i = j;
  }
  return out;
}

/** 严格 UTF-8 解码（Python open(encoding=utf-8) / json.loads(bytes)）：失败返回 null */
export function pyDecodeUtf8Strict(bytes: Uint8Array): string | null {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

/** Python str.splitlines() 的行边界集合（**不只是换行符**） */
const LINE_BREAKS: Set<string> = new Set([
  "\n", "\r", "\v", "\f", "\u001c", "\u001d", "\u001e", "\u0085", "\u2028", "\u2029",
]);

/** Python str.splitlines()：CRLF 算一个边界；末尾边界不产生空尾项 */
export function pySplitlines(s: string): string[] {
  const out: string[] = [];
  let cur = "";
  const cps = Array.from(s);
  for (let i = 0; i < cps.length; i++) {
    const ch = cps[i];
    if (LINE_BREAKS.has(ch)) {
      if (ch === "\r" && cps[i + 1] === "\n") i++;
      out.push(cur);
      cur = "";
    } else {
      cur += ch;
    }
  }
  if (cur.length > 0) out.push(cur);
  return out;
}

const HEX2: Map<string, number> = new Map();
for (let i = 0; i < 10; i++) HEX2.set(String(i), i);
for (let i = 0; i < 6; i++) {
  HEX2.set(String.fromCharCode(97 + i), 10 + i);
  HEX2.set(String.fromCharCode(65 + i), 10 + i);
}

/** Python urllib.parse.unquote_to_bytes（str 输入） */
export function pyUnquoteToBytes(s: string): Uint8Array {
  const enc = new TextEncoder().encode(s);
  if (enc.length === 0) return enc;
  // Python: bits = string.split(b"%")
  const bits: Uint8Array[] = [];
  let cur: number[] = [];
  for (const b of enc) {
    if (b === 0x25) {
      bits.push(Uint8Array.from(cur));
      cur = [];
    } else {
      cur.push(b);
    }
  }
  bits.push(Uint8Array.from(cur));
  if (bits.length === 1) return enc;
  const parts: Uint8Array[] = [bits[0]];
  for (let k = 1; k < bits.length; k++) {
    const item = bits[k];
    const h0 = item.length >= 1 ? String.fromCharCode(item[0]) : "";
    const h1 = item.length >= 2 ? String.fromCharCode(item[1]) : "";
    const v0 = HEX2.get(h0);
    const v1 = HEX2.get(h1);
    if (item.length >= 2 && v0 !== undefined && v1 !== undefined) {
      parts.push(Uint8Array.from([(v0 << 4) | v1]));
      parts.push(item.slice(2));
    } else {
      // Python: except KeyError ⇒ 原样保留 % + item
      parts.push(Uint8Array.from([0x25]));
      parts.push(item);
    }
  }
  let total = 0;
  for (const p of parts) total += p.length;
  const out = new Uint8Array(total);
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}

/** Python urllib.parse.unquote(s)（encoding=utf-8, errors=replace） */
export function pyUnquote(s: string): string {
  if (!s.includes("%")) return s;
  // Python: bits = _asciire.split(s)（_asciire = ([\x00-\x7f]+)，**带捕获组**）
  //   ⇒ re.split 带一个捕获组 ⇒ [前缀, ASCII段1, 中间, ASCII段2, …, 后缀]
  //   ⚠️ bits[0] 是**第一个 ASCII 段之前**的部分（字符串以 ASCII 开头时是 ""）
  const bits: string[] = [];
  const re = /[\x00-\x7f]+/g;
  let last = 0;
  for (;;) {
    const m = re.exec(s);
    if (m === null) break;
    bits.push(s.slice(last, m.index));
    bits.push(m[0]);
    last = m.index + m[0].length;
  }
  bits.push(s.slice(last));
  let out = bits.length > 0 ? bits[0] : "";
  for (let i = 1; i < bits.length; i += 2) {
    out += pyDecodeUtf8Replace(pyUnquoteToBytes(bits[i]));
    if (i + 1 < bits.length) out += bits[i + 1];
  }
  return out;
}

const B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const B64_TABLE: Int16Array = new Int16Array(128).fill(-1);
for (let i = 0; i < B64_ALPHABET.length; i++) B64_TABLE[B64_ALPHABET.charCodeAt(i)] = i;

/**
 * Python base64.urlsafe_b64decode(s) ⇒ binascii.a2b_base64(validate=False)
 * 非严格模式：**跳过**字母表外的字符；padding 补足一个 quad 就收工；
 * 末尾 quad 残留 1 个字符 ⇒ binascii.Error（这里返回 null）。
 */
export function pyB64UrlDecode(s: string): Uint8Array | null {
  const out: number[] = [];
  let quad = 0;
  let acc = 0;
  let pads = 0;
  const flushPartial = (): void => {
    if (quad === 2) out.push((acc >> 4) & 0xff);
    else if (quad === 3) out.push((acc >> 10) & 0xff, (acc >> 2) & 0xff);
  };
  for (let i = 0; i < s.length; i++) {
    const ch = s[i];
    if (ch === "=") {
      pads++;
      if (quad >= 2 && quad + pads >= 4) {
        flushPartial();
        return Uint8Array.from(out);
      }
      continue;
    }
    const code = s.charCodeAt(i);
    const v = code < 128 ? B64_TABLE[code] : -1;
    if (v < 0) continue; // 非严格：跳过非法字符
    pads = 0;
    acc = (acc << 6) | v;
    quad++;
    if (quad === 4) {
      out.push((acc >> 16) & 0xff, (acc >> 8) & 0xff, acc & 0xff);
      acc = 0;
      quad = 0;
    }
  }
  if (quad === 1) return null; // Incorrect padding
  flushPartial();
  return Uint8Array.from(out);
}
