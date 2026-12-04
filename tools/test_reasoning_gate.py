#!/usr/bin/env python3
"""tools/test_reasoning_gate.py —— 「思考链闸门」的离线自检（正负向对照）。

⭐ 判据自己会错（这轮已经踩过三次）⇒ 这里每个断言都配**反向场景**：
   改坏了必须红。

⚠️ **判据的依据是实测样本**：真实会话里上游思考链的尾巴长这样
   （ses_dcdc9cce1ffe54D83D6wC14FX7）：
       "…I'm fairly confident in this tool call. Output the JSON now, nothing else."
       {"action": "tool_call", "tool": "shell", "arguments": {"command": "…"}}
   ⇒ 闸门要拦的正是这一段。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import polymas_agent as AGENT  # noqa: E402

FAILED: list[str] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    print(f"   {'✅' if ok else '❌'} {label}" + (f"  [{detail}]" if detail else ""))
    if not ok:
        FAILED.append(label)


#: 实测样本：思考链 = 意图分析 + JSON 复述草稿
REAL = ("Let me analyze the situation. The user wants 30 files generated. "
        "I should use the shell tool with a loop.\n\n"
        "I'm fairly confident in this tool call. Output the JSON now.\n"
        '{"action": "tool_call", "tool": "shell", "arguments": '
        '{"command": "for i in $(seq 1 30); do echo \\"x\\" > f_$i.py; done"}}')


#: ⭐⭐ 2026-12-04 用户判定：客户端**不得**收到网关的内部说明文本
OLD_CUT_NOTE = ("…（思考已截断：上游共生成 191050 字思考，"
                "这里只显示前 40000 字 —— 是网关的转发上限，模型仍在继续思考）")


def _no_gateway_note(text: str) -> bool:
    """判据本体：客户端文本里**不得**出现网关的内部说明。

    ⭐ 这是 2026-12-04 用户判定之后的**新契约**：网关的账目（截断、上限、
    "已转发多少字"）**只进日志**，不污染 opencode 的思考流。
    """
    return ("思考已截断" not in text and "网关的转发上限" not in text
            and "不是模型停了" not in text and "模型仍在继续思考" not in text)

def t1_sanitize() -> None:
    print("\n[1] sanitize_reasoning：整段清洗")
    out = AGENT.sanitize_reasoning(REAL)
    check("Let me analyze the situation" in out, "保留开头的意图分析")
    check('"action"' not in out, "JSON 复述草稿被挖掉", f"{len(out)} 字")
    # ⭐⭐ 2026-12-03 语义变更：草稿被**挖掉**（不是「从那里切断」）
    #    ⇒ 标记是「已隐藏」而不是「已截断」（截断只留给长度封顶）
    check("已隐藏" in out, "有草稿标记（挖掉语义）")
    check("思考已截断" not in out, "草稿≠截断（措辞区分得开）")
    # ⭐ 负向：正常思考（**没有** JSON）必须**原样保留**
    plain = "需要先看文件再改；先读 README。"
    out2 = AGENT.sanitize_reasoning(plain)
    check(out2 == plain, "负向：普通思考原样保留", repr(out2))
    # ⭐ 负向：空输入
    check(AGENT.sanitize_reasoning("") == "", "负向：空输入返回空")
    # ⭐ 负向：cap=0 ⇒ 不限长
    long_text = "x" * 5000
    out3 = AGENT.sanitize_reasoning(long_text, cap=0)
    check(len(out3) >= 5000, "负向：cap=0 不限长", f"{len(out3)} 字")


def t2_cap() -> None:
    print("\n[2] 长度封顶")
    info: dict = {}
    out = AGENT.sanitize_reasoning("y" * 10000, cap=100, info=info)
    check(len(out) <= 100, "超长被截到 cap", f"{len(out)} 字")
    # ⭐⭐ **2026-12-04 用户判定**：客户端**不得**收到网关的内部说明
    check(_no_gateway_note(out), "客户端不收到任何网关说明文本", repr(out[-120:]))
    # ⭐ 事实仍然交回给调用方（写日志）⇒ **信息没丢**
    check(info.get("cut") is True and info.get("total") == 10000
          and info.get("shown") == len(out),
          "截断事实写进 info（cut/shown/total）", str(info))
    # ⭐⭐ **负向对照**：旧行为（带说明文本）**必须**被判据抓住
    check(not _no_gateway_note(OLD_CUT_NOTE),
          "负向对照：旧文案会被判据抓住",
          "判据对旧行为没有区分力 ⇒ 假绿")
    _i2: dict = {}
    AGENT.sanitize_reasoning("y" * 10, cap=100, info=_i2)
    check(_i2.get("cut") is False, "负向：没超长 ⇒ 不算截断", str(_i2))

def t3_gate_stream() -> None:
    print("\n[3] ReasoningGate：流式放行 + 当场切断")
    g = AGENT.ReasoningGate(cap=100000)
    # 分块喂，模拟 SSE
    chunks = [REAL[i:i + 37] for i in range(0, len(REAL), 37)]
    got = "".join(g.feed(c) for c in chunks)
    got += g.flush()
    check("Let me analyze" in got, "意图分析被放行")
    check('"action"' not in got, "JSON 复述没漏出去（跨块也拦住）", f"{len(got)} 字")
    check("已隐藏" in got, "有草稿标记")
    # ⭐ 负向：没有 JSON 的流 ⇒ 全部放行
    g2 = AGENT.ReasoningGate(cap=100000)
    plain = "abc" * 500
    got2 = "".join(g2.feed(plain[i:i + 37]) for i in range(0, len(plain), 37))
    got2 += g2.flush()
    check(got2 == plain, "负向：无 JSON 时一字不差放行", f"{len(got2)} 字")


def t4_gate_cap() -> None:
    print("\n[4] ReasoningGate：封顶")
    g = AGENT.ReasoningGate(cap=200)
    got = "".join(g.feed("z" * 500) for _ in [0]) + g.flush()
    check(len(got) <= 200, "流式也受 cap 约束", f"{len(got)} 字")


def t5_real_sample_stats() -> None:
    print("\n[5] 用真实**规模**的样本量效果")
    # ⚠️ 判据自己写错过一次：拿玩具样本（JSON 只占 113/289）去断言「短 3 倍」
    #    ⇒ 必然红 ⇒ 那是**判据**的错，不是实现的错。
    # ⇒ 改成真实形状：意图分析 + **5000 字**的工具命令（= 实测 5335 字那轮）
    big_cmd = "\\n".join(f"echo 'line {i} with \\\"quotes\\\" and \\\\backslash'" for i in range(80))
    big = ("Let me analyze the situation. I need to generate 30 files.\n\n"
           "I'm fairly confident in this tool call. Output the JSON now.\n"
           '{"action": "tool_call", "tool": "shell", "arguments": '
           '{"command": "' + big_cmd + '"}}')
    out = AGENT.sanitize_reasoning(big)
    check(len(out) < 600, "巨型 JSON 草稿被拦掉（真实规模）",
          f"{len(big)} → {len(out)}")
    check("Let me analyze" in out, "意图分析仍在")
    check('"command"' not in out, "工具命令没漏出去")
    # ⭐ 闸门与一次性清洗的结论必须一致（不能两套规则）
    g = AGENT.ReasoningGate(cap=100000)
    streamed = "".join(g.feed(big[i:i + 37]) for i in range(0, len(big), 37))
    streamed += g.flush()
    check('"command"' not in streamed and '"command"' not in out,
          "两条路径都拦住了 JSON")


def t6_provider_decoration() -> None:
    print("\n[6] 平台装饰「（AI生成）」过滤")
    # ⭐ 样本是**实测原文**（真实会话 + 真实答复）
    s1 = '我是课代表～<br/><span style="color: #C9CDD4;">（AI生成）</span>'
    s2 = ('<br/><span style="color: #C9CDD4;">（AI生成）</span> '
          'https://github.com/windy664/aixueban-openai 检查有没有账号密码泄漏')
    s3 = '正文有换行<br/>第二行<br/><span style="color:#C9CDD4;">（AI生成）</span>'
    o1 = AGENT.strip_provider_decoration(s1)
    check("AI生成" not in o1, "正文末尾的装饰被去掉", repr(o1))
    o2 = AGENT.strip_provider_decoration(s2)
    check("AI生成" not in o2, "思考开头的装饰被去掉", repr(o2[:40]))
    check("aixueban-openai" in o2, "装饰后面的**任务内容保留**")
    o3 = AGENT.strip_provider_decoration(s3)
    check("AI生成" not in o3, "带换行时装饰也被去掉")
    check("<br/>第二行" in o3, "⭐ 正文里真正的换行**保留**（不整体 strip_html）",
          repr(o3))
    # ⭐ 负向：没有装饰的正文**一字不改**
    plain = "正常内容，没有装饰。"
    check(AGENT.strip_provider_decoration(plain) == plain,
          "负向：无装饰时原样返回")
    check(AGENT.strip_provider_decoration("") == "", "负向：空串")


class _OldGate:
    """**旧实现**（2026-12-02 之前）：out = head[self.sent:]

    ⭐ 放在这里是为了**证明新判据有区分力**（负向对照）：
       旧实现会把尾巴整段切掉 ⇒ 新判据必须能抓到它。
    """

    def __init__(self, cap: int = 100000) -> None:
        self.cap = cap
        self.hold = 32
        self.buf = ""
        self.sent = 0
        self.cut = False

    def feed(self, text: str) -> str:
        if self.cut or not text:
            return ""
        self.buf += text
        m = AGENT.REASONING_JSON_RE.search(self.buf)
        if m:
            head = self.buf[:m.start()]
            self.cut = True
            out = head[self.sent:]
            self.sent = len(head)
            self.buf = ""
            return out
        if self.cap and (self.sent + len(self.buf)) > self.cap:
            self.cut = True
            keep = max(0, self.cap - self.sent)
            out = self.buf[:keep]
            self.sent += len(out)
            self.buf = ""
            return out
        if len(self.buf) > self.hold:
            out = self.buf[:-self.hold]
            self.buf = self.buf[-self.hold:]
            self.sent += len(out)
            return out
        return ""

    def flush(self) -> str:
        if self.cut:
            self.buf = ""
            return ""
        out = self.buf
        self.buf = ""
        self.sent += len(out)
        return out


def t7_no_tail_loss() -> None:
    print("\n[7] ⭐⭐ 逐字喂也**不能丢尾巴**（2026-12-02 修的真 bug）")
    print("   ⭐⭐⭐ 2026-12-03 语义升级：草稿被**挖掉**（前后都保留）")
    body = "The user asks me to read /etc/hostname and report what I read. " * 3
    raw = (body + '{"action": "tool_call", "name": "read", '
           '"arguments": {"path": "/etc/hostname"}}')
    expect = raw[:AGENT.REASONING_JSON_RE.search(raw).start()]
    draft = raw[len(expect):]
    for size in (1, 3, 7, 37, 1000):
        g = AGENT.ReasoningGate(cap=100000)
        got = "".join(g.feed(raw[i:i + size]) for i in range(0, len(raw), size))
        got += g.flush()
        # ⭐ 判据从「逐字等于 JSON 之前的原文」改成三件更严的事：
        #   ① 草稿前的原文**一字不差**（旧 bug 丢的就是它）
        #   ② 草稿**一个字都没漏**（⇒ 不可能被执行两次）
        #   ③ 草稿**之后**的思考保留（2026-12-03 新语义）
        check(expect in got,
              "块大小 %d ⇒ 草稿前的原文一字不差" % size,
              "%d vs 期望 %d" % (len(got), len(expect)))
        check(draft not in got and '"action"' not in got,
              "块大小 %d ⇒ 草稿零泄漏（不会被执行两次）" % size,
              "%d 字" % len(got))
        check("已隐藏" in got,
              "块大小 %d ⇒ 有草稿标记" % size)
    # ⭐⭐⭐ **新判据**：草稿**之后**的思考必须保留（实测 JSON 在思考中段 36%~68%）
    tail = "然后我要认真起草这条命令，先看看目录里有什么。"
    raw2 = ("先前的思考。" * 5
            + '{"action": "tool_call", "tool": "shell", "arguments": {"command": "ls"}}'
            + tail)
    for size in (1, 7, 37):
        g = AGENT.ReasoningGate(cap=100000)
        got = "".join(g.feed(raw2[i:i + size]) for i in range(0, len(raw2), size))
        got += g.flush()
        check(tail in got,
              "块大小 %d ⇒ **草稿之后的思考保留**（旧语义会整段丢掉）" % size,
              "%d 字" % len(got))
    old = _OldGate(cap=100000)
    got_old = "".join(old.feed(raw[i:i + 7]) for i in range(0, len(raw), 7))
    got_old += old.flush()
    check(got_old != expect,
          "负向：旧实现确实丢尾巴（⇒ 判据有区分力，不是空断言）",
          "旧实现给 %d 字 vs 期望 %d" % (len(got_old), len(expect)))
    check(len(got_old) < len(expect), "负向：旧实现给得更少（吞掉的是尾部）",
          "%d vs %d" % (len(got_old), len(expect)))


def t8_cut_info() -> None:
    print("\n[8] ⭐ 封顶事实可读，但**客户端不收说明**")
    raw = ("分析中…" * 40 + '{"action": "final", "content": "x"}')
    g = AGENT.ReasoningGate(cap=100000)
    got = "".join(g.feed(raw[i:i + 9]) for i in range(0, len(raw), 9)) + g.flush()
    check(not g.cut, "见 JSON **不再算切断**（改成挖掉）")
    check(g.drafts == 1, "确实挖掉了一块草稿", "drafts=%d" % g.drafts)
    check("已隐藏" in got, "草稿位置有说明", repr(got[-40:]))
    check(g.cut_info()["cut"] is False, "草稿≠截断 ⇒ cut_info 说没截断",
          str(g.cut_info()))
    # ⭐ 长度封顶时：事实可读，**客户端不收任何说明**
    g_cap = AGENT.ReasoningGate(cap=50)
    got_cap = g_cap.feed("z" * 500) + g_cap.flush()
    check(g_cap.cut, "长度封顶 ⇒ 状态是切断")
    ci = g_cap.cut_info(total=191050)
    check(ci.get("cut") is True and ci.get("total") == 191050
          and ci.get("shown", 0) > 0,
          "cut_info 给事实（cut/shown/total）", str(ci))
    check(_no_gateway_note(got_cap), "客户端文本里没有任何网关说明",
          repr(got_cap[-120:]))
    check(AGENT.ReasoningGate(cap=100000).cut_info()["cut"] is False,
          "负向：全新闸门（没切断）⇒ cut_info 说没截断")
    g2 = AGENT.ReasoningGate(cap=100000)
    plain = "只是普通思考，没有 JSON 复述。" * 10
    got2 = "".join(g2.feed(plain[i:i + 9]) for i in range(0, len(plain), 9))
    got2 += g2.flush()
    check(got2 == plain, "负向：无 JSON ⇒ 一字不差放行",
          "%d vs %d" % (len(got2), len(plain)))
    check(g2.cut_info()["cut"] is False, "负向：没切断 ⇒ cut_info 说没截断")

def main() -> int:
    print("=" * 66)
    print("polymas-openai 思考链闸门 自检（离线）")
    print("=" * 66)
    t1_sanitize()
    t2_cap()
    t3_gate_stream()
    t4_gate_cap()
    t5_real_sample_stats()
    t6_provider_decoration()
    t7_no_tail_loss()
    t8_cut_info()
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
