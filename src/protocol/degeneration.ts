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

const BARS = "[\uFF5C|]{0,2}";
const CLOSER_SRC = "<\\/[ \\t]*" + BARS + "[ \\t]*DSML[ \\t]*" + BARS + "[ \\t]*>";

/** 单个无名闭合标签（`</｜DSML｜>` / `</|DSML|>` / `</｜DSML>` / `</DSML｜>` / `</DSML>`） */
const STRAY_CLOSER_RE = new RegExp(CLOSER_SRC, "g");

/** `STRAY_CLOSER_MIN_RUN` 个以上连写（中间允许空白/换行） */
const STRAY_RUN_RE = new RegExp("(?:[ \\t\\r\\n]*" + CLOSER_SRC + "){"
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

/**
 * 把**成片**的孤立闭合标签整片删掉（连带片内空白）。
 *
 * @returns out = 塌陷后的文本；n = **被删掉的标签个数**（纪律③：吞掉必须能看见）
 */
export function collapseStrayClosers(text: string): { out: string; n: number } {
  if (!text || text.indexOf("DSML") < 0) return { out: text, n: 0 };
  let n = 0;
  const out = text.replace(STRAY_RUN_RE, (m: string) => {
    n += countStrayClosers(m);
    return "";
  });
  return { out: n > 0 ? out : text, n };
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
