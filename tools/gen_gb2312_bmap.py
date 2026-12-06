#!/usr/bin/env python3
"""gen_gb2312_bmap.py —— 生成 GB2312 已分配区位位图（供 src/catalog/gb2312.ts 使用）。

⭐ 为什么需要它（阶段 5b · 课程目录移植）：
   polymas_catalog.pinyin_initial 靠「GB2312 区位码二分」取拼音首字母，
   TS 侧没有 gb2312 codec ⇒ 用「位图 + TextDecoder(gbk) 一次性解码」还原同一张表。

⚠️ 两个坑（2026-12-06 实测）：
   1. GBK 比 Python 的 gb2312 多解出 **733 个未分配区位** ⇒ 必须用位图排除，
      只解 Python 真正能编码的 7445 个区位；
   2. GBK 与 Python gb2312 有 **2 个区位解出的字符不同** ⇒ 用 OVERRIDES 覆盖成 Python 的。

用法：python3 -u tools/gen_gb2312_bmap.py
产物：src/catalog/gb2312_data.ts（勿手改）+ tools/fixtures/gb2312_bmap.json
"""
from __future__ import annotations

import base64
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NL, NT = 0xF7 - 0xA1 + 1, 0xFE - 0xA1 + 1   # lead 87 × trail 94
assert (NL, NT) == (87, 94)


def probe():
    """扫全码点空间 ⇒ [(lead, trail, 区位码, 字符)]（Python gb2312 真能编码的那些）。"""
    out = []
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        ch = chr(cp)
        b = ch.encode("gb2312", errors="ignore")
        if len(b) != 2:
            continue
        # ⚠️ 这两个断言是「位图布局」的前提：一旦 Python 的 gb2312 表超出 87×94 网格，
        #    TS 侧还原算法就整体失效 ⇒ 必须当场炸，不许静默生成错表。
        assert 0xA1 <= b[0] <= 0xF7, (cp, b)
        assert 0xA1 <= b[1] <= 0xFE, (cp, b)
        out.append((b[0], b[1], (b[0] - 0xA0) * 100 + (b[1] - 0xA0), ch))
    return out


def main() -> None:
    A = probe()
    nb = NL * NT
    buf = bytearray((nb + 7) // 8)
    seen = {}
    for l, t, code, ch in A:
        i = (l - 0xA1) * NT + (t - 0xA1)
        buf[i >> 3] |= 1 << (i & 7)
        assert ch not in seen, ("gb2312 表出现重复字符", ch, seen.get(ch), (l, t))
        seen[ch] = (l, t)
    assert len(A) == 7445, ("已分配区位数变了", len(A))
    b64 = base64.b64encode(bytes(buf)).decode()

    # GBK 解码与 Python gb2312 不一致的区位 ⇒ TS 侧必须覆盖成 Python 的字符
    overrides = []
    for l, t, code, ch in A:
        g = bytes([l, t]).decode("gbk", errors="replace")
        if g != ch:
            overrides.append([code, ch])
    print("已分配区位:", len(A), "位图字节:", len(buf), "base64 长度:", len(b64))
    print("GBK≠gb2312 的区位:", overrides)

    os.makedirs(os.path.join(ROOT, "tools", "fixtures"), exist_ok=True)
    with open(os.path.join(ROOT, "tools", "fixtures", "gb2312_bmap.json"), "w",
              encoding="utf-8") as f:
        json.dump({"b64": b64, "nl": NL, "nt": NT, "count": len(A),
                   "overrides": overrides}, f, ensure_ascii=False)

    ov = ", ".join("[%d, %s]" % (code, json.dumps(ch, ensure_ascii=False))
                   for code, ch in overrides)
    ts = []
    ts.append("// ⚠️ 本文件由 tools/gen_gb2312_bmap.py 生成，**勿手改**")
    ts.append("// GB2312 已分配区位位图：%d 位 = %d lead × %d trail" % (nb, NL, NT))
    ts.append("// index = (lead - 0xA1) * %d + (trail - 0xA1)，lead 0xA1..0xF7，trail 0xA1..0xFE" % NT)
    ts.append("")
    ts.append("export const GB2312_NL = %d;" % NL)
    ts.append("export const GB2312_NT = %d;" % NT)
    ts.append("export const GB2312_COUNT = %d;" % len(A))
    ts.append("")
    ts.append("/** 位图（小端比特序）：bit i 置位 ⇒ 区位 i 已分配 */")
    ts.append("export const GB2312_B64 =")
    # 每行 76 字符，拼接成 TS 字符串字面量
    for k in range(0, len(b64), 76):
        ts.append("  " + json.dumps(b64[k:k + 76]) + " +")
    ts.append("  " + json.dumps(str()) + ";")
    ts.append("")
    ts.append("/** [区位码, 字符]：GBK 解码 ≠ Python gb2312 的区位，用 Python 的字符覆盖 */")
    ts.append("export const GB2312_OVERRIDES: Array<[number, string]> = [%s];" % ov)
    ts.append("")
    with open(os.path.join(ROOT, "src", "catalog", "gb2312_data.ts"), "w",
              encoding="utf-8") as f:
        f.write("\n".join(ts))
    print("已写 src/catalog/gb2312_data.ts")


if __name__ == "__main__":
    main()
