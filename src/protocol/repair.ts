// repair.ts —— 协议**自我修复**（2026-12-07 用户要求：既然有官方信封，为什么不做容错自我修复）
//
// ⭐⭐ 修复必须**有证据**，不许猜内容。分类（都来自生产实证）：
//   A 类（字符级，零风险，**总是做**）：官方 token 被写成全角竖线
//      （12-07 01:06:26：<｜close｜>argument<|sep|> ⇒ 认不出收尾 ⇒ native_truncated）。
//      只把紧跟 < 或紧接 > 的全角竖线还原成半角；正文里的全角竖线一个都不动。
//   B 类（缺收尾但**内容可证完整**，开关控制）：
//      · B1 块内所有参数都已收尾、只缺块收尾标签      ⇒ 补上
//      · B2 最后一个参数没收尾，但它的值能**完整 parse 成 JSON** ⇒ 补参数收尾 + 块收尾
//      · B3 参数开标签**缺 >**（属性后面直接跟值，12-07 04:37:42 / 06:15:45 实证）
//        ⇒ 补 >，再按 B1/B2 判内容完整性
//      ⛔ 只修**末尾那一块**（上游截断只会发生在末尾），且收尾之后只能是空白。
//   C 类（内容可能真被截断：参数值不是完整 JSON / 中间的参数没收尾 / 收尾后还有正文）
//      ⇒ **不修**，交给「上游重发一次」（src/prompt/retry.ts）或维持拒派。
//
// ⚠️ 纪律③：修过必须留痕（diag.proto_normalized / diag.proto_repaired）。
// ⚠️ 纪律⑦：修复是网关内部账目，只进日志，不进客户端对话流。
import { pyStrip } from "../prompt/pystr.ts";

const FULLWIDTH_BAR = "\uFF5C"; // ｜

const BLOCK_OPEN_RE = /^[ \t]*<tool\b([^>]*)>/gim;
const BLOCK_CLOSE_RE = /<\/\s*(?:tool|invoke|function|tool_call)\s*>/i;
const ARG_CLOSE_RE = /<\/\s*(?:arg[a-z]*|parameter)\s*>/gi;
/**
 * 参数开标签（**宽松版**：不要求收尾的 > ，用来发现 B3「缺 >」）。
 * 属性列表 = 若干个「名字=值」（值可带引号）。
 */
const ARG_OPEN_LOOSE_RE =
  /<(arg[a-z]*|parameter)((?:\s+[A-Za-z_][A-Za-z0-9_.-]*\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))*)/gi;

export interface RepairResult {
  text: string;
  /** 还原的全角官方 token 数 */
  normalized: number;
  /** 补上的参数开标签收尾尖括号数 */
  fixedTags: number;
  /** 补上的参数收尾数 */
  closedArgs: number;
  /** 补上的块收尾数 */
  closedBlocks: number;
}

/** A 类：官方 token 的全角竖线还原（<｜ → <| ，｜> → |>）；其余全角竖线不动 */
/**
 * 位置 i 的全角竖线是不是**官方 DSML 分隔符**的一部分？
 * ⭐ 官方原文：dsml_token = "｜DSML｜"（全角竖线，encoding/encoding.py）
 * ⇒ <｜DSML｜ …> 的两个 ｜ 都必须**原样保留**。
 */
const DSML_SEP_RE = /[｜|]{1,2}\s*DSML\s*[｜|]{1,2}/g;
/**
 * DSML 分隔符里**所有竖线的位置**（一个都不许被 A 类全角还原改写）。
 * ⭐ 2026-12-07 生产实证：上游 deepseek 自己会吐
 *   <｜DSML｜ …>（官方单竖线）、<｜｜DSML｜｜ …>（双全角）、<｜｜DSML｜| …>（混合）
 *   ⇒ 分隔符 = 1~2 个竖线（全角 ｜ / 半角 | 混着来），左右独立。
 *   改写任何一个都会让正则认不出 ⇒ **静默丢调用**（proto_broken 仍是 0）。
 */
function dsmlSeparatorBars(text: string): Set<number> {
  const bars = new Set<number>();
  DSML_SEP_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = DSML_SEP_RE.exec(text)) !== null) {
    for (let i = m.index; i < m.index + m[0].length; i++) {
      const c = text[i];
      if (c === FULLWIDTH_BAR || c === "|") bars.add(i);
    }
  }
  return bars;
}

export function normalizeProtoTokens(text: string): { text: string; n: number } {
  let n = 0;
  let out = "";
  const sepBars = dsmlSeparatorBars(text);
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (ch === FULLWIDTH_BAR) {
      // ⭐⭐ 2026-12-07：官方 DeepSeek DSML 的分隔符**本身就是全角**
      //    （dsml_token = "｜DSML｜"，encoding/encoding.py 原文）
      //    ⇒ A 类还原**不许碰它**（改了就把官方字节改坏，解析侧反而认不出）。
      //    实测：<｜DSML｜ calls> 被改成 <|DSML｜ calls> ⇒ 正则不匹配 ⇒ 静默丢调用。
      if (sepBars.has(i)) {
        out += ch;
        continue;
      }
      const prev = i > 0 ? text[i - 1] : "";
      const next = i + 1 < text.length ? text[i + 1] : "";
      if (prev === "<" || next === ">") {
        out += "|";
        n += 1;
        continue;
      }
    }
    out += ch;
  }
  return { text: out, n: n };
}

