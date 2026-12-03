#!/usr/bin/env python3
"""
bench_concurrent.py —— polymas-openai 的**并发基准**。

⚠️ **为什么要自己测**（沿用 aixueban-openai 的教训）：
   aixueban 那套「30 并发全过」的结论**不适用**于 polymas
   —— 主机不同、鉴权不同、上游实现不同 ⇒ 只能自己量。

⭐ **测两种东西，别混**：
   --direct   直连上游（绕过网关）⇒ 量的是**上游**能扛多少
   （默认）  经网关              ⇒ 量的是**端到端**能扛多少
   ⇒ 两者的差 = 网关自己是不是瓶颈。

⭐ **判据复用网关自己的**（`polymas_openai.is_bad_answer`）
   —— 不另写一份判据，否则测出来的「成功率」和网关实际行为对不上。

用法：
  python3 tools/bench_concurrent.py --concurrency 1,4,8
  python3 tools/bench_concurrent.py --concurrency 8 --mode agent
  python3 tools/bench_concurrent.py --concurrency 4 --mode map
  python3 tools/bench_concurrent.py --concurrency 1,4 --direct --out /tmp/direct.json

⚠️ **每一条并发请求都是真实对话** ⇒ 会消耗上游额度、并在账号里留记录。
⚠️ 阶梯之间默认留 10 秒间隔（--gap），别把上游打限流了还继续加压。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_openai as P  # noqa: E402

# ── 负载：真实课程问题（短、快、贴近真实用法）────────────────────────────
AGENT_CASES = [
    ("国家安全教育", "这门课的考核方式有哪些？"),
    ("网络安全", "这门课有哪些章节？"),
    ("职业生涯规划", "这门课的目标是什么？"),
    ("思想道德与法治", "这门课主要讲什么？"),
]
MAP_CASES = [
    ("程序设计基础", "这门课主要讲什么内容？"),
    ("高等数学", "这门课一共有多少学分和学时？"),
]


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


class Result:
    __slots__ = ("ok", "kind", "course", "sec", "http", "err", "n",
                 "reasoning", "detail", "ttfb")

    def __init__(self, **kw):
        for s in self.__slots__:
            setattr(self, s, kw.get(s))


# ── 经网关 ────────────────────────────────────────────────────────────────
def hit_gateway(url: str, course: str, question: str, timeout: int,
                stream: bool) -> Result:
    body = {"model": f"polymas/{course}",
            "messages": [{"role": "user", "content": question}]}
    if stream:
        body["stream"] = True
    raw = json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions",
                                 data=raw, method="POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    ttfb = None
    try:
        if stream:
            # ⭐ 流式：**逐行读**，顺便量首字节延迟（TTFB）
            resp = urllib.request.urlopen(req, timeout=timeout)
            chunks: list[str] = []
            text, reasoning, done = "", 0, False
            while True:
                line = resp.readline()
                if not line:
                    break
                s = line.decode("utf-8", "replace").strip()
                if not s:
                    continue
                if ttfb is None:
                    ttfb = round(time.time() - t0, 2)
                if not s.startswith("data: "):
                    continue
                payload = s[6:]
                if payload == "[DONE]":
                    done = True
                    continue
                try:
                    d = json.loads(payload)
                    delta = d["choices"][0]["delta"]
                except Exception:
                    continue
                if "content" in delta:
                    text += delta["content"]
                if "reasoning_content" in delta:
                    reasoning += len(delta["reasoning_content"])
            resp.close()
            sec = round(time.time() - t0, 2)
            ok = done and not P.is_bad_answer(text, question)
            return Result(ok=ok, kind="stream_ok" if ok else "stream_bad",
                          course=course, sec=sec, http=200, err="", n=len(text),
                          reasoning=reasoning, detail=text[:120], ttfb=ttfb)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read().decode("utf-8", "replace")
            code = resp.status
    except urllib.error.HTTPError as e:
        data = e.read().decode("utf-8", "replace")
        code = e.code
    except Exception as e:  # noqa: BLE001
        return Result(ok=False, kind="client_error", course=course,
                      sec=round(time.time() - t0, 2), http=0,
                      err=f"{type(e).__name__}: {e}", n=0, reasoning=0,
                      detail="", ttfb=ttfb)
    sec = round(time.time() - t0, 2)

    if stream:
        text, reasoning, done = "", 0, False
        for line in data.split("\n"):
            line = line.strip()
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                done = True
                continue
            try:
                d = json.loads(payload)
                delta = d["choices"][0]["delta"]
            except Exception:
                continue
            if "content" in delta:
                text += delta["content"]
            if "reasoning_content" in delta:
                reasoning += len(delta["reasoning_content"])
        ok = done and not P.is_bad_answer(text, question)
        return Result(ok=ok, kind="stream_ok" if ok else "stream_bad",
                      course=course, sec=sec, http=code, err="", n=len(text),
                      reasoning=reasoning, detail=text[:120])

    try:
        j = json.loads(data)
    except Exception:
        return Result(ok=False, kind="bad_json", course=course, sec=sec,
                      http=code, err=data[:200], n=0, reasoning=0, detail="")
    if "error" in j:
        return Result(ok=False, kind="gateway_error", course=course, sec=sec,
                      http=code, err=str(j["error"].get("message"))[:200],
                      n=0, reasoning=0, detail="")
    msg = j["choices"][0]["message"]
    text = msg.get("content", "")
    reasoning = len(msg.get("reasoning_content", "") or "")
    bad = P.is_bad_answer(text, question)
    return Result(ok=not bad, kind="ok" if not bad else "judge_bad",
                  course=course, sec=sec, http=code, err="", n=len(text),
                  reasoning=reasoning, detail=text[:120])


# ── 直连上游（绕过网关）────────────────────────────────────────────────
def hit_upstream(gw, course: str, question: str, timeout: int,
                 raw: bool = False) -> Result:
    """直连上游。

    ⚠️ **gw 必须是所有线程共享的同一个实例**（2026-11-30 修）：
       每个请求各建一个 Gateway ⇒ 每个都要重查课程列表 + 重取 mapUid + 重取
       加密密钥包 ⇒ **装置自己放大了耗时** ⇒ 会把「上游慢」误判成「更慢」。

    ⭐⭐ **重试策略必须和被对照的那条路对齐**（2026-12-01 补测发现）：
       网关路径 `Gateway.ask` → `_ask_map` **带一次重试**（坏答案/异常都重试）；
       而这里的旧写法直接调 `gw.mapc.chat()` ⇒ **不带重试**
       ⇒ 裸调用会把「上游单次随机挂起」直接记成失败，
         而网关会重试一次并成功 ⇒ **两组根本不是同一份工作**
         ⇒ 对比出来的是「网关多一层重试」，不是「网关更稳」。
       ⇒ 默认走 `gw.ask()`（**与网关同一条代码路径，只差 HTTP**）；
         `--direct-raw` 才用旧的裸调用（保留可复现 2026-11-30 那份数据）。
    """
    t0 = time.time()
    try:
        if raw:
            target = gw.resolve(course)
            if target.get("kind") == "mapCourse":
                answer, _r, _ev = gw.mapc.chat(target["mapUid"], target["scMapUid"],
                                               question)
                reasoning = 0
            else:
                answer, reasoning = gw.ask(course, question)
        else:
            # ⭐ 与网关**同一条代码路径**（含重试），只差中间那层 HTTP
            answer, reasoning = gw.ask(course, question)
            reasoning = len(reasoning or "")
        sec = round(time.time() - t0, 2)
        bad = P.is_bad_answer(answer, question)
        return Result(ok=not bad, kind="ok" if not bad else "judge_bad",
                      course=course, sec=sec, http=200, err="", n=len(answer),
                      reasoning=len(reasoning or ""), detail=answer[:120])
    except Exception as e:  # noqa: BLE001
        return Result(ok=False, kind="upstream_error", course=course,
                      sec=round(time.time() - t0, 2), http=0,
                      err=f"{type(e).__name__}: {e}"[:200], n=0, reasoning=0,
                      detail="")


def run_level(cfg, url: str, conc: int, cases, timeout: int, direct: bool,
              stream: bool, gw=None, raw: bool = False) -> dict:
    """跑一级并发阶梯。"""
    jobs = []
    for i in range(conc):
        course, q = cases[i % len(cases)]
        jobs.append((course, q))

    results: list[Result] = []
    lock = threading.Lock()

    def one(course, q):
        if direct:
            r = hit_upstream(gw, course, q, timeout, raw=raw)
        else:
            r = hit_gateway(url, course, q, timeout, stream)
        with lock:
            results.append(r)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(lambda a: one(*a), jobs))
    wall = round(time.time() - t0, 2)

    ok = [r for r in results if r.ok]
    secs = [r.sec for r in results]
    ttfbs = [r.ttfb for r in results if r.ttfb is not None]
    errs: dict[str, int] = {}
    for r in results:
        if not r.ok:
            key = r.err[:80] if r.err else r.kind
            errs[key] = errs.get(key, 0) + 1
    kinds: dict[str, int] = {}
    for r in results:
        kinds[r.kind] = kinds.get(r.kind, 0) + 1

    return {
        "concurrency": conc, "n": conc, "wall_sec": wall,
        "ok": len(ok), "fail": conc - len(ok),
        "success_rate": round(len(ok) / max(1, conc), 3),
        "p50": round(percentile(secs, 0.5), 2),
        "p95": round(percentile(secs, 0.95), 2),
        "max": round(max(secs), 2) if secs else None,
        "min": round(min(secs), 2) if secs else None,
        "ttfb_p50": round(percentile(ttfbs, 0.5), 2) if ttfbs else None,
        "ttfb_max": round(max(ttfbs), 2) if ttfbs else None,
        "mean_answer_len": round(statistics.mean([r.n for r in ok]), 1) if ok else 0,
        "mean_reasoning_len": round(statistics.mean([r.reasoning for r in ok]), 1) if ok else 0,
        "kinds": kinds, "errors": errs,
        "samples": [{"course": r.course, "sec": r.sec, "ttfb": r.ttfb, "ok": r.ok,
                     "kind": r.kind, "n": r.n, "reasoning": r.reasoning,
                     "err": r.err, "detail": r.detail} for r in results],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="polymas 并发基准")
    ap.add_argument("--concurrency", default="1,4,8",
                    help="并发阶梯，逗号分隔")
    ap.add_argument("--mode", default="agent", choices=["agent", "map", "both"])
    ap.add_argument("--direct", action="store_true",
                    help="直连上游（绕过网关）⇒ 量上游能力")
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--gap", type=float, default=10.0,
                    help="阶梯之间的间隔秒数（别把上游打限流）")
    ap.add_argument("--stream", action="store_true", help="用流式模式")
    ap.add_argument("--direct-raw", action="store_true",
                    help="直连时用**裸调用**（mapc.chat，不带重试）⇒ 复现 2026-11-30 那份数据；"
                         "默认走 gw.ask（与网关同一条代码路径，含重试）⇒ 对照才公平")
    ap.add_argument("--only-course", default="",
                    help="⭐ 只跑这一门课（如 '程序设计基础'）。"
                         "默认 MAP_CASES 是两门课轮换 ⇒ 混着测；"
                         "要单门课的结论就必须显式指定。")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    levels = [int(x) for x in args.concurrency.split(",") if x.strip()]

    cfg = P.Config()
    src = cfg.load_credentials()
    print(f"凭证来源：{src}")
    print(f"模式：{'直连上游' if args.direct else '经网关'}  "
          f"stream={args.stream}  timeout={args.timeout}s")
    if args.only_course:
        print(f"限定课程：{args.only_course}")
    if args.direct:
        print(f"直连方式：{'裸调用 mapc.chat（无重试）' if args.direct_raw else 'gw.ask（与网关同路径，含重试）'}")
    print()

    report = {"mode": "direct" if args.direct else "gateway",
              "stream": args.stream, "cred_source": src,
              "only_course": args.only_course, "direct_raw": args.direct_raw,
              "levels": []}

    # ⚠️ 直连模式：**所有线程共享一个 Gateway**（否则每个请求都重查课程列表/
    #    重取 mapUid ⇒ 装置自己放大耗时）
    shared_gw = P.Gateway(cfg) if args.direct else None

    for i, conc in enumerate(levels):
        modes = []
        if args.mode in ("agent", "both"):
            modes.append(("agent", AGENT_CASES))
        if args.mode in ("map", "both"):
            modes.append(("map", MAP_CASES))
        for mname, cases in modes:
            # ⭐ --only-course：只留这一门课（默认 MAP_CASES 两门轮换 ⇒ 结论会被混着）
            if args.only_course:
                sel = [c for c in cases if args.only_course in c[0]]
                if not sel:
                    print(f"—— 并发 {conc} × {mname} ——  "
                          f"跳过：没有匹配 '{args.only_course}' 的用例")
                    continue
                cases = sel
            print(f"—— 并发 {conc} × {mname} ——")
            lvl = run_level(cfg, args.url, conc, cases, args.timeout,
                            args.direct, args.stream, gw=shared_gw,
                            raw=args.direct_raw)
            lvl["group"] = mname
            report["levels"].append(lvl)
            print(f"  成功率 {lvl['ok']}/{lvl['n']} ({lvl['success_rate']:.0%})  "
                  f"墙钟 {lvl['wall_sec']}s  "
                  f"p50={lvl['p50']}s p95={lvl['p95']}s max={lvl['max']}s"
                  + (f"  首字节 p50={lvl['ttfb_p50']}s max={lvl['ttfb_max']}s"
                     if lvl.get("ttfb_p50") is not None else ""))
            print(f"  答案均长 {lvl['mean_answer_len']}  "
                  f"思考均长 {lvl['mean_reasoning_len']}  "
                  f"形态 {lvl['kinds']}")
            if lvl["errors"]:
                print(f"  ❌ 错误：{lvl['errors']}")
            for s in lvl["samples"][:3]:
                print(f"     · {s['course']:<12} {s['sec']:>6}s ok={s['ok']} "
                      f"{s['kind']} n={s['n']} {s['err'][:60]}")
            print()
            time.sleep(args.gap)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"报告已写：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
