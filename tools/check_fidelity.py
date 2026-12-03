#!/usr/bin/env python3
"""**网关层保真度检查**（题目无关）：网关有没有把上游的产物**原样**送到客户端。

⭐ 两层证据：
  ① **决定性**（逐字节）：让网关把**上游原文**落盘（`POLYMAS_TRACE_DIR`），
     再拿「网关返回」和「同一次上游响应的原文」逐字节比
     ⇒ 截断/改写/加壳都躲不掉。
  ② **统计性**（对照实验）：同一个 prompt 直连上游两次 ⇒ 量出上游自身的波动幅度，
     再看「网关 vs 另一次直连」的偏差是否落在波动幅度内。
     ⚠️ 必要但不充分：上游 LLM 同一个 prompt 两次调用能差 40%+（实测 jaccard 0.15~0.53）。

检查项（全部与题目无关）
  1  非流式：网关返回 == 上游原文（逐字节）
  2  流式：拼接后的 delta == 上游原文（逐字节）
  3  思考过程：reasoning_content == 上游 reasoning 原文（逐字节）
  4  网关偏差不超出上游波动（对照实验）
  5  错误如实上报：课程不存在时**报错**，不伪造答案

用法：
    python3 tools/check_fidelity.py            # 自己起一个带 trace 的网关
    python3 tools/check_fidelity.py --url http://127.0.0.1:8402 --trace-dir /tmp/x  # 用现成的
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROBE_Q = ("用两段话讲清楚傅里叶变换是什么、它解决什么问题；"
           "第二段给一个信号处理的实际例子。")


def _endpoint(url: str) -> str:
    base = url.rstrip("/")
    return base if base.endswith("/v1/chat/completions") else base + "/v1/chat/completions"


def http_chat(url: str, model_field: str, question: str, stream: bool = False) -> dict:
    payload = {"model": model_field,
               "messages": [{"role": "user", "content": question}],
               "stream": stream}
    data = json.dumps(payload).encode()
    req = urllib.request.Request(_endpoint(url), data=data,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    if not stream:
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                body, status = r.read().decode("utf-8", "replace"), r.status
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read().decode("utf-8", "replace")
        except Exception as e:
            return {"ok": False, "status": 0, "error": f"{type(e).__name__}: {e}"}
        try:
            j = json.loads(body)
        except Exception:
            return {"ok": False, "status": status, "error": body[:300]}
        msg = (j.get("choices") or [{}])[0].get("message") or {}
        return {"ok": status == 200, "status": status,
                "answer": msg.get("content") or "",
                "reasoning": msg.get("reasoning_content") or "",
                "seconds": round(time.time() - t0, 1), "raw": j}

    content, reasoning = [], []
    first = None
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            buf = ""
            for raw in r:
                buf += raw.decode("utf-8", "replace")
                while "\n\n" in buf:
                    line, buf = buf.split("\n\n", 1)
                    if not line.startswith("data:"):
                        continue
                    s = line[5:].strip()
                    if not s or s == "[DONE]":
                        continue
                    try:
                        ev = json.loads(s)
                    except Exception:
                        continue
                    d = (ev.get("choices") or [{}])[0].get("delta") or {}
                    if d.get("content"):
                        if first is None:
                            first = time.time()
                        content.append(d["content"])
                    if d.get("reasoning_content"):
                        reasoning.append(d["reasoning_content"])
    except Exception as e:
        return {"ok": False, "status": 0, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "status": 200, "answer": "".join(content),
            "reasoning": "".join(reasoning),
            "ttft": round(first - t0, 2) if first else None,
            "seconds": round(time.time() - t0, 1)}


def _sim(a: str, b: str) -> dict:
    ta, tb = a.strip(), b.strip()
    wa, wb = set(ta.split()), set(tb.split())
    return {"exact": ta == tb, "len_a": len(ta), "len_b": len(tb),
            "len_ratio": round(min(len(ta), len(tb)) / max(1, max(len(ta), len(tb))), 4),
            "jaccard": round(len(wa & wb) / max(1, len(wa | wb)), 4)}


def read_trace(trace_dir: str) -> list[dict]:
    p = os.path.join(trace_dir, "upstream.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    return out


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def spawn_gateway(trace_dir: str, port: int) -> subprocess.Popen:
    env = dict(os.environ)
    env["POLYMAS_ADDR"] = f"127.0.0.1:{port}"
    env["POLYMAS_TRACE_DIR"] = trace_dir
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return subprocess.Popen([sys.executable, "-u", os.path.join(root, "polymas_openai.py")],
                            cwd=root, env=env,
                            stdout=open(os.path.join(trace_dir, "gw.log"), "w"),
                            stderr=subprocess.STDOUT)


def wait_health(url: str, timeout: float = 40) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="", help="用现成网关（配合 --trace-dir）；不给就自己起")
    ap.add_argument("--trace-dir", default="")
    ap.add_argument("--course", default="网络空间安全导论")
    ap.add_argument("--model", default="", help="上游模型码，空=默认")
    ap.add_argument("--question", default=PROBE_Q)
    ap.add_argument("--out", default="/tmp/pm/artifact/fidelity.json")
    args = ap.parse_args()
    from live_guard import require_live  # noqa: E402
    require_live(getattr(args, "url", ""), "check_fidelity.py")

    proc = None
    tmp = None
    if args.url and args.trace_dir:
        url, trace_dir = args.url, args.trace_dir
    else:
        tmp = tempfile.mkdtemp(prefix="pm-trace-")
        trace_dir = args.trace_dir or os.path.join(tmp, "trace")
        os.makedirs(trace_dir, exist_ok=True)
        port = _free_port()
        url = f"http://127.0.0.1:{port}"
        print(f"[fidelity] 起一个带 trace 的网关：{url}（trace={trace_dir}）", flush=True)
        proc = spawn_gateway(trace_dir, port)
        if not wait_health(url):
            print("❌ 网关没起来；网关日志：")
            log_path = os.path.join(trace_dir, "gw.log")
            if os.path.exists(log_path):
                print(open(log_path, encoding="utf-8", errors="replace").read()[-2000:])
            else:
                print("（没有 gw.log）")
            if proc:
                proc.terminate()
            return 2

    model_field = f"polymas/{args.course}"
    if args.model:
        model_field += f"/{args.model}"

    try:
        # ── ① 非流式：逐字节 ───────────────────────────────────
        print("[fidelity] 非流式请求…", flush=True)
        before = len(read_trace(trace_dir))
        g1 = http_chat(url, model_field, args.question, stream=False)
        time.sleep(0.5)
        tr = read_trace(trace_dir)[before:]
        up1 = next((t for t in reversed(tr) if t.get("kind") == "answer"), None)

        # ── ② 流式：逐字节 ─────────────────────────────────────
        print("[fidelity] 流式请求…", flush=True)
        before = len(read_trace(trace_dir))
        g2 = http_chat(url, model_field, args.question, stream=True)
        time.sleep(0.5)
        tr2 = read_trace(trace_dir)[before:]
        up2 = next((t for t in reversed(tr2) if t.get("kind") == "answer"), None)

        # ── ③ 错误路径 ─────────────────────────────────────────
        print("[fidelity] 错误路径（不存在的课程）…", flush=True)
        bad = http_chat(url, "polymas/这门课不存在XYZ", args.question, stream=False)

        # ── ④ 对照实验：上游自身波动 ────────────────────────────
        print("[fidelity] 对照组：直连上游 ×2…", flush=True)
        import polymas_openai as pm
        cfg = pm.Config()
        src = cfg.load_credentials()
        cfg.validate()
        gw = pm.Gateway(cfg)
        up_model = args.model or pm.DEFAULT_MODEL
        d1, _ = gw.ask(args.course, args.question, up_model)
        d2, _ = gw.ask(args.course, args.question, up_model)
        ctrl = _sim(d1, d2)

        res: dict = {"url": url, "trace_dir": trace_dir, "cred_source": src,
                     "model_field": model_field, "question": args.question}
        res["control_direct_vs_direct"] = ctrl
        res["nonstream"] = {
            "gateway_len": len(g1.get("answer") or ""),
            "upstream_len": (up1 or {}).get("len"),
            "byte_identical": bool(up1) and (g1.get("answer") == up1.get("text")),
            "gw_first80": (g1.get("answer") or "")[:80],
            "up_first80": ((up1 or {}).get("text") or "")[:80],
        }
        res["stream"] = {
            "gateway_len": len(g2.get("answer") or ""),
            "upstream_len": (up2 or {}).get("len"),
            "byte_identical": bool(up2) and (g2.get("answer") == up2.get("text")),
            "ttft": g2.get("ttft"),
        }
        res["reasoning"] = {
            "gw_nonstream_chars": len(g1.get("reasoning") or ""),
            "upstream_nonstream_chars": len((up1 or {}).get("reasoning") or ""),
            "gw_stream_chars": len(g2.get("reasoning") or ""),
            "upstream_stream_chars": len((up2 or {}).get("reasoning") or ""),
            "nonstream_identical": bool(up1) and (g1.get("reasoning") or "") == ((up1 or {}).get("reasoning") or ""),
            "stream_identical": bool(up2) and (g2.get("reasoning") or "") == ((up2 or {}).get("reasoning") or ""),
        }
        res["error_path"] = {
            "status": bad.get("status"),
            "has_choices": bool((bad.get("raw") or {}).get("choices")),
            "answer_chars": len(bad.get("answer") or ""),
            "passed": (not bad.get("ok")) and not (bad.get("raw") or {}).get("choices")
                      and not (bad.get("answer") or "").strip(),
        }

        env = max(1.0 - ctrl["jaccard"], 0.02)
        gw_dev = 1.0 - _sim(g1.get("answer", ""), d1).get("jaccard", 0)
        checks = [
            {"id": "非流式：网关返回 == 上游原文（逐字节）",
             "pass": res["nonstream"]["byte_identical"],
             "detail": f"网关 {res['nonstream']['gateway_len']} 字符 / 上游 "
                       f"{res['nonstream']['upstream_len']} 字符"},
            {"id": "流式：拼接结果 == 上游原文（逐字节）",
             "pass": res["stream"]["byte_identical"],
             "detail": f"网关 {res['stream']['gateway_len']} 字符 / 上游 "
                       f"{res['stream']['upstream_len']} 字符，TTFT={res['stream']['ttft']}s"},
            {"id": "思考过程逐字节透传（非流式）",
             "pass": res["reasoning"]["nonstream_identical"],
             "detail": f"网关 {res['reasoning']['gw_nonstream_chars']} 字 / 上游 "
                       f"{res['reasoning']['upstream_nonstream_chars']} 字"},
            {"id": "思考过程逐字节透传（流式）",
             "pass": res["reasoning"]["stream_identical"],
             "detail": f"网关 {res['reasoning']['gw_stream_chars']} 字 / 上游 "
                       f"{res['reasoning']['upstream_stream_chars']} 字"},
            {"id": "对照组：上游自身波动（基线）",
             "pass": True,
             "detail": f"两次直连 jaccard={ctrl['jaccard']} ⇒ 波动幅度≈{round(env, 4)}"},
            {"id": "网关偏差不超出上游波动",
             "pass": gw_dev <= env * 1.35 + 0.02,
             "detail": f"网关-直连偏差={round(gw_dev, 4)} 对照幅度={round(env, 4)}"},
            {"id": "错误如实上报（不伪造答案）",
             "pass": res["error_path"]["passed"],
             "detail": f"状态码={res['error_path']['status']} "
                       f"choices={res['error_path']['has_choices']} "
                       f"正文长度={res['error_path']['answer_chars']}"},
        ]
        res["checks"] = checks
        res["passed"] = sum(1 for c in checks if c["pass"])
        res["total"] = len(checks)

        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)

        print("\n=== 网关层保真度（决定性：逐字节）===")
        for c in checks:
            print(f"  {'✅' if c['pass'] else '❌'} {c['id']}  {c['detail']}")
        print(f"\n{res['passed']}/{res['total']} 通过 ⇒ {args.out}")
        return 0 if res["passed"] == res["total"] else 1
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except Exception:
                proc.kill()
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
