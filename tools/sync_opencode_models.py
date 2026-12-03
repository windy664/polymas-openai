#!/usr/bin/env python3
"""tools/sync_opencode_models.py —— 把网关探测出来的模型清单同步进 opencode 配置。

⭐ 为什么需要（2026-12-01 用户需求驱动）：
   「下学期的课程名字啥的可能会变」⇒ opencode 里写死的那份 models 清单会过期
   ⇒ 课程一换，opencode 的模型选择器里还挂着旧名字
   ⇒ 让它**从网关自动同步**（网关那份是实时探测出来的）。

⚠️ **安全约束**：
   · **只改** `providers.polymas.models`；`apiKey` / `baseURL` 原样保留
   · 写之前**备份**（`opencode.json.bak-<时间戳>`）
   · 写完 `chmod 600`（里面有 key）
   · **默认干跑**，要 `--apply` 才真写

用法：
    python3 tools/sync_opencode_models.py            # 干跑：只看会变成什么
    python3 tools/sync_opencode_models.py --apply    # 真写
    python3 tools/sync_opencode_models.py --apply --url http://127.0.0.1:8402/v1
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8402/v1"
DEFAULT_CFG = os.path.expanduser("~/.config/opencode/opencode.json")
ENV_FILE = os.path.expanduser("~/.config/polymas-openai/env")

#: ⭐⭐⭐ **每个模型要声明的 `limit`**（opencode v2.4.3 起，**没有 limit 就没有
#:    自动 compact**——官方文档：「A model with neither has no automatic
#:    compaction」）
#:
#: ⚠️⚠️ **单位不是「真 token」**：opencode 的 token 估算是
#:    `round(len(text) / 4)`（实测自 v2.4.3 二进制：var Nj=4）
#:    ⇒ 中文会被低估 3~4 倍 ⇒ **limit.context 的实际含义是「字符 ÷ 4」**
#:    ⇒ 100000 ⇒ 约 **40 万字符**的会话。
#:
#: 数字依据（2026-12-02 实测）：
#:   · 上游真实上限 ≈ **80 万字**（80 万无损；100 万起**静默截断**、单轮 118s）
#:   · 网关历史预算 = **20 万字**（`POLYMAS_MAX_CONTEXT_CHARS` 默认）
#:   · opencode 会话总量 ≈ system 12 万 + 工具 1.4 万 + 历史 20 万 ≈ **33 万字**
#:     ⇒ 33 万字 ≈ 8.3 万「opencode 单位」
#:   · 阈值 = window − buffer(默认 15%) ⇒ window=10 万 ⇒ 阈值 8.5 万
#:     ⇒ **正好在网关开始截断之前触发 compact**（顺序对：先 compact，再截断）
#:
#: `input` 要**一起写**：官方文档明确说了——
#:   「raising only limit.context leaves the window at the catalog's input limit」
#:   （窗口 = min(input, context) ⇒ 只写 context 可能不生效）
#:
#: `output` = 8192：限制 opencode 请求的 max_tokens
#:   （opencode 会按剩余窗口算 maxTokens，不设上限时会要到 32000）。
DEFAULT_LIMIT_CONTEXT = 100000
DEFAULT_LIMIT_INPUT = 100000
DEFAULT_LIMIT_OUTPUT = 8192


def api_key() -> str:
    """从网关的 env 文件里取 key（**不打印**）。"""
    try:
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                if line.startswith("POLYMAS_API_KEY="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return os.environ.get("POLYMAS_API_KEY", "").strip()


def fetch_models(url: str) -> list[dict]:
    req = urllib.request.Request(url.rstrip("/") + "/models")
    key = api_key()
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode("utf-8", "replace"))
    return list(data.get("data") or [])


def build_models(rows: list[dict], old: dict, kinds: set[str] | None = None,
                 drop_probed_combo: bool = True,
                 limit: dict | None = None) -> dict:
    """网关清单 ⇒ opencode 的 `models` 映射。

    ⭐ **已有条目的显示名保留**：用户手写的中文名比网关自动生成的
       「XXX（别名 netsec）」好看 ⇒ 不覆盖。
    ⭐ **只丢「探测出来的」组合别名**（`probed=true` 且 `kind=combo`）：
       实测 4 门课代表 × 10 模型 = 40 条 ⇒ 全塞进去会把 opencode 的
       模型选择器淹掉；
       ⚠️ **静态组合别名必须留**（`netsec-glm` 那些是用户正在用的）
       ⇒ 所以判据是 `probed` 标记，**不是** `kind`。
    """
    out: dict[str, dict] = {}
    for r in rows:
        mid = str(r.get("id") or "").strip()
        if not mid:
            continue
        kind = str(r.get("kind") or "")
        if kinds is not None and kind not in kinds:
            continue
        if drop_probed_combo and r.get("probed") and kind == "combo":
            continue
        name = ""
        prev = old.get(mid) if isinstance(old.get(mid), dict) else {}
        if prev:
            name = str(prev.get("name") or "")
        if not name:
            name = str(r.get("display_name") or mid)
        entry: dict = {"name": name}
        # ⭐⭐⭐ **写 limit**（没有 limit ⇒ opencode **不做自动 compact**）
        #   ① 用户手写过的 limit **保留**（不覆盖人家的意图）
        #   ② 否则用默认的（context/input/output 三个一起写）
        old_limit = prev.get("limit")
        if isinstance(old_limit, dict) and old_limit:
            entry["limit"] = {k: v for k, v in old_limit.items()
                              if isinstance(v, (int, float))}
        elif limit:
            entry["limit"] = dict(limit)
        out[mid] = entry
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="把网关的模型清单同步进 opencode 配置")
    ap.add_argument("--url", default=DEFAULT_URL, help="网关的 /v1 根地址")
    ap.add_argument("--config", default=DEFAULT_CFG, help="opencode.json 路径")
    ap.add_argument("--apply", action="store_true", help="真写（默认干跑）")
    ap.add_argument("--all", action="store_true",
                    help="连「课程×模型」组合别名也同步（默认不同步：太吵）")
    ap.add_argument("--context", type=int, default=DEFAULT_LIMIT_CONTEXT,
                    help="limit.context（opencode 单位 = 字符/4；默认 %(default)s）")
    ap.add_argument("--input", type=int, default=DEFAULT_LIMIT_INPUT,
                    help="limit.input（窗口 = min(input, context)；默认 %(default)s）")
    ap.add_argument("--output", type=int, default=DEFAULT_LIMIT_OUTPUT,
                    help="limit.output（限制 max_tokens；默认 %(default)s）")
    ap.add_argument("--no-limit", action="store_true",
                    help="不给模型写 limit（= 放弃自动 compact，一般别用）")
    args = ap.parse_args()
    limit = None if args.no_limit else {"context": args.context,
                                        "input": args.input,
                                        "output": args.output}

    try:
        rows = fetch_models(args.url)
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"❌ 拉 {args.url}/models 失败：{e}")
        print("   （网关在跑吗？`systemctl --user status polymas-openai`）")
        return 1

    try:
        with open(args.config, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        print(f"❌ 读 {args.config} 失败：{e}")
        return 1

    providers = cfg.setdefault("providers", {})
    polymas = providers.setdefault("polymas", {})
    old = polymas.get("models") or {}
    kinds = None if args.all else {"default", "upstream", "course", "combo",
                                   "model", "auto",
                                   # ⭐ 图谱课「AI 学伴路」的模型（kg-kimi 等，2026-12-03）
                                   "kg"}
    new = build_models(rows, old if isinstance(old, dict) else {}, kinds,
                       drop_probed_combo=not args.all, limit=limit)

    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    renamed = sorted(k for k in set(new) & set(old)
                     if old[k].get("name") != new[k].get("name"))
    limited = sorted(k for k in set(new) & set(old)
                     if (old[k] or {}).get("limit") != new[k].get("limit"))

    print(f"网关清单 {len(rows)} 条；opencode 现有 {len(old)} 条 ⇒ 新 {len(new)} 条")
    if added:
        print(f"  + 新增 {len(added)}：{', '.join(added[:12])}"
              + (" …" if len(added) > 12 else ""))
    if removed:
        print(f"  - 移除 {len(removed)}：{', '.join(removed[:12])}"
              + (" …" if len(removed) > 12 else ""))
    if renamed:
        print(f"  ~ 改名 {len(renamed)}：{', '.join(renamed[:12])}"
              + (" …" if len(renamed) > 12 else ""))
    if limited:
        print(f"  ~ limit 变化 {len(limited)} 条"
              f"（例：{limited[0]} → {new[limited[0]].get('limit')}）")

    if not args.apply:
        print("\n（干跑，没写。加 --apply 才写）")
        return 0

    backup = f"{args.config}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(args.config, backup)
    polymas["models"] = new
    tmp = args.config + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, args.config)
    os.chmod(args.config, 0o600)
    print(f"\n✅ 已写入 {args.config}（备份 {backup}，权限 600）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
