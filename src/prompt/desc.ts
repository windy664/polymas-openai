// desc.ts —— polymas_desc.py 的逐条移植（工具描述的约束感知压缩）
//
// ⭐ 判据独立：压缩器不认工具名，只认文本结构；这里只搬实现，不搬判据。
// ⚠️ 语义坑（逐条写在注释里，别再踩）：
//   ① Python 的 \b 是 **Unicode** 词边界 ⇒ 必须用 \p{L}\p{N}_ 显式复现
//   ② Python 的 \s 覆盖 \x1c-\x1f / \x85 / \u2028 等 ⇒ 用 PY_S_CLASS，不能用 JS 的 \s
//   ③ Python 的 $ 还匹配「结尾换行之前」⇒ 用 (?=\n?$)
//   ④ 正则量词在 Python 数**码点** ⇒ 带 u 标志
//   ⑤ re.split / sorted 的**稳定性**必须保住（JS sort 自 ES2019 起稳定）
//   ⑥ len() 数码点
import { PY_S_CLASS } from "../protocol/pyjson.ts";
import { PY_WORD_CLASS, PY_DOLLAR, pyLen, pySlice, pyStrip, pyRstrip, pyRstripChars, pyRfind, pyLastChar } from "./pystr.ts";

export const LEAD_CAP = 120;

const W = PY_WORD_CLASS;
const S = PY_S_CLASS;
const WB = "(?<!" + W + ")";
const WA = "(?!" + W + ")";

/** _STRONG（re.I） */
const STRONG_RE = new RegExp(
  WB +
    "(must(?: not)?|never|only|do not|don'?t|does not|doesn'?t|cannot|can'?t|" +
    "unavailable|not available|exactly|verbatim|raw|unique|" +
    "current year|read-only|fresh|ignore)" +
    WA,
  "iu",
);

/** _WEAK（re.I） */
const WEAK_RE = new RegExp(
  WB +
    "(required|requires?|unless|instead|prefer|fails?|failed|" +
    "no" + S + "+[a-z`]|not" + S + "+part" + S + "+of)" +
    WA,
  "iu",
);

/** _LITERAL（re.I） */
const LITERAL_RE = new RegExp(
  "`[^`]{1,40}`|" +
    WB + W + "{3,20}" + S + "*:" + S + "*(?:true|false|null)" + WA + "|" +
    "\\(" + S + "*Recommended" + S + "*\\)|" +
    "<[A-Za-z_][" + "\\p{L}\\p{N}_" + "-]{0,20}>",
  "iu",
);

/** _NAME_LIKE（⚠️ $ 换成 PY_DOLLAR） */
const NAME_LIKE_RE = new RegExp("^[A-Za-z][A-Za-z0-9_.-]{0,30}" + PY_DOLLAR, "u");

/** _LIST_LINE（⚠️ 非全局：test 不推进 lastIndex，replace 只替第一处） */
const LIST_LINE_RE = new RegExp("^" + S + "*(?:[-*+]" + S + "+|\\d+[.)]" + S + "+)", "u");

/** _SENT */
const SENT_RE = new RegExp("(?<=[.!?])" + S + "+(?=[A-Z\"'(`\\[])", "u");

/** _PARA */
const PARA_RE = new RegExp("\\n" + S + "*\\n", "u");

/** _ITEM_LABEL */
const ITEM_LABEL_RE = new RegExp("^([^:]{1,40}):", "u");

/** _split_clauses 的切分式 */
const CLAUSE_SPLIT_RE = new RegExp(";" + S + "+|\\." + S + "+", "u");

/** _EXAMPLE_PATTERNS（顺序敏感：先整段吃反引号，再吃括号，最后才吃裸文本） */
const EXAMPLE_RES: RegExp[] = [
  new RegExp(S + "*\\((?:e\\.g\\.|eg\\.|i\\.e\\.|for example)[^)]*\\)", "giu"),
  new RegExp(
    S + "+(?:such as|for example|e\\.g\\.|eg\\.|i\\.e\\.)(" + S + "+`[^`]+`)",
    "giu",
  ),
  new RegExp(
    S + "+(?:such as|for example|e\\.g\\.|eg\\.|i\\.e\\.)" + S + "+[^,.;]*[.,;]?",
    "giu",
  ),
];

const CLEAN_WS_RE = new RegExp(S + "{2,}", "gu");
const CLEAN_PUNCT_RE = new RegExp(S + "+([.,;:])", "gu");

