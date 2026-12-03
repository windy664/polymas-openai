#!/usr/bin/env python3
"""
verify_secret.py —— `secretStr` 的**三路对照**验证。

| 路 | 产出 secretStr 的方式 |
|---|---|
| A | 纯 Python（`polymas_crypto.py`） |
| B | **真 2.js** 在 Node VM sandbox 里跑（`tools/oracle_2js.js`） |
| C | 线上抓包里真实请求用的那个（可选，手动贴） |

⇒ A == B ⇒ 契约对；A == C ⇒ 跟真实流量一致。

用法：
    python3 tools/verify_secret.py            # A vs B
    python3 tools/verify_secret.py --real '<抓包里的 secretStr>'

⚠️ 需要 node 和 2.js：
    curl -o /tmp/2.js https://base2.upstream.example.com/js/2.js
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import polymas_crypto as pc  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ORACLE = os.path.join(HERE, "oracle_2js.js")
JS_PATH = os.environ.get("PM_2JS", "/tmp/2.js")

# 自检里用的两条明文。
# ⚠️ 抓包里那条 secretStr 对应的是 **PLAINS[1]**（带 classId）——
#    抓包时的前端把 {courseId, classId} 一起加密了。
PLAINS = [
    {"courseId": "2102376296069148672"},
    {"courseId": "2102376296069148672", "classId": "310569"},
]
REAL_PLAIN_INDEX = 1


def fetch_sl() -> str:
    import urllib.request
    return pc.fetch_enc_blob(
        lambda u: urllib.request.urlopen(u, timeout=30).read().decode("utf-8", "replace"),
        6)


def oracle(plain: dict, sl: str) -> str | None:
    """用真 2.js 算一遍（Node VM sandbox）。

    ⚠️⚠️ 明文必须和 Python 侧**逐字节相同** ⇒ 用同样的紧凑 JSON
       （`json.dumps` 默认会加空格 ⇒ 密文完全不同 ⇒ 会误判成「实现错了」）。
    """
    if not shutil.which("node"):
        print("⚠️ 没有 node ⇒ 跳过 B 路")
        return None
    if not os.path.exists(JS_PATH):
        print(f"⚠️ 找不到 2.js（{JS_PATH}）⇒ 跳过 B 路")
        print(f"   curl -o {JS_PATH} https://base2.upstream.example.com/js/2.js")
        return None
    env = dict(os.environ, PM_SL=sl)
    packed = json.dumps(plain, ensure_ascii=False, separators=(",", ":"))
    r = subprocess.run(["node", ORACLE, "secret", packed],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print("⚠️ oracle 失败：", r.stderr[:400])
        return None
    try:
        return json.loads(r.stdout)["secret"]
    except Exception:
        print("⚠️ oracle 输出异常：", r.stdout[:400])
        return None


def main() -> int:
    real = None
    if "--real" in sys.argv:
        real = sys.argv[sys.argv.index("--real") + 1]

    sl = fetch_sl()
    aes_key = pc.aes_key_from_blob(sl)
    print(f"sl 长度 = {len(sl)}   AES 密钥 cKey = {aes_key!r}")
    print(f"AES 密钥是否每次都一样：", end=" ")
    sl2 = fetch_sl()
    print("是 ✅" if sl2 == sl else f"否 ❌（{sl2[:30]}…）")
    print()

    ok = True
    for idx, plain in enumerate(PLAINS):
        a = pc.secret_str(plain, sl)
        b = oracle(plain, sl)
        print(f"明文 {json.dumps(plain, ensure_ascii=False)}")
        print(f"  A 纯 Python : {a}")
        print(f"  B 真 2.js   : {b}")
        if b is not None:
            same = (a == b)
            ok = ok and same
            print(f"  A == B      : {'✅' if same else '❌'}")
        if real and idx == REAL_PLAIN_INDEX:
            same_c = (a == real)
            ok = ok and same_c
            print(f"  C 抓包      : {real}")
            print(f"  A == C      : {'✅' if same_c else '❌'}")
        print()

    if real is None:
        print("（没给 --real ⇒ 只验了 A vs B；抓包里的那条请手动贴）")
    else:
        print(f"（--real 只跟第 {REAL_PLAIN_INDEX + 1} 条明文比 —— "
              f"抓包那条就是它加密的）")
    print("结论：", "✅ 全对" if ok else "❌ 有出入")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
