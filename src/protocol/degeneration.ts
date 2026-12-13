// degeneration.ts —— 上游**退化输出**（成片孤立原生闭合标签）的塌陷与熔断（2026-12-13）
//
// ⭐ 事故形状（2026-12-13 用户报）：上游吐**无限的** `</｜DSML｜>`：
//     </｜DSML｜></｜DSML｜></｜DSML｜>…（成百上千个，无名闭合标签）
//
// ⭐⭐ 为什么旧的兜底完全挡不住（本文件写之前实测 18000 个标签）：
//   native.ts 的 scanDsml 只认「块 / 信封 span」：
//     · 无名闭合标签 `</｜DSML｜>` 只有在**有 pOpen / inv 在飞**时才收口；
//     · 通篇只有闭合标签 ⇒ 没有 invoke、没有外层 <calls> ⇒ **一个 span 都不产生**；
//     ⇒ stripNativeEnvelopes 返回 n=0、文本原样 ⇒ parseAgentReplySafe 判 kind=text
//     ⇒ stream.ts / chat.ts 把这一大坨当**正文**发给客户端
//     ⇒ 客户端存进历史 ⇒ 下一轮作为 [助手] 再喂回上游 ⇒ **自我强化**（正是生产里越滚越大的原因）。
//
// ⇒ 两侧都要处理：
//   ① **出口侧**（stream.ts / chat.ts）：成片孤立闭合标签就地塌陷，绝不进正文；
//      连续到阈值就**熔断**（停止读上游）——真·无限流不会把请求挂死。
//   ② **入口侧**（native.ts::stripNativeEnvelopes）：入站历史同样塌陷 ⇒ 毒饵不回流。
//
// ⚠️ 阈值为什么是 3：合法答复里 `</｜DSML｜>`（无名缩写收口）只会零星出现（实证一条至多几个），
//    连续 3 个以上只可能是退化；正文里「提到」`</DSML>` 这种也不会连写 3 个。
// ⚠️ 分隔符照 native.ts 的兼容面：两侧各 0~2 个全角/半角竖线（上游会漏写一侧）。
// ⛔ 纪律⑦：塌陷**不留任何标记**（网关账目不进客户端对话流），只进日志。

/** 连写多少个孤立闭合标签才算「成片」⇒ 塌陷 */
export const STRAY_CLOSER_MIN_RUN = 3;

/** 累计数到多少个孤立闭合标签 ⇒ 熔断（停止读上游） */
export const LOOP_TRIP_CLOSERS = 512;

/**
 * 「垃圾字符」：夹在 </ 与 DSML 之间、或 DSML 与 > 之间的东西。
 * ⭐⭐ 2026-12-13 用户发现的新变体：</爪DSML>（模型把某个字塞进去，即 </(文字)DSML>）。
 *   实证形状：</爪DSML> / <爪DSML> / 爪DSML>。
 * ⇒ 允许 0~4 个「非空白、非尖括号」字符（全角竖线也算在内），三种退化记号共用同一套；
 *   合法标签（<invoke> / <calls> / </invoke>）里根本没有 DSML 字样 ⇒ 不受影响。
 */
const JUNK = "[^<>\\s]{0,4}";
const CLOSER_SRC = "<\\/[ \\t]*" + JUNK + "DSML" + JUNK + "[ \\t]*>";

/**
 * ⭐⭐ 2026-12-13 二次事故的真形状：退化不是清一色闭合标签，而是「标签汤」。
 *   实证（客户端历史里那条 assistant 消息，7,490 字里 352 个）：
 *     [闭合] [空开标签 calls] [闭合] [残片 ｜DSML｜>] 交替出现，换行分隔
 *   两种残片旧规则一个都抓不到（旧规则只认闭合标签，且中间只许空白）：
 *     · 空的开标签： <｜DSML｜> / <｜DSML｜ calls>
 *     · 连 < 都丢了的碎片： ｜DSML｜> / |DSML|> / DSML｜>
 *   ⇒ 三种都算退化记号，连片 ≥3 个整片删；有正文打断就不算连片（合法块不受影响）。
 */
const OPEN_FRAG_SRC = "<[ \\t]*" + JUNK + "DSML" + JUNK + "[ \\t]*[A-Za-z_]{0,10}[ \\t]*>";
const FRAG_SRC = JUNK + "DSML" + JUNK + "[ \\t]*>";

/** 单个无名闭合标签（含漏写一侧竖线的写法） */
const STRAY_CLOSER_RE = new RegExp(CLOSER_SRC, "g");

/** 退化记号 = 闭合标签 | 空开标签 | 无 < 残片（顺序不能改：先长后短，否则残片会吃掉闭合标签的前缀） */
const TOKEN_SRC = "(?:" + CLOSER_SRC + "|" + OPEN_FRAG_SRC + "|" + FRAG_SRC + ")";
const STRAY_TOKEN_RE = new RegExp(TOKEN_SRC, "g");

/** STRAY_CLOSER_MIN_RUN 个以上连写（记号之间允许空白/换行） */
const STRAY_RUN_RE = new RegExp("(?:[ \\t\\r\\n]*" + TOKEN_SRC + "){"
  + String(STRAY_CLOSER_MIN_RUN) + ",}", "g");

/** 数一段文本里有多少个孤立闭合标签（只数，不改） */
export function countStrayClosers(text: string): number {
  if (!text || text.indexOf("DSML") < 0) return 0;
  STRAY_CLOSER_RE.lastIndex = 0;
  let n = 0;
  while (STRAY_CLOSER_RE.exec(text) !== null) n++;
  STRAY_CLOSER_RE.lastIndex = 0;
  return n;
}

/** 数一段文本里有多少个退化记号（闭合标签 + 残片） */
function countStrayTokens(text: string): number {
  STRAY_TOKEN_RE.lastIndex = 0;
  let n = 0;
  while (STRAY_TOKEN_RE.exec(text) !== null) n++;
  STRAY_TOKEN_RE.lastIndex = 0;
  return n;
}

/**
 * 把**成片**的退化记号整片删掉（连带片内空白）。
 *
 * @returns out = 塌陷后的文本；n = **被删掉的退化记号个数**（闭合标签 + 残片；
 *          纯闭合标签连片时与旧口径完全相同 ⇒ 历史判据不用改）
 */
export function collapseStrayClosers(text: string): { out: string; n: number } {
  if (!text || text.indexOf("DSML") < 0) return { out: text, n: 0 };
  let n = 0;
  const out = text.replace(STRAY_RUN_RE, (m: string) => {
    n += countStrayTokens(m);
    return "";
  });
  return n > 0 ? { out, n } : { out: text, n: 0 };
}

/**
 * 熔断器：边收边数，累计到 `limit` 就 tripped ⇒ 调用方 **停止读上游**。
 * ⚠️ 只数不塌陷（塌陷由 collapseStrayClosers 做），所以两条流式路径都能共用。
 */
export class NativeLoopGuard {
  /** 累计数到的孤立闭合标签数 */
  seen = 0;
  /** 到阈值了：上游在退化输出，别再等它 */
  tripped = false;
  private readonly limit: number;

  constructor(limit: number = LOOP_TRIP_CLOSERS) {
    this.limit = limit > 0 ? limit : LOOP_TRIP_CLOSERS;
  }

  /** 数一个 chunk；返回 tripped */
  scan(chunk: string): boolean {
    if (this.tripped) return true;
    if (!chunk || chunk.indexOf("DSML") < 0) return false;
    this.seen += countStrayClosers(chunk);
    if (this.seen >= this.limit) this.tripped = true;
    return this.tripped;
  }
}