//: 优先级（越大越先保留）
export const P_FACT = 45;
export const P_STRONG = 80;
export const P_LITERAL = 70;
export const P_CATALOG_LABEL = 65;
export const P_CATALOG_HEAD = 60;
export const P_WEAK = 50;
export const P_LIST_PROSE = 20;
export const P_LIST_BODY = 15;

/** TIERS（frozenset ⇒ 用 Set；P_FACT 那层要按引用比较） */
const TIER_STRONG = new Set([P_STRONG]);
const TIER_LITERAL = new Set([P_LITERAL, P_CATALOG_LABEL, P_CATALOG_HEAD]);
const TIER_WEAK = new Set([P_WEAK]);
const TIER_FACT = new Set([P_FACT]);
const TIER_LIST_PROSE = new Set([P_LIST_PROSE]);
const TIERS: Set<number>[] = [TIER_STRONG, TIER_LITERAL, TIER_WEAK, TIER_FACT, TIER_LIST_PROSE];

export type DescUnit = { kind: string; text: string; prio: number };
export type DescSeg = { lead: string; units: DescUnit[] };

/** _clean_example：去掉「举例尾巴」 */
export function cleanExample(text: string): string {
  let out = text;
  for (const re of EXAMPLE_RES) out = out.replace(re, " ");
  out = pyStrip(out.replace(CLEAN_WS_RE, " "));
  // ⭐ 去掉标点前的空格（"preserve bracket notation ." ⇒ "…notation."）
  out = out.replace(CLEAN_PUNCT_RE, "$1");
  return pyStrip(out);
}

/** _truncate_words：按词边界截断（不切半个单词）；优先切在逗号/冒号处 */
export function truncateWords(text: string, limit: number): string {
  if (limit <= 0) return "";
  if (pyLen(text) <= limit) return text;
  let cut = pySlice(text, 0, limit);
  for (const sep of [", ", ": ", "; "]) {
    const p = pyRfind(cut, sep);
    if (p > limit * 0.5) return pyRstripChars(pySlice(cut, 0, p), " ,;:.—-") + "…";
  }
  const sp = pyRfind(cut, " ");
  if (sp > limit * 0.6) cut = pySlice(cut, 0, sp);
  return pyRstripChars(cut, " ,;:.—-") + "…";
}

/** _split_clauses：长约束句 → 子句 */
export function splitClauses(sent: string): string[] {
  const parts = sent
    .split(CLAUSE_SPLIT_RE)
    .map((p) => pyStrip(p))
    .filter((p) => p !== "");
  if (parts.length <= 1) return [sent];
  const keep = parts.filter(
    (p) => STRONG_RE.test(p) || WEAK_RE.test(p) || LITERAL_RE.test(p),
  );
  return keep.length ? keep : [sent];
}

/** _classify：按内容给一句/一条定优先级（0 = 没有硬标记） */
export function classify(text: string): number {
  if (STRONG_RE.test(text)) return P_STRONG;
  if (LITERAL_RE.test(text)) return P_LITERAL;
  if (WEAK_RE.test(text)) return P_WEAK;
  return 0;
}

/** _item_label ⇒ [label, is_name] */
export function itemLabel(body: string): [string, boolean] {
  const m = ITEM_LABEL_RE.exec(body);
  if (m) {
    const cand = pyStrip(m[1]);
    if (NAME_LIKE_RE.test(cand)) return [cand, true];
  }
  return [truncateWords(body, 44), false];
}

/** _render_lead */
export function renderLead(seg: DescSeg): string {
  return seg.lead || "";
}

/** _sentences：把单元拼成读得通的句子（缺句号就补上） */
export function sentences(parts: string[]): string[] {
  const out: string[] = [];
  for (const p of parts) {
    let t = pyStrip(p);
    if (!t) continue;
    if (!".!?:;".includes(pyLastChar(t))) t += ".";
    out.push(t);
  }
  return out;
}

