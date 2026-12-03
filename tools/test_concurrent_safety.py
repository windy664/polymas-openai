#!/usr/bin/env python3
"""
test_concurrent_safety.py —— 网关在**并发**下的自检（纯本地，不触网）。

⭐ 为什么要有这个：
   「串行测都过了」不代表并发安全。2026-11-30 并发测试时发现：
   `refresh_credentials` 提到模块级时**把锁弄丢了** ⇒ 多个请求同时 401
   ⇒ 同时 `open(path,"w")` 截断写同一个 cookie 文件
   ⇒ **可能写出半截 JSON** ⇒ 后续所有请求读到坏 cookie ⇒ 整条链路挂掉。
   ⇒ 这种 bug 串行测**永远测不出来**，必须有针对性的并发用例。

跑法：
    python3 tools/test_concurrent_safety.py

⭐ 2026-12-01 自省：**这份自检原本自称「纯本地，不触网」，实测是假的。**
   只打桩了 `fetch_sidecar_cookies`，但 `refresh_credentials` 接着会调
   `credentials_valid()`（**真发 HTTP** 到 polymas）⇒ 假 token 验活失败
   ⇒ 落到 `trigger_sidecar_session_refresh()`（**真 SSH 到 223 + 起浏览器**，30~60s）
   ⇒ 16 个线程各跑一遍 ⇒ 自检要跑好几分钟，而且**依赖 223 在线**。
   ⇒ 现在把这两处也打桩掉（见 `offline()` 上下文管理器）⇒ 真离线、秒级。
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_openai as P  # noqa: E402

FAILED: list[str] = []


@contextlib.contextmanager
def offline():
    """把**所有**出网路径打桩掉 ⇒ 这份自检才是真的「纯本地，不触网」。

    打桩三处，缺一不可：
      ① `fetch_sidecar_cookies`      —— 拉 cookie jar（走 SSH）
      ② `credentials_valid`          —— 验活（走 HTTPS）
      ③ `trigger_sidecar_session_refresh` —— 浏览器重登（走 SSH + Xvfb，最慢）
    ⚠️ 只打桩 ① 是不够的：② 返回 False 会让代码走到 ③ ⇒ 还是会触网。
    """
    real_fetch = P.fetch_sidecar_cookies
    real_valid = P.credentials_valid
    real_refresh = P.trigger_sidecar_session_refresh
    P.fetch_sidecar_cookies = lambda *a, **k: {"ai-poly": "TOKEN",
                                               "jt-cas": "CAS",
                                               "zhs-jt-cas": "CAS"}
    P.credentials_valid = lambda *a, **k: True          # 验活直接通过 ⇒ 不落到 ③
    P.trigger_sidecar_session_refresh = lambda *a, **k: False  # 万一走到 ⇒ 立刻失败
    try:
        yield
    finally:
        P.fetch_sidecar_cookies = real_fetch
        P.credentials_valid = real_valid
        P.trigger_sidecar_session_refresh = real_refresh


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILED.append(name)


def test_concurrent_refresh_keeps_cookie_file_valid() -> None:
    """并发调 refresh_credentials ⇒ cookie 文件必须是**完整合法**的 JSON。"""
    print("\n[1] 并发续期不会写坏 cookie 文件")
    tmpdir = tempfile.mkdtemp(prefix="pmtest-")
    cpath = os.path.join(tmpdir, "cookies.json")

    # 打桩：sidecar 拉取被替换成一个「慢」的假实现（放大并发窗口）
    def slow_fetch(*_a, **_k):
        time.sleep(0.05)          # 放大竞态窗口
        return {"ai-poly": "TOKEN", "jt-cas": "CAS", "zhs-jt-cas": "CAS"}

    with offline():
        P.fetch_sidecar_cookies = slow_fetch
        cfg = P.Config()
        cfg.cookie_file = cpath
        cfg.cookie = ""
        cfg.token = ""
        cfg.zhsuid = ""
        cfg.cas_token = ""

        errs: list[Exception] = []

        def one():
            try:
                P.refresh_credentials(cfg)
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        threads = [threading.Thread(target=one) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        check("没有线程抛异常", not errs, f"errs={errs[:2]}")
        exists = os.path.exists(cpath)
        check("cookie 文件存在", exists)
        if exists:
            try:
                with open(cpath, encoding="utf-8") as f:
                    data = json.load(f)
                check("cookie 文件是合法 JSON", isinstance(data, dict),
                      f"keys={list(data)[:4]}")
                check("内容完整（ai-poly 在）", "ai-poly" in data)
            except Exception as e:  # noqa: BLE001
                check("cookie 文件是合法 JSON", False, f"{type(e).__name__}: {e}")
            # 权限
            mode = os.stat(cpath).st_mode & 0o777
            check("权限是 600", mode == 0o600, f"实际 {oct(mode)}")


def test_no_temp_file_left() -> None:
    """原子写：不该留下 .tmp 残file。"""
    print("\n[2] 原子写不留残file")
    tmpdir = tempfile.mkdtemp(prefix="pmtest-")
    cpath = os.path.join(tmpdir, "cookies.json")
    with offline():
        cfg = P.Config()
        cfg.cookie_file = cpath
        cfg.cookie = ""
        P.refresh_credentials(cfg)
        leftovers = [f for f in os.listdir(tmpdir) if f.endswith(".tmp")]
        check("没有 .tmp 残留", not leftovers, f"leftovers={leftovers}")


def test_gateway_lock_not_deadlock() -> None:
    """Gateway 的两把锁不能互锁（courses() 用 _lock，model_codes 用 _model_lock）。"""
    print("\n[3] 网关的两把锁不死锁")
    cfg = P.Config()
    cfg.cookie = "x=1"
    cfg.token = "t"
    cfg.zhsuid = "u"
    cfg.cas_token = "c"
    gw = P.Gateway(cfg)
    # 让 courses() 不发网
    gw._courses = [{"courseId": "1", "courseName": "x", "courseType": "hikeAiCourse"}]
    done: list[str] = []

    def one():
        try:
            gw.model_codes_cached(ttl=0)     # 内部会调 courses()
            done.append("ok")
        except Exception as e:  # noqa: BLE001
            done.append(f"err:{e}")

    t = threading.Thread(target=one, daemon=True)
    t.start()
    t.join(timeout=8)
    check("没死锁", not t.is_alive(), f"结果={done}")


def test_judge_reuse() -> None:
    """并发基准必须复用网关自己的判据（不另写一份）。"""
    print("\n[4] 并发基准复用网关判据")
    bench = os.path.join(REPO, "tools", "bench_concurrent.py")
    src = open(bench, encoding="utf-8").read()
    check("bench 引用 is_bad_answer", "is_bad_answer" in src)
    check("bench 不自带判据函数定义",
          "def is_bad_answer" not in src)


def main() -> int:
    print("=" * 60)
    print("polymas-openai 并发自检")
    print("=" * 60)
    test_concurrent_refresh_keeps_cookie_file_valid()
    test_no_temp_file_left()
    test_gateway_lock_not_deadlock()
    test_judge_reuse()
    print("\n" + "=" * 60)
    if FAILED:
        print(f"❌ 失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
