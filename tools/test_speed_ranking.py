#!/usr/bin/env python3
"""test_speed_ranking.py —— **auto 自适应选路**的离线自检。

⭐ 每个断言都配**负向对照**：
   · 「没有数据 ⇒ 退回静态表」⇒ 冷启动不劣化（且与旧行为**逐字一致**）；
   · 「数据够 ⇒ 按实测排序」；
   · 「快但一直失败 ⇒ 降级」⇒ 「快」不等于「好」；
   · 「没样本的模型排在实测过的后面」；
   · 「开关关 ⇒ 完全是静态表」。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import polymas_speed as SPEED  # noqa: E402

FAILED: list[str] = []


def check_(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"OK   {name}")
    else:
        print(f"FAIL {name}  {detail}")
        FAILED.append(name)


def main() -> int:
    codes = ["glm-5.3", "Doubao-Seed-2.1-pro", "qwen3.8-max",
             "deepseek-v4.1-flash", "qwen3.8-flash"]
    static = ["glm-5.3", "Doubao-Seed-2.1-pro", "qwen3.8-max",
              "deepseek-v4.1-flash", "qwen3.8-flash"]

    # ── 负向对照：没数据 ⇒ 静态表第一项（= 旧行为）──
    with tempfile.TemporaryDirectory() as td:
        reg = SPEED.SpeedRegistry(path=os.path.join(td, "s.json"))
        ranked = reg.rank(codes, static)
        check_("没数据 ⇒ 完全是静态表顺序", ranked == static, str(ranked))
        check_("没数据 ⇒ 选中静态表第一项（= 旧行为）",
               reg.pick(codes, static) == "glm-5.3")

        # ── 数据够 ⇒ 按实测排序 ──
        for _ in range(4):
            reg.record("glm-5.3", 7.0, ok=True)
            reg.record("deepseek-v4.1-flash", 2.4, ok=True)
            reg.record("qwen3.8-max", 5.3, ok=True)
        ranked = reg.rank(codes, static)
        check_("实测后 ⇒ 最快的排第一",
               ranked[0] == "deepseek-v4.1-flash", str(ranked))
        check_("实测过的排在没样本的前面",
               ranked.index("deepseek-v4.1-flash") < ranked.index("qwen3.8-flash"),
               str(ranked))

        # ── 快但一直失败 ⇒ 降级（快 ≠ 好）──
        reg2 = SPEED.SpeedRegistry(path=os.path.join(td, "s2.json"))
        for _ in range(6):
            reg2.record("glm-5.3", 1.0, ok=False)        # 最快但全失败
            reg2.record("qwen3.8-max", 9.0, ok=True)     # 慢但成功
        ranked2 = reg2.rank(codes, static)
        check_("成功率先过门槛 ⇒ 失败再快的模型被降级",
               ranked2[0] != "glm-5.3", str(ranked2))

        # ── 探索：会换模型（否则学不到别的）──
        reg3 = SPEED.SpeedRegistry(path=os.path.join(td, "s3.json"), explore=0.5)
        for _ in range(4):
            reg3.record("deepseek-v4.1-flash", 2.0, ok=True)
        picks = {reg3.pick(codes, static) for _ in range(40)}
        check_("有探索 ⇒ 不是每次都选同一个", len(picks) > 1, str(picks))
        reg4 = SPEED.SpeedRegistry(path=os.path.join(td, "s4.json"), explore=0.0)
        for _ in range(4):
            reg4.record("deepseek-v4.1-flash", 2.0, ok=True)
        picks4 = {reg4.pick(codes, static) for _ in range(40)}
        check_("探索关掉 ⇒ 确定性（总选最快）",
               picks4 == {"deepseek-v4.1-flash"}, str(picks4))

        # ── 持久化 ──
        p = os.path.join(td, "s5.json")
        reg5 = SPEED.SpeedRegistry(path=p)
        for _ in range(4):
            reg5.record("deepseek-v4.1-flash", 2.4, ok=True)
        reg6 = SPEED.SpeedRegistry(path=p)
        check_("重启后统计还在（不丢学习成果）",
               reg6.snapshot().get("deepseek-v4.1-flash", {}).get("n") == 4,
               str(reg6.snapshot()))
        # 坏文件不能炸
        with open(p, "w", encoding="utf-8") as f:
            f.write("{ broken json")
        reg7 = SPEED.SpeedRegistry(path=p)
        check_("状态文件坏了也不炸（退回空统计）",
               isinstance(reg7.snapshot(), dict))

    # ── ⭐⭐⭐ 2026-12-02 夜：**按 prompt 规模分桶** ──
    #   真实流量：同一模型 6 千字 3s、18 万字 486s ⇒ 混在一个 EMA 里 = 选路失真
    with tempfile.TemporaryDirectory() as td:
        # ① **该档没实测 ⇒ 退回静态先验**（不是「别的档位的实测独占第一」）
        regb = SPEED.SpeedRegistry(path=os.path.join(td, "b.json"))
        for _ in range(4):
            regb.record("deepseek-v4.1-flash", 2.4, ok=True, prompt_chars=6254)
        ranked_b = regb.rank(codes, static, prompt_chars=186510)
        check_("该规模档没实测 ⇒ 退回静态先验（不串用别的档位的实测）",
               ranked_b == static, str(ranked_b))
        check_("该规模档没实测 ⇒ 选静态表第一项",
               regb.pick(codes, static, prompt_chars=186510) == static[0],
               regb.pick(codes, static, prompt_chars=186510))
        # 小上下文仍然按小上下文的实测排序（没退化）
        check_("小上下文档有自己的实测 ⇒ 照旧按实测排序",
               regb.rank(codes, static, prompt_chars=6254)[0]
               == "deepseek-v4.1-flash",
               str(regb.rank(codes, static, prompt_chars=6254)))

        # ② **分桶互不串**：同一模型在两档表现相反
        regc = SPEED.SpeedRegistry(path=os.path.join(td, "c.json"))
        for _ in range(3):
            regc.record("deepseek-v4.1-flash", 2.0, ok=True, prompt_chars=6254)
            regc.record("glm-5.3", 400.0, ok=True, prompt_chars=186510)
        check_("小上下文档 ⇒ 按小档实测排（deepseek）",
               regc.rank(codes, static, prompt_chars=6254)[0]
               == "deepseek-v4.1-flash",
               str(regc.rank(codes, static, prompt_chars=6254)))
        check_("大上下文档 ⇒ 按大档实测排（glm 在大档是唯一被测过的）",
               regc.rank(codes, static, prompt_chars=186510)[0] == "glm-5.3",
               str(regc.rank(codes, static, prompt_chars=186510)))

        # ③ **ok / tool_ok 拆分**：用文本正常回答**不算失败**
        regd = SPEED.SpeedRegistry(path=os.path.join(td, "d.json"))
        for _ in range(4):
            # ⚠️ 用**候选列表里**的模型（qwen3.7-max 不在 codes 里 ⇒ 测不到它）
            regd.record("qwen3.8-max", 3.0, ok=True, tool_ok=False,
                        prompt_chars=6254)
        st = regd.snapshot().get("qwen3.8-max", {})
        check_("文本答复记成 ok=True（不再是失败）",
               st.get("ok") == 4 and st.get("tool_ok") == 0, str(st))
        check_("文本答复不再被 success_floor 降级",
               regd.rank(codes, static, prompt_chars=6254)[0] == "qwen3.8-max",
               str(regd.rank(codes, static, prompt_chars=6254)))

        # ④ 分桶下 min_samples 同样生效（2 条不算实测）
        rege = SPEED.SpeedRegistry(path=os.path.join(td, "e.json"))
        rege.record("qwen3.8-max", 3.0, ok=True, prompt_chars=186510)
        rege.record("qwen3.8-max", 3.0, ok=True, prompt_chars=186510)
        check_("该档样本不足 min_samples ⇒ 不算实测（退回先验）",
               rege.rank(codes, static, prompt_chars=186510) == static,
               str(rege.rank(codes, static, prompt_chars=186510)))

        # ⑤ 持久化后分桶还在（重启不丢）
        pf = os.path.join(td, "f.json")
        regf = SPEED.SpeedRegistry(path=pf)
        for _ in range(3):
            regf.record("qwen3.7-max", 13.8, ok=True, tool_ok=True,
                        prompt_chars=188890)
        regf2 = SPEED.SpeedRegistry(path=pf)
        bk = (regf2.snapshot().get("qwen3.7-max", {}).get("buckets") or {})
        check_("分桶统计持久化（重启后还在）",
               int(bk.get(str(SPEED.bucket_of(188890)), {}).get("n", 0)) == 3,
               str(bk))

    # ── ⭐ 探索优先挑「没测过的」（2026-12-03）──
    #   真实流量：探索去挑了已知慢 10 倍的 glm-5.3（20 万字下 454.8s）⇒ 白等
    with tempfile.TemporaryDirectory() as td:
        regx = SPEED.SpeedRegistry(path=os.path.join(td, "x.json"), explore=1.0)
        for _ in range(3):
            regx.record("qwen3.8-max", 40.0, ok=True, prompt_chars=186000)
            regx.record("glm-5.3", 300.0, ok=True, prompt_chars=186000)
        picks = {regx.pick(codes, static, prompt_chars=186000)
                 for _ in range(60)}
        check_("探索**不挑已知慢很多的模型**（去学没测过的）",
               "glm-5.3" not in picks, str(picks))
        # 没有「没测过的」⇒ 完全不探索（不然会挑中已知慢的）
        regy = SPEED.SpeedRegistry(path=os.path.join(td, "y.json"), explore=1.0)
        for _ in range(3):
            regy.record("qwen3.8-max", 40.0, ok=True, prompt_chars=186000)
            regy.record("glm-5.3", 300.0, ok=True, prompt_chars=186000)
        only = ["qwen3.8-max", "glm-5.3"]
        py = {regy.pick(only, only, prompt_chars=186000) for _ in range(40)}
        check_("候选都测过了 ⇒ 完全不探索（确定选最快）",
               py == {"qwen3.8-max"}, str(py))

    # ── 开关关 ⇒ 纯静态表（= 旧行为，一字不差）──
    old = os.environ.pop("POLYMAS_AUTO_SPEED", None)
    try:
        check_("开关关 ⇒ SPEED.enabled() 为假", not SPEED.enabled())
        check_("开关关 ⇒ pick 走静态表",
               SPEED.pick(codes, static) == "glm-5.3")
    finally:
        if old is not None:
            os.environ["POLYMAS_AUTO_SPEED"] = old

    print()
    if FAILED:
        print(f"❌ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✅ 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
