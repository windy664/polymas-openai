#!/usr/bin/env python3
"""
bench_same_course.py —— **同一门课**的并发基准（多课程轮换那份是另一个问题）。

⭐ 为什么单独测：
   ① 多课程轮换时，每个请求落在不同课程 ⇒ 量的是「平台总并发」；
      单课并发量的是「**同一门课**能同时挂多少请求」—— 真实场景更常见。
   ② ⚠️ 更要紧的是**串台**：polymas 课代表的会话是按（用户, 课程, 学伴）维度的，
      同课并发有没有可能互相污染？⇒ 必须用**唯一标记**检出。

⭐ 串台检测（关键）：
   第 i 个请求的问题里带一个唯一 token（`MARK_{i}_END`），
   要求模型在回答最后一行原样输出它。
   ⇒ 若答案里出现**别人**的 token ⇒ 串台（判 FAIL，不算成功）。

用法：
  python3 tools/bench_same_course.py --course 网络安全 --concurrency 1,2,4,8
  python3 tools/bench_same_course.py --course 程序设计基础 --mode map --concurrency 1,2,4
  python3 tools/bench_same_course.py --direct --concurrency 1,4      # 直连上游对照
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_openai as P  # noqa: E402


def make_question(i: int) -> str:
    """第 i 个请求的唯一标记 —— 用于检出串台。"""
    return (f"请回答这个问题，并在回答的**最后一行**原样输出这一行标记（不要改）：\n"
            f"MARK_{i}_END\n\n"
            f"问题：{i} 的平方等于多少？请给出计算过程。")


def expected_marker(i: int) -> str:
    return f"MARK_{i}_END"


def check_cross_talk(text: str, i: int, total: int) -> tuple[bool, str]:
    """返回 (是否串台, 说明)。"""
    import re
    found = set(re.findall(r"MARK_(\d+)_END", text))
    mine = str(i)
    others = {f for f in found if f != mine}
    if others:
        return True, f"出现别人的标记 {sorted(others)}（我的是 {mine}）"
    if mine not in found:
        return False, f"没看到自己的标记（找到了 {sorted(found) or '无'}）"
    return False, "标记正确"


def run_level(cfg, course: str, conc: int, mode: str, direct: bool,
              timeout: int, stream: bool) -> dict:
    gw = P.Gateway(cfg)
    results: list[dict] = []
    lock = threading.Lock()

    def one(i: int):
        q = make_question(i)
        t0 = time.time()
        rec = {"i": i, "sec": 0.0, "ok": False, "crosstalk": False,
               "note": "", "answer_len": 0, "reasoning_len": 0}
        try:
            if direct:
                target = gw.resolve(course)
                if target.get("kind") == "mapCourse":
                    ans, _r, _e = gw.mapc.chat(target["mapUid"],
                                                target["scMapUid"], q)
                    rea = ""
                else:
                    ans, rea = gw.ask(course, q)
                    rea = rea or ""
            else:
                body = {"model": f"polymas/{course}",
                        "messages": [{"role": "user", "content": q}]}
                if stream:
                    body["stream"] = True
                import urllib.request
                req = urllib.request.Request(
                    f"http://{cfg.addr}/v1/chat/completions",
                    data=json.dumps(body, ensure_ascii=False).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                ans = rea = ""
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    if stream:
                        # ⚠️ 流式：逐行读 SSE
                        for line in resp:
                            line = line.decode("utf-8", "replace").strip()
                            if not line.startswith("data: "):
                                continue
                            payload = line[6:]
                            if payload == "[DONE]":
                                break
                            try:
                                d = json.loads(payload)
                                delta = d["choices"][0]["delta"]
                            except Exception:
                                continue
                            ans += delta.get("content") or ""
                            rea += delta.get("reasoning_content") or ""
                    else:
                        # ⚠️⚠️ **非流式是普通 JSON，没有 "data: " 前缀**
                        #    （2026-11-30 踩过：用 SSE 解析器读非流式 ⇒ 全被跳过
                        #      ⇒ 答案 0 字 ⇒ 差点误判成「同课并发串台/失败」）
                        j = json.loads(resp.read().decode("utf-8", "replace"))
                        msg = j["choices"][0]["message"]
                        ans = msg.get("content") or ""
                        rea = msg.get("reasoning_content") or ""
            rec["sec"] = round(time.time() - t0, 2)
            rec["answer_len"] = len(ans)
            rec["reasoning_len"] = len(rea)
            ct, note = check_cross_talk(ans, i, conc)
            rec["crosstalk"] = ct
            rec["note"] = note
            rec["ok"] = (not ct) and (not P.is_bad_answer(ans, q))
        except Exception as e:  # noqa: BLE001
            rec["sec"] = round(time.time() - t0, 2)
            rec["note"] = f"{type(e).__name__}: {e}"[:120]
        with lock:
            results.append(rec)

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(one, range(conc)))
    wall = round(time.time() - t0, 2)

    ok = [r for r in results if r["ok"]]
    ct = [r for r in results if r["crosstalk"]]
    secs = [r["sec"] for r in results]
    return {
        "course": course, "mode": mode, "concurrency": conc, "wall_sec": wall,
        "ok": len(ok), "fail": conc - len(ok), "crosstalk": len(ct),
        "success_rate": round(len(ok) / max(1, conc), 3),
        "p50": round(sorted(secs)[len(secs) // 2], 2) if secs else None,
        "max": round(max(secs), 2) if secs else None,
        "samples": sorted(results, key=lambda r: r["i"]),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="单课程并发基准")
    ap.add_argument("--course", default="网络安全")
    ap.add_argument("--concurrency", default="1,2,4,8")
    ap.add_argument("--mode", default="agent", choices=["agent", "map"])
    ap.add_argument("--direct", action="store_true", help="直连上游对照")
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--gap", type=float, default=8.0)
    ap.add_argument("--stream", action="store_true")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    cfg = P.Config()
    cfg.load_credentials()
    cfg.addr = args.url.replace("http://", "")

    levels = [int(x) for x in args.concurrency.split(",") if x.strip()]
    report = {"course": args.course, "mode": args.mode,
              "direct": args.direct, "levels": []}
    print(f"课程：{args.course}   模式：{'直连上游' if args.direct else '经网关'}   "
          f"并发阶梯：{levels}")
    print("（串台检测：每条请求带唯一标记 MARK_i_END，回答里出现别人的标记即判 FAIL）\n")

    for conc in levels:
        lvl = run_level(cfg, args.course, conc, args.mode, args.direct,
                        args.timeout, args.stream)
        report["levels"].append(lvl)
        flag = "✅" if lvl["ok"] == conc else ("⚠️" if lvl["crosstalk"] == 0 else "🔴")
        print(f"{flag} 并发 {conc:>3}: 成功 {lvl['ok']}/{conc}  "
              f"串台 {lvl['crosstalk']}  墙钟 {lvl['wall_sec']}s  "
              f"p50={lvl['p50']}s max={lvl['max']}s")
        for s in lvl["samples"]:
            mark = "🔴串台" if s["crosstalk"] else ("  ok  " if s["ok"] else " ❌失败")
            print(f"      #{s['i']:<3} {s['sec']:>7}s {mark} 答案{s['answer_len']:>4}字 "
                  f"思考{s['reasoning_len']:>5}  {s['note'][:60]}")
        print()
        time.sleep(args.gap)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"报告已写：{args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