/** segment：把描述切成结构单元（纯结构，不看工具名） */
export function segment(desc: string): DescSeg {
  const out: DescSeg = { lead: "", units: [] };
  if (typeof desc !== "string" || !pyStrip(desc)) return out;
  const units: DescUnit[] = [];
  const paras = desc.split(PARA_RE).filter((p) => pyStrip(p) !== "");
  for (let pi = 0; pi < paras.length; pi++) {
    const para = paras[pi];
    const lines = para.split("\n").filter((ln) => pyStrip(ln) !== "");
    const listHits = lines.filter((ln) => LIST_LINE_RE.test(ln)).length;
    const listy = lines.length >= 2 && listHits >= Math.max(2, lines.length - 1);
    if (listy) {
      // 先看这一块是不是「枚举清单」（项都是 `名字: 说明`）
      const bodies = lines
        .filter((ln) => LIST_LINE_RE.test(ln))
        .map((ln) => pyStrip(ln.replace(LIST_LINE_RE, "")));
      const named = bodies.filter((b) => itemLabel(b)[1]).length;
      const catalog = bodies.length > 0 && named >= Math.max(1, Math.floor(bodies.length / 2));
      const head = LIST_LINE_RE.test(lines[0]) ? "" : lines[0];
      // ⭐ 列表块的首行常常就是 lead ⇒ 首行要拆开：前半当 lead，后半当列表头
      let headRest = head;
      if (head && pi === 0 && !out.lead) {
        const sents = head
          .split(SENT_RE)
          .map((s) => pyStrip(s))
          .filter((s) => s !== "");
        out.lead = truncateWords(sents.length ? sents[0] : "", LEAD_CAP);
        headRest = pyStrip(sents.slice(1).join(" "));
      }
      if (catalog && bodies.length) {
        const labels = bodies.map((b) => itemLabel(b)[0]);
        let prefix = headRest;
        if (prefix && !pyRstrip(prefix).endsWith(":")) prefix += ":";
        const merged = (prefix ? prefix + " " : "") + labels.join(", ");
        units.push({ kind: "catalog", text: merged, prio: P_CATALOG_HEAD });
      } else if (headRest) {
        units.push({ kind: "list_head", text: pyStrip(headRest), prio: P_LIST_PROSE });
      }
      for (const body of bodies) {
        const [label, isName] = itemLabel(body);
        const prio = classify(body);
        if (isName) {
          if (!catalog) units.push({ kind: "catalog_label", text: label, prio: P_CATALOG_LABEL });
          if (prio) units.push({ kind: "list_constraint", text: body, prio });
        } else if (prio) {
          units.push({ kind: "list_constraint", text: body, prio });
        } else {
          units.push({ kind: "list_prose", text: body, prio: P_LIST_PROSE });
        }
        units.push({ kind: "list_body", text: body, prio: P_LIST_BODY });
      }
      continue;
    }
    const sents = pyStrip(para)
      .split(SENT_RE)
      .map((s) => pyStrip(s))
      .filter((s) => s !== "");
    for (let si = 0; si < sents.length; si++) {
      const s = sents[si];
      if (pi === 0 && si === 0) {
        out.lead = truncateWords(s, LEAD_CAP);
        continue;
      }
      const cleaned = cleanExample(s);
      const prio = classify(s);
      if (!prio) {
        units.push({ kind: "fact", text: cleaned, prio: P_FACT });
        continue;
      }
      if (pyLen(cleaned) > 170) {
        for (const cl of splitClauses(cleaned)) {
          units.push({ kind: "constraint", text: cl, prio });
        }
      } else {
        units.push({ kind: "constraint", text: cleaned, prio });
      }
    }
  }
  out.units = units;
  return out;
}

