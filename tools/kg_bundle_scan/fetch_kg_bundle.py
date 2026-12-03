#!/usr/bin/env python3
"""抓取上游平台 AI 课（图谱课 mapCourse）前端 bundle —— 纯静态资源，无凭证无会话。

为什么需要它（2026-12-03）：
  之前「图谱课有没有 Kimi」查不出来，是因为**扫错了平台**：
    polymas 课代表   → hike-teaching-center.polymas.com   （137 chunk）
    上游平台 AI 课     → upstream-web.upstream.example.com （423 chunk / 46 MB）★
  图谱课（程序设计基础 / 高等数学I(理)）在**后者** ⇒ 模型清单只在后者里。

用法：
  python3 tools/kg_bundle_scan/fetch_kg_bundle.py            # 抓到 /tmp/kg_bundle
  python3 tools/kg_bundle_scan/scan_models.py                # 扫模型清单/契约

⚠️ 只抓静态 js，不打任何业务接口 ⇒ 不产生任何会话记录。
"""
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = "https://upstream-web.upstream.example.com"
OUT = os.environ.get("KG_BUNDLE_DIR", "/tmp/kg_bundle")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")


def get(url: str, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def save(name: str, data: bytes) -> int:
    with open(os.path.join(OUT, name), "wb") as f:
        f.write(data)
    return len(data)


def main() -> int:
    os.makedirs(OUT, exist_ok=True)
    html = get(ROOT + "/").decode("utf-8", "replace")
    with open(os.path.join(OUT, "page.html"), "w") as f:
        f.write(html)
    entries = re.findall(r'src="(/assets/[^"]+\.js)"', html)
    if not entries:
        print("找不到入口 js，页面结构变了？")
        print(html[:600])
        return 1
    main_name = os.path.basename(entries[0])
    main = get(ROOT + entries[0])
    save(main_name, main)
    print("main:", main_name, len(main))

    m = re.search(rb'm\.f\|\|\(m\.f=\[(.*?)\]\)', main, re.S) or \
        re.search(rb'm\.f=\[(.*?)\]', main, re.S)
    names = [n.decode() for n in re.findall(rb'"([^"]+\.js)"', m.group(1))] if m else []
    print("chunks listed:", len(names))

    def fetch_chunk(n: str):
        try:
            d = get(ROOT + "/" + n.lstrip("/"))
            save(os.path.basename(n), d)
            return (n, len(d), None)
        except Exception as e:            # noqa: BLE001
            return (n, 0, str(e))

    fail = []
    with ThreadPoolExecutor(max_workers=16) as ex:
        for n, sz, err in ex.map(fetch_chunk, names):
            if err:
                fail.append((n, err))
    print("downloaded:", len(names) - len(fail), "failed:", len(fail))

    have = set(names) | {main_name}
    second = set()
    for fn in os.listdir(OUT):
        if not fn.endswith(".js"):
            continue
        blob = open(os.path.join(OUT, fn), "rb").read()
        for mm in re.finditer(rb'["\x27]?/assets/([A-Za-z0-9_.-]+\.js)["\x27]?', blob):
            second.add(mm.group(1).decode())
    todo = sorted(x for x in second if x not in have)
    if todo:
        print("second-level new:", len(todo))
        with ThreadPoolExecutor(max_workers=16) as ex:
            res = list(ex.map(fetch_chunk, todo))
        print("second ok:", sum(1 for r in res if not r[2]))

    tot = cnt = 0
    for fn in os.listdir(OUT):
        if fn.endswith(".js"):
            tot += os.path.getsize(os.path.join(OUT, fn))
            cnt += 1
    print("TOTAL bytes:", tot, "files:", cnt)
    return 0


if __name__ == "__main__":
    sys.exit(main())
