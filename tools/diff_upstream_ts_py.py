#!/usr/bin/env python3
"""tools/diff_upstream_ts_py.py —— 阶段 3a 的**请求构造对拍**（真实语料）。

输入：corpus/prompts/*.json 的 6 条真实语料（`want` 就是发给上游的 question）。
判据：TS 构造出的 **body 与 headers 逐字等于** Python 版构造的。

⭐ 三层：
   ① TS == Python（body / stream_url / stream_headers / stream_timeout /
      post_url / post_method / post_data / post_headers / post_timeout）
   ② **独立硬编码期望**（纪律①：判据不能和被测对象共表）——
      顶层键序 / metadata 键序 / configMsg 键序 / 上线 header 名序 /
      post_data == body / question == 语料 want，全部硬编码在判据里
   ③ 纪律②：生产四个状态文件 0 增长

⚠️ 全程离线：Python 子进程装了网络绊线（urlopen / subprocess / 所有触网入口立刻抛）；
   TS 侧只跑纯函数（不注入 transport）。**不打上游、不碰 8402、不读真实凭证**。

退出码：0 = 全绿；1 = 有不一致；3 = TS 侧缺席（SKIP，**不许当绿**）。
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
CORPUS = os.path.join(REPO, "corpus", "prompts")
TS_CLI = os.path.join(REPO, "src", "cli.ts")
TS_UPSTREAM_DIR = os.path.join(REPO, "src", "upstream")

CHAT_PATH = "/chatim/v1/robot/chat"
APP_CODE = "FAKE_APPCODE"
NOW = 1700000000
RAND_FULL = "12345678901234567890123456789012345678"

#: 两个变体：无游标 + 带 cleanTime/换模型（都跑一遍）
VARIANTS = (
    {"name": "plain", "model": "deepseek-v4.1-flash", "clean_time": ""},
    {"name": "cursor", "model": "Doubao-Seed-2.0-mini",
     "clean_time": "2026-12-05 10:00:00"},
)

# ── 独立硬编码期望（**不是**从被测模块取的）────────────────────────────────
EXPECTED_TOP_KEYS = ["appCode", "userNid", "question", "metadata", "msgId"]
EXPECTED_METADATA_KEYS = [
    "fromUserNid", "toUserNid", "optPlatform", "msgId", "msgKey", "msgTime",
    "traceId", "redirectVisual", "scenarioType", "model", "prompt", "webRetrieve",
    "configMsg", "metadata", "bizCode", "sourceOriginQuestion",
]
EXPECTED_CONFIGMSG_KEYS = ["webRetrieve", "useTools", "model", "bizCode",
                           "agentInstanceId", "useMcp", "useAgent", "mcpNidList"]
EXPECTED_INNER_KEYS = ["agentResults", "cleanDate", "originQuestion", "fileIds",
                       "sourceQuestion"]
EXPECTED_WIRE_HEADER_NAMES = ["Cookie", "Authorization", "Zhsuid", "Content-type",
                              "Accept", "Accept-language", "Origin", "Referer",
                              "Route", "User-agent"]
EXPECTED_RAW_HEADER_NAMES = ["Cookie", "Authorization", "Zhsuid", "Content-Type",
                             "accept", "Accept-Language", "Origin", "Referer",
                             "route", "User-Agent"]

#: 假凭证（**全部是占位符**，绝不读真实 cookie）
FAKE_ENV = {
    "POLYMAS_COOKIE": "FAKE_COOKIE_FOR_TEST=1; aic-zhs-u=FAKE_ZHSUID_IN_COOKIE; zhs-jt-cas=FAKE_CAS_IN_COOKIE; 中文=值",
    "POLYMAS_TOKEN": "FAKE_TOKEN_FOR_TEST",
    "POLYMAS_ZHSUID": "FAKE_ZHSUID",
    "POLYMAS_USER_NID": "FAKE_USER_NID",
    "POLYMAS_SCHOOL_ID": "FAKE_SCHOOL_ID",
    "POLYMAS_COOKIE_FILE": "/tmp/polymas-upstream-diff/cookies.json",
}

STATE_FILES = (
    os.path.expanduser("~/.local/share/polymas-openai/requests.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/requests_in.jsonl"),
    os.path.expanduser("~/.local/share/polymas-openai/speed.json"),
    os.path.expanduser("~/.local/share/polymas-openai/trace/upstream.jsonl"),
)


def state_sizes() -> dict:
    return {p: (os.path.getsize(p) if os.path.exists(p) else -1) for p in STATE_FILES}


def first_diff(a: str, b: str) -> str:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    lo = max(0, i - 60)
    return ("首个差异 @%d\n    PY: %r\n    XX: %r" % (i, a[lo:i + 60], b[lo:i + 60]))


# ── Python 子进程：跑真实的 _build_chat_body / _chat_events / _urllib_post ──
def py_side(out_path: str) -> int:
    import upstream_harness as H

    PO = H.import_gateway()
    H.install_tripwire(PO)

    idx = json.load(io.open(os.path.join(CORPUS, "index.json"), encoding="utf-8"))
    model = os.environ.get("UPSTREAM_SYNTH_MODEL") or ""
    clean_time = os.environ.get("UPSTREAM_SYNTH_CLEAN_TIME") or ""
    out = {}
    for it in idx["items"]:
        if not it.get("file"):
            continue
        rec = json.load(io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8"))
        case = {
            "kind": "body",
            "app_code": APP_CODE,
            "question": rec["want"],
            "model": model,
            "clean_time": clean_time,
            "now": NOW,
            "rand_full": RAND_FULL,
            "path": CHAT_PATH,
            "timeout": None,
        }
        try:
            out[it["id"]] = H.case_body(PO, case)
        except Exception as e:  # noqa: BLE001
            out[it["id"]] = {"_py_exc": "%s: %s" % (type(e).__name__, e)}
    io.open(out_path, "w", encoding="utf-8").write(json.dumps(out, ensure_ascii=False))
    return 0


def build_child_env(variant: dict) -> dict:
    child = {k: v for k, v in os.environ.items() if not k.startswith("POLYMAS_")}
    child.update(FAKE_ENV)
    child["UPSTREAM_SYNTH_APP_CODE"] = APP_CODE
    child["UPSTREAM_SYNTH_MODEL"] = variant["model"]
    child["UPSTREAM_SYNTH_CLEAN_TIME"] = variant["clean_time"]
    child["UPSTREAM_SYNTH_NOW"] = str(NOW)
    child["UPSTREAM_SYNTH_RAND_FULL"] = RAND_FULL
    return child


def main(argv: list) -> int:
    if argv and argv[0] == "--py-side":
        return py_side(argv[1])

    if not os.path.isdir(TS_UPSTREAM_DIR) or not os.path.isfile(TS_CLI):
        print("SKIP: TS 侧缺席（缺 src/upstream/ 或 src/cli.ts）—— **不许当绿**")
        return 3
    node = None
    try:
        subprocess.run(["node", "--version"], capture_output=True, check=True)
        node = "node"
    except Exception:
        node = None
    if node is None:
        print("SKIP: 找不到 node —— **不许当绿**")
        return 3

    idx = json.load(io.open(os.path.join(CORPUS, "index.json"), encoding="utf-8"))
    items = [it for it in idx["items"] if it.get("file")]
    print("真实语料 %d 条 × %d 个变体" % (len(items), len(VARIANTS)))

    before = state_sizes()
    work = "/tmp/polymas-upstream-diff"
    os.makedirs(work, exist_ok=True)

    total, bad, indep_bad, py_exc = 0, 0, 0, 0
    for variant in VARIANTS:
        env = build_child_env(variant)
        pyo = os.path.join(work, "py_%s.json" % variant["name"])
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--py-side", pyo],
                              capture_output=True, env=env, cwd=REPO)
        if proc.returncode != 0:
            print("✗ Python 子进程失败 exit=%d\n%s"
                  % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
            return 1
        py = json.loads(io.open(pyo, encoding="utf-8").read())

        proc = subprocess.run([node, TS_CLI, "--upstream-batch",
                               os.path.join(CORPUS, "index.json")],
                              capture_output=True, env=env, cwd=REPO)
        if proc.returncode != 0:
            print("✗ TS 侧运行失败 exit=%d\n%s"
                  % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:4000]))
            return 1
        ts = json.loads(proc.stdout.decode("utf-8"))

        for it in items:
            cid = it["id"]
            total += 1
            rec = json.load(io.open(os.path.join(CORPUS, it["file"]), encoding="utf-8"))
            pr, tr = py.get(cid), ts.get(cid)
            if pr is None or "_py_exc" in (pr or {}):
                py_exc += 1
                print("✗ Python 侧异常 %s/%s: %s" % (variant["name"], cid, (pr or {}).get("_py_exc")))
                continue
            if tr is None:
                bad += 1
                print("✗ TS 缺条目 %s/%s" % (variant["name"], cid))
                continue
            # ── ① TS == Python（逐字）──
            for key in ("body", "stream_url", "stream_headers", "stream_timeout",
                        "post_url", "post_method", "post_data", "post_headers",
                        "post_timeout"):
                if pr.get(key) != tr.get(key):
                    bad += 1
                    print("✗ TS≠PY %s/%s 字段 %s" % (variant["name"], cid, key))
                    print("   " + first_diff(json.dumps(pr.get(key), ensure_ascii=False),
                                            json.dumps(tr.get(key), ensure_ascii=False)))
            # ── ② 独立硬编码期望（不引用被测模块）──
            body = json.loads(pr["body"])
            checks = (
                (list(body.keys()) == EXPECTED_TOP_KEYS, "顶层键序"),
                (body["question"] == rec["want"], "question == 语料 want"),
                (body["appCode"] == APP_CODE, "appCode"),
                (list(body["metadata"].keys()) == EXPECTED_METADATA_KEYS, "metadata 键序"),
                (list(body["metadata"]["configMsg"].keys())
                 == EXPECTED_CONFIGMSG_KEYS + (["cleanTime"] if variant["clean_time"] else []),
                 "configMsg 键序"),
                (list(body["metadata"]["metadata"].keys()) == EXPECTED_INNER_KEYS,
                 "inner 键序"),
                ([k for k, _ in pr["post_headers"]] == EXPECTED_WIRE_HEADER_NAMES,
                 "上线 header 名序"),
                ([k for k, _ in pr["stream_headers"]] == EXPECTED_RAW_HEADER_NAMES,
                 "原始 header 名序"),
                (pr["post_data"] == pr["body"], "post_data == body"),
                (pr["stream_url"] == "https://cloudapi.polymas.com" + CHAT_PATH,
                 "stream_url"),
                (pr["post_method"] == "POST", "post_method"),
                (body["metadata"]["configMsg"].get("cleanTime", "") == variant["clean_time"],
                 "cleanTime"),
                (body["metadata"]["model"] == variant["model"], "model"),
            )
            for ok, label in checks:
                if not ok:
                    indep_bad += 1
                    print("✗ 独立期望不成立 %s/%s: %s" % (variant["name"], cid, label))
            else:
                print("✓ %s/%s  body %d 字  sha256=%s"
                      % (variant["name"], cid, len(pr["body"]),
                         __import__("hashlib").sha256(pr["body"].encode()).hexdigest()[:16]))

    after = state_sizes()
    grew = [(p, before[p], after[p]) for p in STATE_FILES if after[p] != before[p]]

    print()
    print("对拍 %d 条 | TS≠PY 字段 %d | 独立期望不符 %d | Python 异常 %d"
          % (total, bad, indep_bad, py_exc))
    if grew:
        print("✗ 生产状态文件被污染：")
        for p, b, a in grew:
            print("   %s  %d → %d 字节" % (p, b, a))
    else:
        print("✓ 生产状态文件 0 增长（%d 个文件）" % len(STATE_FILES))

    ok = (bad == 0 and indep_bad == 0 and py_exc == 0 and not grew)
    print("结果: %s" % ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
