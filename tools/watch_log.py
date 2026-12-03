#!/usr/bin/env python3
"""watch_log.py —— **网关实时请求日志**（排版好的）。

⭐ 为什么不用直接 tail 原始 JSONL：原始行太长（20+ 字段）⇒ 眼睛找不到重点。
   这里按「什么时候 / 选了哪个模型 / 多大的上下文 / 慢在哪 / 成没成」排好。

用法：
    python3 tools/watch_log.py                 # 实时跟踪（默认）
    python3 tools/watch_log.py --once          # 只看当前已有的
    python3 tools/watch_log.py --errors        # 只看失败/超时的
    python3 tools/watch_log.py --follow        # 实时（显式写出来）
"""
from __future__ import annotations

import argparse
import json
import os
import time

DEFAULT_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl")

BUCKET_EDGES = (10_000, 60_000, 150_000)


def bucket(n: int) -> str:
    if n < BUCKET_EDGES[0]:
        return "S  "
    if n < BUCKET_EDGES[1]:
        return "M  "
    if n < BUCKET_EDGES[2]:
        return "L  "
    return "XL "


def fmt_line(r: dict) -> str:
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    up = str(r.get("upstream") or "-")
    pc = int(r.get("prompt_chars") or 0)
    ms = int(r.get("ms") or 0)
    ok = int(r.get("ok") or 0)
    st = int(r.get("status") or 0)
    think = r.get("think_ms")
    gap = r.get("gap_ms")
    first = r.get("first_r_ms")
    stage = ""
    if think is not None or gap is not None:
        stage = " think %5.1fs gap %5.1fs" % (
            (think or 0) / 1000.0, (gap or 0) / 1000.0)
    elif first is not None:
        stage = " first %5.1fs" % (first / 1000.0)
    err = ("  ⛔ %s" % str(r.get("error"))[:80]) if r.get("error") else ""
    mark = "✓" if ok else "✗"
    return ("%s %s %-22s %s %6.1fs %s %s think/gap %s%s" % (
        t, mark, up, bucket(pc), ms / 1000.0, st,
        ("ok" if ok else "FAIL"),
        ("%s/%s" % (think, gap)) if think is not None else "-",
        err)).replace(" think/gap ", stage + " ")


IN_LOG = os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl")


def fmt_in_line(r: dict) -> str:
    """⇒ 入站请求体摘要（opencode 到底发了什么）。"""
    ts = float(r.get("ts") or 0)
    t = time.strftime("%H:%M:%S", time.localtime(ts)) if ts else "??:??:??"
    roles = [str(x) for x in (r.get("roles") or [])]
    seq = ",".join(x[:4] for x in roles[:8]) + ("…" if len(roles) > 8 else "")
    shapes = sorted(set(str(s) for s in (r.get("content_shapes") or [])))
    ignored = r.get("ignored_keys") or []
    names = r.get("tools_names") or []
    tn = ",".join(str(x)[:10] for x in names[:6]) + ("…" if len(names) > 6 else "")
    out = "%s | %s | agent=%s msgs=%s tools=%s body=%s字 roles=[%s] shapes=%s 没用=%s"
    return out % (t, str(r.get("model") or "-")[:30], r.get("agent"),
                   r.get("msgs_count"), r.get("tools_count"),
                   r.get("body_bytes"), seq, ",".join(shapes),
                   (",".join(ignored) if ignored else "无"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--once", action="store_true", help="不跟踪，只打印已有的")
    ap.add_argument("--errors", action="store_true", help="只看失败的")
    ap.add_argument("--follow", action="store_true", help="实时跟踪（默认行为）")
    ap.add_argument("--last", type=int, default=0, help="先打印最后 N 条")
    ap.add_argument("--in", dest="in_only", action="store_true",
                    help="看入站请求体摘要（opencode 给网关发了什么）")
    args = ap.parse_args()

    log_path = IN_LOG if args.in_only else args.log
    want_event = "incoming" if args.in_only else "request"
    fmt = fmt_in_line if args.in_only else fmt_line

    if not os.path.exists(log_path):
        print("日志还不存在：%s" % log_path)
        return 1

    def rows():
        try:
            with open(log_path, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except Exception:
                        continue
                    if r.get("event") != want_event:
                        continue
                    if args.errors and (int(r.get("ok") or 0) or 0):
                        continue
                    yield r
        except Exception:
            pass

    print("# %s   （Ctrl-C 退出）" % log_path, flush=True)
    if args.last:
        for r in list(rows())[-args.last:]:
            print(fmt(r), flush=True)
    if args.once:
        return 0
    # 实时：跟到文件末尾
    with open(log_path, encoding="utf-8") as f:
        f.seek(0, os.SEEK_END)
        pos = f.tell()
        while True:
            line = f.readline()
            if not line:
                time.sleep(0.4)
                # 文件可能被轮转（8MB）⇒ 重新定位
                try:
                    if os.path.getsize(log_path) < pos:
                        pos = 0
                        f.seek(0)
                except OSError:
                    pass
                continue
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get("event") != want_event:
                continue
            if args.errors and (int(r.get("ok") or 0) or 0):
                continue
            print(fmt(r), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
