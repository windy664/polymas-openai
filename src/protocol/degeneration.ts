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
const OPEN_SRC = "<[ \\t]*" + JUNK + "DSML[^<>]*>";
const FRAG_SRC = JUNK + "DSML" + JUNK + "[ \\t]*>";

/** 单个无名闭合标签（含漏写一侧竖线的写法） */
const STRAY_CLOSER_RE = new RegExp(CLOSER_SRC, "g");

/** 退化记号 = 闭合标签 | 空开标签 | 无 < 残片（顺序不能改：先长后短，否则残片会吃掉闭合标签的前缀） */
const TOKEN_SRC = "(?:" + CLOSER_SRC + "|" + OPEN_SRC + "|" + FRAG_SRC + ")";
const STRAY_TOKEN_RE = new RegExp(TOKEN_SRC, "g");

/** 空开标签：`<｜DSML｜>` / `<｜DSML｜ >` / `<爪DSML>` —— 没有名字也没有属性 */
const BARE_OPEN_RE = new RegExp("^<[ \\t]*" + JUNK + "DSML" + JUNK + "[ \\t]*>$");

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
 * 把**孤儿**退化记号成片删掉（连带片内空白）。
 *
 * ⭐⭐ 2026-12-13 三次事故后改成「按嵌套深度判孤儿」，不再「连片就删」：
 *   合法调用的嵌套天然是 calls > invoke > parameter **三层** ⇒ 结尾就是 3 个连续闭合
 *   （实测：三层合法块被旧规则整片吃掉 3 个收口 ⇒ 解析判 native_truncated ⇒ 502）。
 *   ⇒ 现在只有「前面没有对应开标签」的收口（depth==0）才算孤儿；
 *     残片（没有 <，如 ｜DSML｜>）永远不会开深度 ⇒ 一律孤儿。
 *
 * @returns out = 清洗后的文本；n = **删掉的退化记号个数**（纪律③：吞掉必须能看见）
 */
export function collapseStrayClosers(text: string): { out: string; n: number } {
  if (!text || text.indexOf("DSML") < 0) return { out: text, n: 0 };
  const re = new RegExp(TOKEN_SRC, "g");
  const tokStart: number[] = [];
  const tokEnd: number[] = [];
  const tokKind: number[] = []; // 0 = 开标签, 1 = 闭合标签, 2 = 残片
  let m: RegExpExecArray | null;
  while ((m = re.exec(text)) !== null) {
    const s = m[0];
    tokStart.push(m.index);
    tokEnd.push(m.index + s.length);
    tokKind.push(s.startsWith("</") ? 1 : (s.startsWith("<") ? 0 : 2));
  }
  re.lastIndex = 0;
  if (!tokStart.length) return { out: text, n: 0 };

  // ① 先按「空白分隔的标签组」切：**组里含残片（没有 < 的 ｜DSML｜>）且 ≥3 个** ⇒ 整组删。
  //   理由：合法嵌套里不会出现残片；出现残片就说明上游在乱写（标签汤）。
  const deleted = new Uint8Array(tokKind.length);
  {
    let i = 0;
    while (i < tokKind.length) {
      let j = i;
      while (j + 1 < tokKind.length && /^[ \t\r\n]*$/.test(text.slice(tokEnd[j], tokStart[j + 1]))) j += 1;
      const size = j - i + 1;
      let frags = 0;
      let opens = 0;
      let bare = 0;
      for (let k = i; k <= j; k++) {
        if (tokKind[k] === 2) frags += 1;
        if (tokKind[k] === 0) {
          opens += 1;
          if (BARE_OPEN_RE.test(text.slice(tokStart[k], tokEnd[k]))) bare += 1;
        }
      }
      // ⭐⭐ 2026-12-13 15:30 用户实测的新形状：成片的**空开标签**（<｜DSML｜> / <｜DSML｜ calls> 交替，
      //   一个闭合都没有、也没有残片）—— 旧两条规则都抓不到。合法嵌套里的开标签都带名字或属性。
      const openSoup = size >= STRAY_CLOSER_MIN_RUN && opens === size && bare > 0;
      if ((size >= STRAY_CLOSER_MIN_RUN && frags > 0) || openSoup) {
        for (let k = i; k <= j; k++) deleted[k] = 1;
      }
      i = j + 1;
    }
  }

  // ② 剩下的按嵌套深度判孤儿：只有 depth == 0 的收口才算孤儿（合法三层嵌套的收口全在 depth>0）
  let depth = 0;
  for (let i = 0; i < tokKind.length; i++) {
    if (deleted[i]) continue;
    const k = tokKind[i];
    if (k === 0) { depth += 1; continue; }
    if (k === 1 && depth > 0) { depth -= 1; continue; }
    if (k === 1) deleted[i] = 2; // 2 = 孤儿收口（待成片判定）
  }

  const cuts: [number, number][] = [];
  {
    let i = 0;
    while (i < tokKind.length) {
      if (!deleted[i]) { i += 1; continue; }
      let j = i;
      while (j + 1 < tokKind.length && deleted[j + 1]
        && /^[ \t\r\n]*$/.test(text.slice(tokEnd[j], tokStart[j + 1]))) j += 1;
      const size = j - i + 1;
      // ① 的整组删除已经满足阈值；② 的孤儿组仍要求 ≥ STRAY_CLOSER_MIN_RUN
      const wholeGroup = deleted[i] === 1 && deleted[j] === 1;
      if (wholeGroup || size >= STRAY_CLOSER_MIN_RUN) {
        // 连带前面的空白一起删（与旧实现「(?:空白*标签){3,}」口径一致）
        let s = tokStart[i];
        while (s > 0 && /[ \t\r\n]/.test(text.charAt(s - 1))) s -= 1;
        cuts.push([s, tokEnd[j]]);
      }
      i = j + 1;
    }
  }
  if (!cuts.length) return { out: text, n: 0 };

  let out = "";
  let last = 0;
  let n = 0;
  for (const [s, e] of cuts) {
    out += text.slice(last, s);
    n += countStrayTokens(text.slice(s, e));
    last = e;
  }
  out += text.slice(last);
  return { out, n };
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