/** B 类：只补「内容可证完整」的收尾；只修末尾那一块；修不了就**原样返回** */
export function repairTrailingBlock(
  text: string,
): { text: string; fixedTags: number; closedArgs: number; closedBlocks: number } {
  const none = { text: text, fixedTags: 0, closedArgs: 0, closedBlocks: 0 };

  let lastEnd = -1;
  BLOCK_OPEN_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = BLOCK_OPEN_RE.exec(text)) !== null) {
    lastEnd = m.index + m[0].length;
  }
  if (lastEnd < 0) return none;

  const head = text.slice(0, lastEnd);
  const body = text.slice(lastEnd);
  if (BLOCK_CLOSE_RE.test(body)) return none; // 块本来就收尾了

  // ── 扫参数开标签（顺便把缺的尖括号补进 work）──
  const opens: { index: number; end: number; tag: string }[] = [];
  let work = "";
  let cursor = 0;
  let fixedTags = 0;
  ARG_OPEN_LOOSE_RE.lastIndex = 0;
  while ((m = ARG_OPEN_LOOSE_RE.exec(body)) !== null) {
    const matchEnd = m.index + m[0].length;
    const hasGt = body[matchEnd] === ">";
    const startInWork = work.length + (m.index - cursor);
    work += body.slice(cursor, matchEnd);
    work += ">";
    if (!hasGt) {
      fixedTags += 1;
      cursor = matchEnd;
    } else {
      cursor = matchEnd + 1;
    }
    const endInWork = work.length;
    opens.push({ index: startInWork, end: endInWork, tag: String(m[1]).toLowerCase() });
  }
  if (opens.length === 0) return none; // 没参数 ⇒ 补了也只会 arg_ambiguous，不修
  work += body.slice(cursor);

  const closes: { index: number; end: number }[] = [];
  ARG_CLOSE_RE.lastIndex = 0;
  while ((m = ARG_CLOSE_RE.exec(work)) !== null) {
    closes.push({ index: m.index, end: m.index + m[0].length });
  }

  // 每个参数开标签之后、下一个参数开标签之前必须有收尾
  const unclosed: number[] = [];
  for (let i = 0; i < opens.length; i++) {
    const from = opens[i].end;
    const to = i + 1 < opens.length ? opens[i + 1].index : work.length;
    const hit = closes.some((c) => c.index >= from && c.index < to);
    if (!hit) unclosed.push(i);
  }

  if (unclosed.length === 0) {
    // B1：参数全收尾，只缺块收尾；且最后一个收尾之后只能是空白
    let lastCloseEnd = -1;
    for (const c of closes) if (c.end > lastCloseEnd) lastCloseEnd = c.end;
    if (lastCloseEnd < 0) return none;
    if (pyStrip(work.slice(lastCloseEnd)) !== "") return none; // 收尾后还有正文 ⇒ 不修
    return { text: head + work + "</tool>", fixedTags: fixedTags, closedArgs: 0, closedBlocks: 1 };
  }

  if (unclosed.length > 1) return none;
  const i = unclosed[0];
  if (i !== opens.length - 1) return none; // ⛔ 中间的参数没收尾 ⇒ 内容边界不明

  // B2：最后一个参数的值必须能完整 parse 成 JSON（= 内容完整的证据）
  // ⚠️ 取值按「下一个参数开标签」截断（中间参数没收尾时不会把后面的参数吞进来）
  const valEnd = i + 1 < opens.length ? opens[i + 1].index : work.length;
  const value = pyStrip(work.slice(opens[i].end, valEnd));
  if (value === "") return none;
  let ok = false;
  try {
    const v = JSON.parse(value);
    ok = v !== null && typeof v === "object";
  } catch {
    ok = false;
  }
  if (!ok) return none;
  return {
    text: head + work + "</" + opens[i].tag + ">" + "</tool>",
    fixedTags: fixedTags,
    closedArgs: 1,
    closedBlocks: 1,
  };
}

/** 总入口：归一化总是做；补收尾由开关控制 */
export function repairAnswer(text: string, allowClose: boolean): RepairResult {
  const norm = normalizeProtoTokens(text);
  if (!allowClose) {
    return {
      text: norm.text, normalized: norm.n, fixedTags: 0, closedArgs: 0, closedBlocks: 0,
    };
  }
  const rep = repairTrailingBlock(norm.text);
  return {
    text: rep.text,
    normalized: norm.n,
    fixedTags: rep.fixedTags,
    closedArgs: rep.closedArgs,
    closedBlocks: rep.closedBlocks,
  };
}