/** compress_all：压缩一整批描述（总长度 ≤ total_budget；约束原子；分层预算） */
export function compressAll(descs: string[], totalBudget: number): string[] {
  const segs = descs.map((d) => segment(d));
  const n = segs.length;
  if (n === 0) return [];
  const leads = segs.map((s) => renderLead(s));
  const leadTotal = leads.reduce((a, x) => a + pyLen(x), 0);
  if (leadTotal > totalBudget) {
    // 连 lead 都放不下 ⇒ 按比例压（极端情况）
    const scale = totalBudget / Math.max(1, leadTotal);
    return leads.map((l) =>
      l ? [truncateWords(l, Math.max(8, Math.trunc(pyLen(l) * scale)))].join(" ") : "",
    );
  }

  const unitsPer: DescUnit[][] = segs.map((seg) =>
    seg.units.filter((u) => u.kind !== "list_body" && u.text !== ""),
  );
  const parts: string[][] = leads.map((l) => (l ? [l] : []));
  const picked: number[][] = [];
  for (let i = 0; i < n; i++) picked.push([]);
  let remaining = totalBudget - leadTotal;

  for (const tier of TIERS) {
    const tierUnits: number[][] = [];
    const demand: number[] = [];
    for (const us of unitsPer) {
      const idxs: number[] = [];
      for (let i = 0; i < us.length; i++) if (tier.has(us[i].prio)) idxs.push(i);
      tierUnits.push(idxs);
      demand.push(idxs.reduce((a, i) => a + pyLen(us[i].text) + 1, 0));
    }
    const totalDemand = demand.reduce((a, b) => a + b, 0);
    if (totalDemand <= 0 || remaining <= 0) continue;
    const tierBudget = Math.min(remaining, totalDemand);
    const share: number[] = [];
    for (let i = 0; i < n; i++) share.push(0);
    let extra = tierBudget;
    for (let i = 0; i < n; i++) {
      const take = Math.trunc((tierBudget * demand[i]) / totalDemand);
      share[i] = take;
      extra -= take;
    }
    // ⚠️ 稳定排序（按 -demand 升序 = demand 降序）
    const order: number[] = [];
    for (let i = 0; i < n; i++) order.push(i);
    order.sort((a, b) => demand[b] - demand[a]);
    let k = 0;
    while (extra > 0 && order.length) {
      share[order[k % order.length]] += 1;
      extra -= 1;
      k += 1;
    }
    for (let i = 0; i < n; i++) {
      if (!tierUnits[i].length) continue;
      let used = parts[i].reduce((a, p) => a + pyLen(p), 0);
      // ⚠️ 上限 = 当前已用 + 本层分到的额度（不是 lead 长度 + 额度）
      const cap = used + share[i];
      let idxs = tierUnits[i];
      if (tier === TIER_FACT) {
        idxs = idxs.slice().sort((a, b) => pyLen(unitsPer[i][a].text) - pyLen(unitsPer[i][b].text));
      }
      for (const j of idxs) {
        const c = pyLen(unitsPer[i][j].text) + 1;
        if (used + c > cap) continue;
        picked[i].push(j);
        used += c;
      }
    }
    remaining -= tierBudget;
  }

  // ⭐⭐ 按**文档顺序**输出（不是按层顺序！）
  for (let i = 0; i < n; i++) {
    for (const j of picked[i].slice().sort((a, b) => a - b)) {
      parts[i].push(unitsPer[i][j].text);
    }
  }
  return parts.map((p) => sentences(p).join(" "));
}

// ── ⭐ 触发条件保底（2026-12-06 full 冒烟 O5/O6/O7 的根因）──────────────

/** 压缩后每个工具描述的保底字数（码点） */
export const DESC_MIN_CHARS = 220;

/** 触发词：命中即视为「什么时候该用」句。⚠️ 不认工具名，只认文本结构。 */
const TRIGGER_WORDS = [
  "when", "if you", "use it", "proactively", "in doubt", "ask the user",
  "clarify", "ambiguous", "prefer", "must",
  "当", "需要", "必须", "如果", "不确定",
];

/** 按句切分（英文 .!? / 中文句号 + 空白，或换行） */
function splitSentences(text: string): string[] {
  const out: string[] = [];
  for (const chunk of text.split(/\n+/)) {
    // ⚠️ 不在「数字 + 点」后面切（否则 "1. Gather ..." 会被切成 "1." + "Gather ..."）
    for (const p of chunk.split(/(?<=[.!?。！？])(?<!\d\.)\s+/)) {
      const s = pyStrip(p);
      if (s) out.push(s);
    }
  }
  return out;
}

function hasTrigger(s: string): boolean {
  const low = s.toLowerCase();
  return TRIGGER_WORDS.some((w) => low.includes(w));
}

/**
 * 压缩后补回「触发条件」，直到描述 ≥ minChars。
 * · 只补**压缩结果里还没有**的句子 ⇒ 不重复；
 * · 先补含触发词的句子，再按原文顺序补其余；
 * · 已经 ≥ minChars ⇒ 原样返回（一个字都不动）。
 */
export function keepTrigger(orig: string, compressed: string, minChars: number = DESC_MIN_CHARS): string {
  if (!orig || pyLen(compressed) >= minChars) return compressed;
  const cands = splitSentences(orig).filter((s) => {
    const head = pySlice(s, 0, Math.min(24, pyLen(s)));
    return head !== "" && !compressed.includes(head);
  });
  const first = cands.filter(hasTrigger);
  const rest = cands.filter((s) => !hasTrigger(s));
  let out = compressed;
  for (const s of first.concat(rest)) {
    if (pyLen(out) >= minChars) break;
    out = pyStrip(out) + " " + s;
  }
  return out;
}
