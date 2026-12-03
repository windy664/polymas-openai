#!/usr/bin/env python3
"""polymas_speed.py —— **用真实流量学出来的**模型选择（auto 路由的自适应层）。

⭐⭐⭐ **为什么要有这个模块**（2026-12-02 实测驱动）：

   原来的 `auto` 选择是**静态表**（`polymas_catalog.MODEL_PRIORITY`）：
   离线量一次（2026-12-01：glm 3.2s < doubao 4.6s < qwen 6.8s）就写死，
   运行时只做「**探测可用性 + 按表取第一个存在的**」。

   ⚠️⚠️ **今天重测（同窗交错、n=3/模型、agent 路径）就把它推翻了**：

       deepseek-v4.1-flash  2.4s ← 实际最快（表里排第 4）
       Doubao-Seed-2.0-mini 2.5s           （表里排第 9）
       qwen3.8-flash        3.0s           （表里排第 5）
       qwen3.7-max          3.7s           （表里排第 7）
       doubao-seed-evolving 4.4s           （表里排第 10）
       glm-5.3-flash        5.1s
       Doubao-Seed-2.1-turbo 5.1s
       Doubao-Seed-2.1-pro  5.2s           （表里排第 2）
       qwen3.8-max          5.3s           （表里排第 3）
       glm-5.3              7.0s ← 实际**最慢**（2.88×）而表里排第 1 ⇒ **现在选中的就是它**
       （照做率 10 个全 3/3、工具全选 read ⇒ **质量维度上打平** ⇒ "glm 最好"没有实测支撑）

   ⇒ **静态表是一次快照，而上游速度会漂**（与 A/B 里「失败率从 67% 漂到 17%」同族）
   ⇒ ⇒ 真正的「自动选最快」必须是**跟着实测走**。

⭐⭐ **本模块的做法：用真实流量当数据源**（不是后台压测）
   · **零额外请求** ⇒ 不污染账号历史（后台定时压测每次都要留一条会话）
   · 量到的就是**真实负载**下的延迟（比人造探针更真）
   · 数据不足时**退回静态表**（冷启动不劣化）
   · 带**探索**（epsilon-greedy）⇒ 不会因为「总是选最快」而永远学不到别的模型

⭐⭐⭐⭐ **2026-12-02 夜：按「上下文规模」分桶**（真实流量逼出来的）

   真实流量（19 条真人请求）显示：**延迟几乎完全由 prompt 规模决定**：

       模型                  6 千字 prompt      18 万字 prompt
       deepseek-v4.1-flash      2.6~5.1s            10.7s
       qwen3.7-max              3.4~5.7s        13.8~26.3s
       qwen3.8-flash            3.4~5.9s        22.8~80.1s
       glm-5.3                  7.9s           120.3~486.5s

   ⇒ 同一个「EMA」把 6 千字的 2.6s 和 18 万字的 486s 混在一起 ⇒ **选路依据失真**
   ⇒ 现在**按 prompt 规模分桶**，每桶各记 EMA 与成功率。

⭐⭐⭐⭐⭐ **2026-12-02 夜：两个「唯一实测者独占」的坑**（都出在同一条真实请求上）

   真实请求 22:47:13（18 万字上下文）落到了**最慢的 glm-5.3**，耗时 413 秒。
   离线复现（把当时的 registry 喂回同一份 rank()/pick()）⇒ 原因**不是随机**：

   ① **样本量门槛的独占陷阱**：`min_samples=3` 之后，「没样本的排在实测之后」
      ⇒ 只要**只有一个**模型样本够，它就独占 ranked[0]，哪怕慢 80 倍。
      ⇒ 现在：**该规模档里没有任何实测 ⇒ 退回静态先验**（而不是让别的档位的实测独占）。

   ② **ok 判据把「用文本回答」当失败**：`ok=(kind=="calls")`
      ⇒ 正常用文本答复被记成失败 ⇒ 成功率被低估 ⇒ 低于 0.8 门槛 ⇒ 被降级。
      ⇒ 现在：**ok = 上游是否成功返回内容**；「是否调了工具」另记 tool_ok（只用于质量观察）。

⚠️ **静态表不会被删**：它仍然是
   ① **冷启动的先验**（没有实测数据时的默认值）；
   ② **短名别名的锚**（`glm` ⇒ glm-5.3，opencode 配置在用 ⇒ 不能乱改）。
   ⇒ 只有 `auto` 的**选择**会跟着实测走；用户显式指定的模型永远优先。
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
from typing import Any

#: 默认状态文件（放 XDG 目录 ⇒ 不污染项目）
#: ⚠️ 可用 `POLYMAS_SPEED_FILE` 覆盖 ⇒ **A/B 的两臂可以各用各的文件**
#:    （否则两个实例会互相覆盖统计 ⇒ 实验失真）
PATH_ENV = "POLYMAS_SPEED_FILE"


def default_path() -> str:
    env = (os.environ.get(PATH_ENV) or "").strip()
    if env:
        return env
    return os.path.expanduser("~/.local/share/polymas-openai/speed.json")

#: 至少要几条实测才让实测数据说了算（低于此 ⇒ 用静态表）
DEFAULT_MIN_SAMPLES = 3
#: 成功率门槛：低于它的模型先降级（哪怕它更快）
DEFAULT_SUCCESS_FLOOR = 0.8
#: 探索率：这么多次里挑一次「非最快」⇒ 持续学到别的模型
DEFAULT_EXPLORE = 0.15
#: 延迟的指数移动平均系数（新样本权重）
EMA_ALPHA = 0.3

#: ⭐⭐⭐ **prompt 规模分桶的边界（字符数）**
#:
#:   0: < 1 万字      （短问答 / 压测常用规模）
#:   1: 1~6 万字
#:   2: 6~15 万字
#:   3: ≥ 15 万字    （真实 agent 会话的主战场）
#:
#: 边界来自真实流量：6 千字 → 3~6s；18 万字 → 10~487s ⇒ 差两个数量级 ⇒ 必须分桶。
BUCKET_EDGES = (10_000, 60_000, 150_000)

#: 桶的名字（给人看）
BUCKET_NAMES = ("<1万字", "1-6万字", "6-15万字", "≥15万字")


def bucket_of(prompt_chars: int) -> int:
    """⇒ prompt 规模属于哪一桶（0..3）。"""
    try:
        n = int(prompt_chars or 0)
    except Exception:
        n = 0
    for i, edge in enumerate(BUCKET_EDGES):
        if n < edge:
            return i
    return len(BUCKET_EDGES)


def bucket_label(idx: int) -> str:
    try:
        return BUCKET_NAMES[int(idx)]
    except Exception:
        return str(idx)


def _new_stats() -> dict[str, Any]:
    return {"n": 0, "ok": 0, "tool_ok": 0, "ema": 0.0,
            "last": 0.0, "last_ok": True, "last_tool_ok": False,
            "ts": 0.0, "buckets": {}}


def _apply(st: dict[str, Any], seconds: float, ok: bool, tool_ok: bool) -> None:
    """把一次观测并进一份统计（含 EMA）。"""
    st["n"] = int(st.get("n", 0) or 0) + 1
    st["ts"] = time.time()
    if ok:
        st["ok"] = int(st.get("ok", 0) or 0) + 1
    if tool_ok:
        st["tool_ok"] = int(st.get("tool_ok", 0) or 0) + 1
    st["ema"] = (EMA_ALPHA * seconds if st["n"] == 1
                 else (1 - EMA_ALPHA) * st["ema"] + EMA_ALPHA * seconds)
    st["last"] = seconds
    st["last_ok"] = bool(ok)
    st["last_tool_ok"] = bool(tool_ok)


class SpeedRegistry:
    """按模型记录「延迟 + 成不成功」，据此给 `auto` 选路。

    ⭐ **按 prompt 规模分桶**：`record(..., prompt_chars=N)` ⇒ 同时更新
    「全局」和「该规模桶」两份统计；`rank(..., prompt_chars=N)` 只用该桶。
    """

    def __init__(self, path: str | None = None,
                 min_samples: int = DEFAULT_MIN_SAMPLES,
                 explore: float = DEFAULT_EXPLORE,
                 success_floor: float = DEFAULT_SUCCESS_FLOOR,
                 tool_floor: float = 0.0) -> None:
        self.path = path or default_path()
        self.min_samples = int(min_samples)
        self.explore = float(explore)
        self.success_floor = float(success_floor)
        # ⭐⭐⭐ **工具调用率门槛**（2026-12-03）
        #   「上游返回了内容」≠「按协议调了工具」⇒ 快模型常常自己答了（不调工具）
        #   ⇒ agent 路径上这就是**不合规** ⇒ 低于门槛的降级。
        #   ⚠️ 默认 0 = 关闭（行为不变）⇒ 由调用方按泳道传。
        self.tool_floor = float(tool_floor)
        self._lock = threading.Lock()
        self.stats: dict[str, dict[str, Any]] = {}
        self._load()

    # ── 数据 ──
    def record(self, model: str, seconds: float, ok: bool = True,
               tool_ok: bool | None = None,
               prompt_chars: int = 0) -> None:
        """记一次真实观测。

        ⭐ **ok = 上游是否成功返回了内容**（不是「有没有调工具」！）
           ⇒ 2026-12-02 之前 ok=(kind=="calls") ⇒ **用文本正常回答被记成失败**
           ⇒ 成功率被低估 ⇒ 明明最快的模型被 success_floor 降级。
        ⭐ **tool_ok** 单独记（只用于质量观察 ⇒ 不参与速度排序）。
        """
        m = str(model or "").strip()
        if not m:
            return
        try:
            s = float(seconds)
        except Exception:
            return
        if tool_ok is None:
            tool_ok = bool(ok)
        b = bucket_of(prompt_chars)
        with self._lock:
            st = self.stats.setdefault(m, _new_stats())
            st.setdefault("buckets", {})
            _apply(st, s, bool(ok), bool(tool_ok))
            bk = st["buckets"].setdefault(str(b), _new_stats())
            _apply(bk, s, bool(ok), bool(tool_ok))
        self.save()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self.stats.items()}

    # ── 取某一份统计（全局 or 某个规模桶）──
    def _view(self, model: str, bucket: int | None) -> dict[str, Any]:
        st = self.stats.get(model) or {}
        if bucket is None:
            return st
        bk = (st.get("buckets") or {}).get(str(bucket)) or {}
        return bk

    def bucket_stats(self) -> dict[str, dict[str, dict[str, Any]]]:
        """⇒ {模型: {桶号: 统计}}（诊断用）。"""
        with self._lock:
            out: dict[str, dict[str, dict[str, Any]]] = {}
            for m, st in self.stats.items():
                out[m] = {str(k): dict(v) for k, v in (st.get("buckets") or {}).items()}
            return out

    def rank(self, codes: list[str], static_order: list[str],
             prompt_chars: int | None = None) -> list[str]:
        """⇒ 排好序的候选（**第一项 = 选它**）。

        ⭐ 规则：
          ① 候选顺序 = 静态表优先（冷启动/未测过的模型按先验排队）；
          ② **样本够的**模型按「成功率先过门槛 → 延迟从低到高」排；
          ③ 没样本的模型按静态表排在**实测过的后面**（数据优先）；
          ④ 一个都没测 ⇒ 完全是静态表（= 旧行为）。

        ⭐⭐⭐ **2026-12-02 夜：按规模分桶**
          `prompt_chars` 给了 ⇒ 只看**那一档**的实测：
          · 该档**有人测过** ⇒ 按该档排（短上下文的快 ≠ 长上下文的快）；
          · 该档**没人测过** ⇒ **退回静态先验**（⚠️ 关键修复：
            旧行为会让「别的档位里唯一样本够的模型」独占第一 ⇒ 22:47:13 那次
            18 万字请求被派给了最慢的 glm-5.3，耗了 413 秒）。
        """
        cands: list[str] = []
        for m in list(static_order) + list(codes):
            m = str(m or "").strip()
            if m and m in codes and m not in cands:
                cands.append(m)
        if not cands:
            return cands
        bucket = None if prompt_chars is None else bucket_of(prompt_chars)
        with self._lock:
            stats = {k: dict(v) for k, v in self.stats.items()}
        measured = []
        for m in cands:
            st = stats.get(m) or {}
            if bucket is None:
                n = int(st.get("n", 0) or 0)
            else:
                n = int(((st.get("buckets") or {}).get(str(bucket)) or {}).get("n", 0) or 0)
            if n >= self.min_samples:
                measured.append(m)
        if not measured:
            return cands          # ⭐ 该档没实测 ⇒ 静态先验
        def score(m: str) -> tuple:
            st = self._view_from(stats, m, bucket)
            n = max(1, st.get("n", 0))
            rate = st.get("ok", 0) / n
            good = rate >= self.success_floor
            # ⭐ 工具调用率门槛（tool_floor>0 才生效）
            trate = st.get("tool_ok", 0) / n
            tbad = 1 if (self.tool_floor > 0 and trate < self.tool_floor) else 0
            return (0 if good else 1, tbad, st.get("ema", 0.0), m)
        measured.sort(key=score)
        rest = [m for m in cands if m not in measured]
        return measured + rest

    @staticmethod
    def _view_from(stats: dict[str, dict[str, Any]], model: str,
                   bucket: int | None) -> dict[str, Any]:
        st = stats.get(model) or {}
        if bucket is None:
            return st
        return (st.get("buckets") or {}).get(str(bucket)) or {}

    def pick(self, codes: list[str], static_order: list[str],
             prompt_chars: int | None = None,
             tool_floor: float | None = None) -> str:
        """选出要用的模型（**带探索**）。

        ⭐⭐ **冷启动不探索**（2026-12-02 踩到）：
           没有任何实测数据时，探索**没有排序依据**（随机换一个更慢的）⇒
           纯浪费 ⇒ 这时**确定性地**用静态表第一项 = 旧行为。
        """
        if tool_floor is not None:
            self.tool_floor = float(tool_floor)
        ranked = self.rank(codes, static_order, prompt_chars)
        if not ranked:
            return ""
        if len(ranked) == 1 or self.explore <= 0:
            return ranked[0]
        bucket = None if prompt_chars is None else bucket_of(prompt_chars)
        with self._lock:
            stats = {k: dict(v) for k, v in self.stats.items()}
        measured = []
        for m in ranked:
            st = self._view_from(stats, m, bucket)
            if int(st.get("n", 0) or 0) >= self.min_samples:
                measured.append(m)
        if not measured:
            return ranked[0]          # ⭐ 冷启动：确定、不探索
        # ⭐ **探索**：偶尔试第二个 ⇒ 否则「永远选最快」会让自己学不到别的
        if random.random() < self.explore:
            # ⭐⭐⭐ **探索优先挑「没测过的」**（2026-12-03 真实流量驱动）
            #   探索的目的是**学到还没学过的模型**；
            #   去挑一个**已知慢 10 倍**的（实测 glm-5.3 在 20 万字下 454.8s
            #   ⇒ 客户端白等 7 分半）纯属浪费用户时间
            #   ⇒ 优先在「未实测」的那一段里挑；没有未实测的才退而求其次。
            mset = set(measured)
            unknown = [m for m in ranked if m not in mset]
            if unknown:
                idx = random.randint(0, min(2, len(unknown) - 1))
                return unknown[idx]
            # ⭐⭐⭐ **没有「没测过的」⇒ 就不探索**
            #   旧行为：退而挑 ranked[1]/[2] ⇒ 可能挑中**已知慢很多**的
            #   （实测：普通问答泳道 15% 的概率落 glm-5.3 ⇒ 20 万字下等 273.6s）
            #   ⇒ 探索的意义是「学到还不知道的」；已知的一律按数据走。
            return ranked[0]
        return ranked[0]

    # ── 持久化 ──
    #
    # ⭐⭐⭐ **2026-12-02 修：整文件覆盖写 ⇒ 多进程会互相覆盖、计数会倒退**
    #   实测：deepseek 的 n 从 9 掉到 6。
    #   ⇒ 现在**先读磁盘、再按 (n, ts) 合并**（样本多/更新的那份胜出）
    #   ⇒ 计数**只增不减** ⇒ 排序依据不会被并发写坏。
    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            disk = self._read_disk(self.path)
            merged = self._merge(disk, self.snapshot())
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"saved_at": time.time(), "stats": merged},
                          f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
            with self._lock:
                self.stats = merged
        except Exception:
            pass

    @staticmethod
    def _read_disk(path: str) -> dict[str, dict[str, Any]]:
        """⇒ 读磁盘上的统计（坏文件当空）。"""
        try:
            if not os.path.exists(path):
                return {}
            with open(path, encoding="utf-8") as f:
                j = json.load(f)
            st = j.get("stats")
            if isinstance(st, dict):
                return {str(k): dict(v) for k, v in st.items()
                        if isinstance(v, dict)}
        except Exception:
            pass
        return {}

    @staticmethod
    def _merge(a: dict[str, dict[str, Any]],
               b: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """合并两份统计：按 **(n, ts)** 取样本更多/更新的那份 ⇒ 计数不会倒退。

        ⭐⭐ **分桶也要逐桶合并**（2026-12-02）：
           两个进程可能各自在**不同的规模档**上有更新的数据
           ⇒ 只比全局 (n,ts) 会把另一档的新样本丢掉 ⇒ 逐桶合并。
        """
        out: dict[str, dict[str, Any]] = {}
        for m in set(a) | set(b):
            ra, rb = a.get(m) or {}, b.get(m) or {}
            if not ra:
                out[m] = dict(rb)
            elif not rb:
                out[m] = dict(ra)
            else:
                ka = (int(ra.get("n", 0) or 0), float(ra.get("ts", 0. or 0)))
                kb = (int(rb.get("n", 0) or 0), float(rb.get("ts", 0. or 0)))
                merged = dict(rb if kb >= ka else ra)
                # 逐桶合并（谁样本多/更新用谁）
                ba = ra.get("buckets") or {}
                bb = rb.get("buckets") or {}
                buckets: dict[str, Any] = {}
                for bk in set(ba) | set(bb):
                    x, y = ba.get(bk) or {}, bb.get(bk) or {}
                    if not x:
                        buckets[bk] = dict(y)
                    elif not y:
                        buckets[bk] = dict(x)
                    else:
                        kx = (int(x.get("n", 0) or 0), float(x.get("ts", 0. or 0)))
                        ky = (int(y.get("n", 0) or 0), float(y.get("ts", 0. or 0)))
                        buckets[bk] = dict(y if ky >= kx else x)
                merged["buckets"] = buckets
                out[m] = merged
        return out

    def _load(self) -> None:
        self.stats = self._read_disk(self.path)


#: 进程级单例（网关用它）
REGISTRY = SpeedRegistry()


def enabled() -> bool:
    """开关（默认**关** ⇒ 未经 A/B 不上生产）。"""
    return (os.environ.get("POLYMAS_AUTO_SPEED") or "").strip() not in ("", "0")


def pick(codes: list[str], static_order: list[str],
         prompt_chars: int | None = None,
         tool_floor: float | None = None) -> str:
    """⇒ 选模型（开关关 ⇒ 纯静态表 = 旧行为）。"""
    if not enabled():
        for m in static_order:
            if m in codes:
                return m
        return codes[0] if codes else ""
    return REGISTRY.pick(codes, static_order, prompt_chars, tool_floor)
