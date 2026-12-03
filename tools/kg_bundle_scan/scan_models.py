#!/usr/bin/env python3
"""scan_models.py —— 从图谱课 bundle 里挖「模型清单 + 请求契约」。

先跑 fetch_kg_bundle.py，再跑本脚本。输出：
  1. AI_MODEL_OPTIONS / ModelSelector 里的模型清单（学生端 + 教师端）
  2. 模型是怎么进请求体的（model 字段赋值点）
  3. Dify 的 taskName 变体（kg-qa-*）—— 决定「哪条路能切模型」
  4. 相关端点（Dify v1/v2、deepseek 直答、platform/stream、qa/info）
"""
import os
import re
import sys

OUT = os.environ.get("KG_BUNDLE_DIR", "/tmp/kg_bundle")


def files():
    return sorted(f for f in os.listdir(OUT) if f.endswith(".js"))


def find(pattern, label, limit=12, before=400, after=900, show=True):
    print("=" * 26, label)
    pat = re.compile(pattern, re.I)
    n = 0
    for fn in files():
        blob = open(os.path.join(OUT, fn), "rb").read()
        for m in pat.finditer(blob):
            n += 1
            if show and n <= limit:
                s = max(0, m.start() - before)
                e = min(len(blob), m.end() + after)
                print(f"--- [{fn} @{m.start()}]")
                print(blob[s:e].decode("utf-8", "replace"))
    print(f"(命中 {n} 处)")
    return n


def main() -> int:
    if not os.path.isdir(OUT):
        print("corpus 不存在，先跑 fetch_kg_bundle.py")
        return 1
    find(rb'AI_MODEL_OPTIONS\s*=\s*\[', '① 学生端模型清单 (AI_MODEL_OPTIONS)', limit=2, before=0, after=700)
    find(rb'label:"Kimi"|label:"KIMI"', '① Kimi 条目', limit=3, before=300, after=200)
    find(rb'model:\s*wd\?', '② model 字段怎么赋值', limit=2, before=200, after=400)
    find(rb'kg-qa-[a-z0-9\-]+', '③ Dify taskName 变体（决定哪条路能切模型）', limit=8, before=80, after=120)
    find(rb'dify/gateway/t/[a-z0-9/\-]+', '④ Dify 端点', limit=12, before=120, after=120)
    find(rb'ai/config/qa/info', '④ 按课配置端点（决定这门课开不开模型切换）', limit=6, before=200, after=200)
    find(rb'qa/platform/stream', '④ AI 学伴 stream 端点（带 model 的那条路）', limit=4, before=400, after=400)
    find(rb'MaaS_[A-Za-z0-9_]+', '⑤ kg-agent 的 model 取值', limit=6, before=150, after=150)
    return 0


if __name__ == "__main__":
    sys.exit(main())
