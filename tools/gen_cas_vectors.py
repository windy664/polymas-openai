#!/usr/bin/env python3
"""生成 CAS 判据期望表 tools/fixtures/cas_vectors.json。

⭐ 为什么要有这个脚本：期望值必须**独立于 Rust 实现**产出。
   若期望从 rs/ 的代码里抄，实现改错时期望会跟着一起错（纪律①：判据不能和被测对象共表）。
   本脚本按 docs 里 recon 记下的 4 条语义用 Python 独立实现一遍（**不读 rs/ 下任何代码**），
   并用两张「页面 JS 实测」的密文做自校验：自校验不过就拒绝写表。

用法：python3 tools/gen_cas_vectors.py            # 写表
      python3 tools/gen_cas_vectors.py --check    # 只校验（表与生成器是否漂移）

语义来源（docs/jwxt-recon.md「密码加密（Ohdave BigInt RSA）」）：
  1. 按 chunkSize = 2×h(modulus) 个字符分块（h = 最高非零 16-bit digit 下标）
  2. 每块 m = Σ char[i]·256^i（charCode 当字节做小端打包）
  3. c = m^e mod n（裸 RSA，无填充）
  4. 输出每块按 16-bit limb 自高到低每组 4 位 hex（宽度=(最高非零 limb 下标+1)×4，
     **不补齐**到固定宽度），多块用单个空格连接
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tools/fixtures/cas_vectors.json"

MODULUS_HEX = (
    "00b5eeb166e069920e80bebd1fea4829d3d1f3216f2aabe79b6c47a3c18dcee5fd22c2e7ac519cab59198"
    "ece036dcf289ea8201e2a0b9ded307f8fb704136eaeb670286f5ad44e691005ba9ea5af04ada5367cd724"
    "b5a26fdb5120cc95b6431604bd219c6b7d83a6f8f24b43918ea988a76f93c333aa5a20991493d4eb1117e7b1"
)
EXPONENT_HEX = "010001"

# ⭐ 两张由**真实页面 JS**（2.js）生成的密文：这是全表最高权威，
#    本脚本自己的实现必须能复现它们，否则拒绝写表。
FRONTEND_VECTORS = [
    ("TESTPASS123", "574f115af2fb253cc526e8cf990330391d9d1a91175839e77e6a7ca290318ea0e3dec3d3141c15dce4875b9b613df1b034e6bf66ab3a2e399d90b08abf5cfeb20e58a4460334b8413a8529741e1cf9ada3c1673fd4e6e6a33ff7871b91e0e3d275086469dab45b912a5b7236023acc0b9009a31d30872fb5169293b4217dd545"),
    ("abc123", "754a54d655d2c24a649ee9cba2e62348dffde8493adcfe7b78a9b3d499c7579b74013e5eda83b580f99a6060583ae9d57fba94b8a90496338a4fb3becb289194844d892f3e8af62f83f3e195ffe7b134b3dbc4a2c87cfe3f41b3e6436c1fdc76b696ddcd8bc1e5c5007784dbb87864bb0292859a5977997c470720b523387728"),
]

EVALUATE_CASES = [
    {"expr": "8+2", "expected": "10"},
    {"expr": "9*2", "expected": "18"},
    {"expr": "9×2", "expected": "18", "note": "全角乘号（2 字节字符：Rust 版若按字节切字符串会 panic）"},
    {"expr": "1-9", "expected": None, "note": "减出负数 ⇒ 明确失败，不许静默返回"},
    {"expr": "8/2", "expected": None, "note": "未知运算符"},
    {"expr": "82", "expected": None, "note": "缺运算符"},
    {"expr": "8+2+3", "expected": None, "note": "多余字符必须显式拒绝，不许只取前三个"},
]


def h_digit(modulus_hex: str) -> int:
    groups = [modulus_hex[i : i + 4] for i in range(0, len(modulus_hex), 4)]
    return max(i for i, g in enumerate(groups) if int(g, 16) != 0)


def limb_hex(c: int) -> str:
    if c == 0:
        return "0000"
    out = []
    while c > 0:
        out.append("%04x" % (c & 0xFFFF))
        c >>= 16
    return "".join(reversed(out))


def encrypt(text: str, exponent_hex: str = EXPONENT_HEX, modulus_hex: str = MODULUS_HEX) -> str:
    n = int(modulus_hex, 16)
    e = int(exponent_hex, 16)
    chunk = 2 * h_digit(modulus_hex)
    blocks = []
    for off in range(0, len(text), chunk):
        piece = text[off : off + chunk]
        buf = bytearray(chunk)
        for i, ch in enumerate(piece):
            buf[i] = ord(ch) & 0xFF
        blocks.append(limb_hex(pow(int.from_bytes(bytes(buf), "little"), e, n)))
    return " ".join(blocks)


def build() -> dict:
    h = h_digit(MODULUS_HEX)
    chunk = 2 * h
    max_block_hex = (h + 1) * 4

    vectors = []
    for text, cipher in FRONTEND_VECTORS:
        got = encrypt(text)
        if got != cipher:
            raise SystemExit(
                "⛔ 自校验失败：本脚本的实现复现不了页面 JS 的密文，拒绝写表\n"
                f"   text={text}\n   expected={cipher}\n   got     ={got}"
            )
        vectors.append(
            {
                "id": "frontend-" + text,
                "text": text,
                "ciphertext": cipher,
                "source": "页面 2.js 实测（源头 Ru41 plugins/jwxt/src/source.rs）",
            }
        )

    # 多块 / 边界路径：前端向量只覆盖单块，这里由本脚本独立算出。
    for n_chars in (chunk, chunk + 1, 200):
        text = "a" * n_chars
        vectors.append(
            {
                "id": f"py-repeat-a-{n_chars}",
                "repeat": {"ch": "a", "n": n_chars},
                "ciphertext": encrypt(text),
                "source": "tools/gen_cas_vectors.py 按 recon 4 条语义独立算出",
            }
        )

    return {
        "meta": {
            "generated_by": "tools/gen_cas_vectors.py",
            "count": len(vectors) + len(EVALUATE_CASES),
            "note": "期望值必须由生成器产出，不许手改；改语义先改生成器再重跑",
        },
        "captcha": {
            "samples_dir": "rs/tests/fixtures/cas_captcha",
            "labels_file": "rs/tests/fixtures/cas_captcha/labels.json",
            "count": 40,
        },
        "rsa": {
            "modulus_hex": MODULUS_HEX,
            "exponent_hex": EXPONENT_HEX,
            "chunk_chars": chunk,
            "max_block_hex": max_block_hex,
            "vectors": vectors,
        },
        "evaluate": EVALUATE_CASES,
    }


def main() -> int:
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    if "--check" in sys.argv:
        if not OUT.exists():
            print(f"⛔ 表不存在：{OUT}")
            return 1
        if OUT.read_text(encoding="utf-8") != text:
            print("⛔ 表与生成器漂移：重跑 python3 tools/gen_cas_vectors.py")
            return 1
        print(f"OK 表与生成器一致（{data['meta']['count']} 条）")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"写出 {OUT.relative_to(ROOT)}（{data['meta']['count']} 条）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
