#!/usr/bin/env python3
"""tools/test_upstream_breaker.py —— 上游熔断的离线自检（正负向对照）。

⭐ 判据依据（实测 2026-12-02 12:48~13:00）：
   polymas 侧网络整体不可达（**直连上游**报 SSL handshake timeout）
   ⇒ 网关每次请求干等 120s × 重试 1 次 = **240s**
   ⇒ 客户端再重试 ⇒ 用户看到「一直在转」。
   ⇒ 熔断：连续失败到阈值 ⇒ **快速失败**并说清楚是上游的问题。

⚠️ 本测试**不联网**：上游方法全部打桩 ⇒ 跑它不会污染账号历史。
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


def make_gw(chat_impl):
    cfg = P.Config()
    cfg.cookie = "x=1"
    cfg.token = "t"
    cfg.zhsuid = "u"
    cfg.cas_token = "c"
    gw = P.Gateway(cfg)
    gw._courses = [{"courseId": "1", "courseName": "网络空间安全导论",
                    "courseType": "hikeAiCourse"}]
    gw._agents = {"1": {"appCode": "APP", "appName": "课代表"}}
    calls = {"n": 0}

    # ⚠️ 2026-12-02 夜：ask() 会带 timeout= 关键字 ⇒ 桩要能接住
    def fake_chat(app_code, question, model, timeout=None):
        calls["n"] += 1
        return chat_impl(app_code, question, model)

    def fake_events(body, timeout=None):
        # ⚠️⚠️ **流式路径不走 `up.chat`**（它直接调 `_urllib_post_stream`）
        #   ⇒ 桩必须打在 `_chat_events` 上，否则会**偷偷联网**（2026-12-02 踩到：
        #   第一次写错了桩 ⇒ 测试跑了 100 秒 + 真去打了上游）。
        calls["n"] += 1
        for x in chat_impl("", "", ""):
            yield x

    gw.up.chat = fake_chat                # type: ignore[assignment]
    gw.up._chat_events = fake_events      # type: ignore[assignment]
    gw.calls = calls                      # type: ignore[attr-defined]
    return gw


def boom(*_a, **_k):
    raise TimeoutError("模拟上游超时")


def t1_breaker_opens() -> None:
    print("\n[1] 连续失败 ⇒ 熔断打开 ⇒ 快速失败")
    gw = make_gw(boom)
    for i in range(3):
        try:
            gw.ask("网络空间安全导论", "你好")
            check(False, f"第 {i+1} 次应当抛错")
        except Exception as e:  # noqa: BLE001
            check(True, f"第 {i+1} 次抛错（上游挂了）", type(e).__name__)
    n_before = gw.calls["n"]
    t0 = time.time()
    try:
        gw.ask("网络空间安全导论", "你好")
        check(False, "熔断后应当快速失败")
    except Exception as e:  # noqa: BLE001
        dt = time.time() - t0
        check(dt < 0.5, "熔断后快速失败（不等 120s）", f"{dt:.3f}s")
        check("上游暂时不可用" in str(e), "错误信息说清是上游的问题",
              str(e)[:60])
    check(gw.calls["n"] == n_before, "熔断后不再打上游",
          f"{n_before} → {gw.calls['n']}")


def t2_success_resets() -> None:
    print("\n[2] 成功一次 ⇒ 计数归零 ⇒ 不会误熔断")
    gw = make_gw(boom)
    for _ in range(2):
        try:
            gw.ask("网络空间安全导论", "你好")
        except Exception:  # noqa: BLE001
            pass
    check(gw._up_fails == 2, "已记 2 次失败", str(gw._up_fails))
    # ⭐ 换成成功
    # ⚠️ 2026-12-02 夜：ask() 现在会带 timeout= 关键字（按 prompt 规模给读超时）
    #    ⇒ 桩必须能接住它，否则自检会以 TypeError 失败（这次真的踩到了）
    gw.up.chat = lambda a, q, m, timeout=None: ("正常回答", "", [])  # type: ignore[assignment]
    ans, _r = gw.ask("网络空间安全导论", "你好")
    check(ans == "正常回答", "成功返回", ans[:20])
    check(gw._up_fails == 0, "计数归零", str(gw._up_fails))


def t3_cooldown() -> None:
    print("\n[3] 冷却期过后 ⇒ 自动恢复")
    gw = make_gw(boom)
    for _ in range(3):
        try:
            gw.ask("网络空间安全导论", "你好")
        except Exception:  # noqa: BLE001
            pass
    check(gw._breaker_open(), "此刻闸是开的")
    gw._up_fail_at = time.time() - (gw.BREAKER_COOLDOWN + 1)
    check(not gw._breaker_open(), "冷却期过后闸关闭")
    n_before = gw.calls["n"]
    try:
        gw.ask("网络空间安全导论", "你好")
    except Exception:  # noqa: BLE001
        pass
    check(gw.calls["n"] > n_before, "恢复后会重新打上游",
          f"{n_before} → {gw.calls['n']}")


def t4_bad_answer_not_counted() -> None:
    print("\n[4] ⭐ 负向：答案质量差**不算**传输失败（别误熔断）")
    # 退化答案（空）⇒ 走 is_bad_answer 分支，不是传输失败
    gw = make_gw(lambda a, q, m, timeout=None: ("", "", []))
    for _ in range(5):
        gw.ask("网络空间安全导论", "你好")
    check(gw._up_fails == 0, "退化答案不计入熔断计数", str(gw._up_fails))
    check(not gw._breaker_open(), "不会因为答案差就熔断")


def t5_stream_path() -> None:
    print("\n[5] 流式路径也熔断")
    gw = make_gw(boom)
    for _ in range(3):
        try:
            list(gw.ask_stream("网络空间安全导论", "你好"))
            check(False, "应当抛错")
        except Exception as e:  # noqa: BLE001
            check(True, "流式也抛错", type(e).__name__)
    n_before = gw.calls["n"]
    t0 = time.time()
    try:
        list(gw.ask_stream("网络空间安全导论", "你好"))
        check(False, "应当快速失败")
    except Exception as e:  # noqa: BLE001
        dt = time.time() - t0
        check(dt < 0.5, "流式熔断后快速失败", f"{dt:.3f}s")
        check("上游暂时不可用" in str(e), "错误信息说清是上游的问题")
    check(gw.calls["n"] == n_before, "流式熔断后不再打上游")


def main() -> int:
    print("=" * 66)
    print("polymas-openai 上游熔断 自检（离线）")
    print("=" * 66)
    t1_breaker_opens()
    t2_success_resets()
    t3_cooldown()
    t4_bad_answer_not_counted()
    t5_stream_path()
    print("\n" + "=" * 66)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：")
        for f in FAILED:
            print(f"  - {f}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
