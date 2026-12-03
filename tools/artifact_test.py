#!/usr/bin/env python3
"""**通用**产物跑分器：题目无关。

  网关层判据  = `tools/grade_artifact.py`（题目无关，主分）
  题目层判据  = 任务表里 `rubric` 指定的模块（鹈鹕题 = `tools/rubric_pelican.py`）

⭐ 加一道新题只要往 TASKS 里加一条：
    {"id": "todo-cli", "kind": "html", "rubric": None, "prompt": "..."}
   —— rubric=None ⇒ 只跑网关层判据（上游自由发挥，题目自己定）。

用法：
    python3 tools/artifact_test.py --url http://127.0.0.1:8402 --out /tmp/pm/artifact/run1
    python3 tools/artifact_test.py --matrix full --stream-check
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from grade_artifact import extract_code, gateway_criteria, summarize   # noqa: E402
from render_probe import analyse, render_probe                          # noqa: E402
import rubric_pelican                                                  # noqa: E402

RUBRICS = {"pelican": rubric_pelican.pelican_criteria}

# ────────────────────────────── 任务表（可插拔）──────────────────────────────
TASKS: list[dict] = [
    {
        "id": "svg",
        "kind": "svg",
        "rubric": "pelican",
        "prompt": "Generate an SVG of a pelican riding a bicycle. "
                  "Output only the SVG source code inside a single ```svg code block.",
    },
    {
        "id": "html2d",
        "kind": "html",
        "rubric": "pelican",
        "prompt": "Create a single self-contained HTML file containing an inline SVG 2D animation "
                  "of a pelican riding a bicycle. The wheels must rotate, the pedals and the "
                  "pelican's legs must move in sync with the wheels, and the background must "
                  "scroll to convey forward motion. "
                  "Output only the complete HTML source inside a single ```html code block.",
    },
    {
        "id": "threejs",
        "kind": "html",
        "rubric": "pelican",
        "prompt": "Create a single self-contained HTML file that uses Three.js (loaded from a CDN) "
                  "to build a fully procedural 3D interactive scene of a pelican riding a bicycle: "
                  "a bike with rotating wheels, coordinated pedaling legs, and an interactive "
                  "orbit camera. No external assets other than the Three.js CDN. "
                  "Output only the complete HTML source inside a single ```html code block.",
    },
]

# 跑分矩阵：课程 × 上游模型（同一个网关，不同「后端」）
CASES: list[dict] = [
    {"id": "map", "course": "程序设计基础", "model": "",
     "label": "图谱课·程序设计基础", "platform": "mapCourse"},
    {"id": "agent", "course": "网络空间安全导论", "model": "",
     "label": "课代表·网络空间安全导论", "platform": "hikeAiCourse"},
    {"id": "agent-qwen", "course": "网络空间安全导论", "model": "qwen3.8-max",
     "label": "课代表·网络安全·qwen3.8-max", "platform": "hikeAiCourse"},
    {"id": "agent-glm", "course": "网络空间安全导论", "model": "glm-5.3",
     "label": "课代表·网络安全·glm-5.3", "platform": "hikeAiCourse"},
]

MATRICES = {
    "smoke": ["agent"],
    "full": ["map", "agent", "agent-qwen", "agent-glm"],
}


def _endpoint(url: str) -> str:
    base = url.rstrip("/")
    return base if base.endswith("/v1/chat/completions") else base + "/v1/chat/completions"


def _post(url: str, payload: dict, timeout: float = 900.0) -> tuple[int, str]:
    """⚠️ 客户端超时要**大于**网关自己的超时（网关 kg_timeout 默认 600s）
       ⇒ 否则客户端先放弃 ⇒ 看到的是「连接被切断」而不是网关的结构化错误 JSON
       ⇒ 排查时完全看不出是谁超时（2026-12-01 实测踩到）。"""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(_endpoint(url), data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}"


def ask(url: str, model_field: str, prompt: str, stream: bool = False) -> dict:
    payload = {"model": model_field,
               "messages": [{"role": "user", "content": prompt}],
               "stream": stream}
    t0 = time.time()
    if not stream:
        status, body = _post(url, payload)
        dt = time.time() - t0
        try:
            j = json.loads(body)
        except Exception:
            return {"ok": False, "status": status, "error": body[:500], "seconds": dt}
        if status != 200 or not j.get("choices"):
            return {"ok": False, "status": status, "error": body[:500], "seconds": dt}
        msg = (j["choices"][0].get("message") or {})
        return {"ok": True, "status": status, "seconds": dt,
                "answer": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or ""}

    data = json.dumps(payload).encode()
    req = urllib.request.Request(_endpoint(url), data=data,
                                 headers={"Content-Type": "application/json"})
    content, reasoning = [], []
    t0 = time.time()
    first_token_at = None
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            buf = ""
            for raw in r:
                buf += raw.decode("utf-8", "replace")
                while "\n\n" in buf:
                    line, buf = buf.split("\n\n", 1)
                    if not line.startswith("data:"):
                        continue
                    payload_s = line[5:].strip()
                    if not payload_s or payload_s == "[DONE]":
                        continue
                    try:
                        ev = json.loads(payload_s)
                    except Exception:
                        continue
                    d = (ev.get("choices") or [{}])[0].get("delta") or {}
                    c, rsn = d.get("content"), d.get("reasoning_content")
                    if c:
                        if first_token_at is None:
                            first_token_at = time.time()
                        content.append(c)
                    if rsn:
                        reasoning.append(rsn)
    except Exception as e:
        return {"ok": False, "status": 0, "error": f"{type(e).__name__}: {e}",
                "seconds": time.time() - t0}
    return {"ok": True, "status": 200, "seconds": time.time() - t0,
            "answer": "".join(content), "reasoning": "".join(reasoning),
            "ttft": round((first_token_at - t0), 2) if first_token_at else None}


def run_case(url: str, case: dict, task: dict, outdir: str, stream: bool = False) -> dict:
    model_field = f"polymas/{case['course']}"
    if case["model"]:
        model_field += f"/{case['model']}"
    res = ask(url, model_field, task["prompt"], stream=stream)
    rec: dict = {
        "case": case["id"], "label": case["label"], "platform": case["platform"],
        "course": case["course"], "up_model": case["model"] or "(默认)",
        "task": task["id"], "kind": task["kind"], "rubric": task.get("rubric"),
        "model_field": model_field, "stream": stream,
        "ok": res.get("ok"), "seconds": round(res.get("seconds", 0), 1),
    }
    if not res.get("ok"):
        rec["error"] = res.get("error")
        return rec
    answer = res["answer"]
    code, nblocks, lang = extract_code(answer)
    rec["answer_chars"] = len(answer)
    rec["code_chars"] = len(code)
    rec["code_blocks"] = nblocks
    rec["code_lang"] = lang
    rec["reasoning_chars"] = len(res.get("reasoning") or "")
    rec["ttft"] = res.get("ttft")

    stem = f"{case['id']}__{task['id']}"
    # ⚠️ 流式对照必须写**不同的文件名**：
    #    同名 ⇒ 流式那一轮会把非流式的产物**覆盖掉**
    #    ⇒ 后面「流式产物 == 非流式产物」的比较变成**拿文件跟自己比** ⇒ 恒为真（判据形同虚设）。
    #    （2026-12-01 实测踩到：整列「产物一致」全是 ✅，其实是假的。）
    if stream:
        stem += ".stream"
    ext = "svg" if (task["kind"] == "svg" and "<svg" in code.lower()
                    and "<html" not in code.lower()) else "html"
    os.makedirs(outdir, exist_ok=True)
    art = os.path.join(outdir, stem + "." + ext)
    with open(art, "w", encoding="utf-8") as f:
        f.write(code)
    rec["artifact"] = art
    answer_file = os.path.join(outdir, stem + ".answer.md")
    with open(answer_file, "w", encoding="utf-8") as f:
        f.write(answer)
    rec["answer_file"] = answer_file
    return rec


def judge(rec: dict, outdir: str) -> dict:
    if not rec.get("artifact"):
        return rec
    probe = render_probe(rec["artifact"], shot_dir=os.path.join(outdir, "shots"))
    ana = analyse(probe)
    os.makedirs(os.path.join(outdir, "raw"), exist_ok=True)
    with open(os.path.join(outdir, "raw", rec["case"] + "__" + rec["task"] + ".json"),
              "w", encoding="utf-8") as f:
        json.dump({"probe": {k: v for k, v in probe.items() if k != "snapshots"},
                   "analysis": ana}, f, ensure_ascii=False, indent=2)
    code = open(rec["artifact"], encoding="utf-8").read()
    answer = open(rec["answer_file"], encoding="utf-8").read()
    gw = gateway_criteria(rec["kind"], code, answer, probe, ana)
    task_crit = []
    rubric = RUBRICS.get(rec.get("rubric") or "")
    if rubric:
        task_crit = rubric(rec["task"], code, probe, ana)
    rec["analysis"] = ana
    rec["gateway"] = {"criteria": gw, **summarize(gw)}
    rec["task_grade"] = {"criteria": task_crit, **summarize(task_crit)}
    rec["probe_error"] = probe.get("error")
    return rec


def md_report(rows: list[dict], outdir: str, stream_rows: list[dict]) -> str:
    L: list[str] = []
    L.append("# 产物跑分报告（网关层 / 题目层）\n")
    L.append(f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    L.append("> 网关层 = **网关的成绩**（题目无关：产物是否完整、可跑、忠实透传）\n"
             "> 题目层 = **上游模型的成绩**（这道题上画得好不好）\n")
    L.append("## 网关层（主分）\n")
    L.append("| 用例 | 题 | 耗时 | 通过 | 得分 | 失败项 |")
    L.append("|---|---|---|---|---|---|")
    for r in rows:
        g = r.get("gateway") or {}
        L.append(f"| {r['case']}/{r['task']} | {r['task']} | {r.get('seconds')}s | "
                 f"{g.get('passed')}/{g.get('total')} | {round((g.get('score') or 0)*100)}% | "
                 f"{'、'.join(g.get('failed') or []) or '—'} |")
    L.append("\n## 题目层（上游成绩）\n")
    L.append("| 用例 | 题 | 通过 | 得分 | 失败项 |")
    L.append("|---|---|---|---|---|")
    for r in rows:
        g = r.get("task_grade") or {}
        L.append(f"| {r['case']}/{r['task']} | {r['task']} | {g.get('passed')}/{g.get('total')} | "
                 f"{round((g.get('score') or 0)*100)}% | {'、'.join(g.get('failed') or []) or '—'} |")
    if stream_rows:
        L.append("\n## 流式对照\n")
        L.append("> ⚠️ 流式与非流式是**两次不同的上游调用** ⇒ 受上游随机性影响"
                 "（实测两次直连 jaccard 只有 0.15~0.53）⇒ 相似度只能当**统计信号**。\n"
                 "> 逐字节的决定性保证在 `tools/check_fidelity.py`"
                 "（网关把上游原文落盘后，对**同一次响应**比对）。\n")
        L.append("| 用例 | 题 | 流式耗时 | TTFT | 跨调用相似度 | 产物长度(流/非流) | 流式层得分 |")
        L.append("|---|---|---|---|---|---|---|")
        for r in stream_rows:
            g = r.get("gateway") or {}
            sim = r.get("cross_call_similarity")
            L.append(f"| {r['case']}/{r['task']} | {r['task']} | {r.get('seconds')}s | "
                     f"{r.get('ttft')}s | {sim if sim is not None else '—'} | "
                     f"{r.get('code_chars_stream', '-')}/{r.get('code_chars_nonstream', '-')} | "
                     f"{g.get('passed')}/{g.get('total')} |")
    L.append("\n## 明细\n")
    for r in rows:
        L.append(f"### {r['case']} / {r['task']}  ({r.get('seconds')}s, "
                 f"{r.get('code_chars')} 字符产物, 思考 {r.get('reasoning_chars')} 字)\n")
        if not r.get("ok"):
            L.append(f"- ❌ 请求失败：{r.get('error')}\n")
            continue
        ana = r.get("analysis") or {}
        L.append(f"- 渲染：JS 错误 {len(ana.get('js_errors') or [])}，"
                 f"网络错误 {len(ana.get('net_errors') or [])}，"
                 f"主体像素占比 {(ana.get('image') or {}).get('content_ratio')}，"
                 f"运动证据 {ana.get('motion_evidence')}")
        for tier, key in (("网关层", "gateway"), ("题目层", "task_grade")):
            L.append(f"\n**{tier}**\n")
            for c in (r.get(key) or {}).get("criteria", []):
                mark = "✅" if c["pass"] else ("➖" if not c.get("applicable", True) else "❌")
                L.append(f"- {mark} `{c['id']}` ({c['basis']}) {c['detail']}")
        L.append("")
    text = "\n".join(L)
    with open(os.path.join(outdir, "报告.md"), "w", encoding="utf-8") as f:
        f.write(text)
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8402")
    ap.add_argument("--out", default="/tmp/pm/artifact/run")
    ap.add_argument("--matrix", default="full", choices=sorted(MATRICES))
    ap.add_argument("--tasks", default="svg,html2d,threejs")
    ap.add_argument("--cases", default="", help="只跑这些用例（逗号分隔），空=按 --matrix")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--stream-check", action="store_true",
                    help="额外用流式跑一遍，比对流式/非流式产物是否一致")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "artifact_test.py")

    outdir = os.path.abspath(args.out)
    os.makedirs(os.path.join(outdir, "raw"), exist_ok=True)
    cases = [c for c in CASES if c["id"] in MATRICES[args.matrix]]
    if args.cases:
        want = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in want]
    tasks = [t for t in TASKS if t["id"] in args.tasks.split(",")]
    print(f"[artifact] {len(cases)} 用例 × {len(tasks)} 题 ⇒ {len(cases)*len(tasks)} 次真实请求",
          flush=True)

    jobs = [(c, t) for c in cases for t in tasks]
    rows: list[dict] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.parallel)) as ex:
        futs = {ex.submit(run_case, args.url, c, t, outdir): (c, t) for c, t in jobs}
        for fut in cf.as_completed(futs):
            c, t = futs[fut]
            try:
                rec = fut.result()
            except Exception as e:
                rec = {"case": c["id"], "task": t["id"], "ok": False,
                       "error": f"{type(e).__name__}: {e}", "seconds": 0}
            rows.append(rec)
            print(f"  [{rec['case']}/{rec['task']}] ok={rec.get('ok')} "
                  f"{rec.get('seconds')}s {rec.get('error','')}", flush=True)

    order = {t["id"]: i for i, t in enumerate(tasks)}
    rows.sort(key=lambda r: (r["case"], order.get(r["task"], 9)))

    print("[artifact] 浏览器实测渲染…", flush=True)
    for rec in rows:
        judge(rec, outdir)
        g = rec.get("gateway") or {}
        t = rec.get("task_grade") or {}
        print(f"  [{rec['case']}/{rec['task']}] 网关层 {g.get('passed')}/{g.get('total')} "
              f"题目层 {t.get('passed')}/{t.get('total')} 失败={g.get('failed')}", flush=True)

    stream_rows: list[dict] = []
    if args.stream_check:
        print("[artifact] 流式对照跑…", flush=True)
        with cf.ThreadPoolExecutor(max_workers=max(1, args.parallel)) as ex:
            futs = {ex.submit(run_case, args.url, c, t, outdir, True): (c, t)
                    for c, t in jobs}
            for fut in cf.as_completed(futs):
                c, t = futs[fut]
                try:
                    rec = fut.result()
                except Exception as e:
                    rec = {"case": c["id"], "task": t["id"], "ok": False, "error": str(e)}
                stream_rows.append(rec)
                print(f"  [stream {rec['case']}/{rec['task']}] ok={rec.get('ok')} "
                      f"{rec.get('seconds')}s ttft={rec.get('ttft')}", flush=True)
        # 流式产物 vs 非流式产物？
        # ⚠️ 这是**两次不同的上游调用** ⇒ 受上游随机性影响（实测 jaccard 只有 0.15~0.53）
        #    ⇒ 只能当**统计信号**报，不能当布尔判据（否则会把上游波动记成网关的锅）。
        #    决定性的逐字节保证在 tools/check_fidelity.py（网关 trace 上游原文后同响应比对）。
        base = {(r["case"], r["task"]): r for r in rows}
        for r in stream_rows:
            b = base.get((r["case"], r["task"]))
            if not b or not r.get("ok") or not b.get("ok"):
                r["same_as_nonstream"] = None
                r["cross_call_similarity"] = None
                continue
            rc = open(r["artifact"], encoding="utf-8").read()
            bc = open(b["artifact"], encoding="utf-8").read()
            r["same_as_nonstream"] = (rc == bc)
            r["code_chars_stream"] = len(rc)
            r["code_chars_nonstream"] = len(bc)
            wa, wb = set(rc.split()), set(bc.split())
            r["cross_call_similarity"] = round(len(wa & wb) / max(1, len(wa | wb)), 4)
            judge(r, outdir)
        stream_rows.sort(key=lambda r: (r["case"], order.get(r["task"], 9)))

    all_rows = rows + stream_rows
    with open(os.path.join(outdir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(all_rows, f, ensure_ascii=False, indent=2)
    md = md_report(rows, outdir, stream_rows)
    print("\n" + md, flush=True)
    print(f"[artifact] 报告与产物：{outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
