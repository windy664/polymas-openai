#!/usr/bin/env node
// tools/gen_protocol_degeneration_vectors.mjs
//
// protocol/degeneration 层的期望表（**由 TS 实现产出**）。
//
// 这一层是「上游退化输出（成片孤立闭合标签 / 标签汤）的塌陷与熔断」，
// 形状全是事故里实测出来的（闭合/空开/残片/夹垃圾字/合法三层嵌套）。
// 直接 import 生产在跑的 src/protocol/degeneration.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import * as d from "../src/protocol/degeneration.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/protocol_degeneration_vectors.json", import.meta.url);

// 全角竖线是 U+FF5C；DSML 字面量用转义写，避免源码里出现完整标签行。
const V = "\uFF5C";
const D = V + "DSML" + V;
const C = "</" + D + ">";
const C2 = "</DSML>";
const O = "<" + D + ">";
const OA = "<" + D + " calls>";
const F = D + ">";
const FA = "x" + D + ">";
const JUNKCLOSE = "</" + "爪" + "DSML" + "爪" + ">";

const rep = (s, n) => s.repeat(n);

// ── 1) countStrayClosers ───────────────────────────────────────────────
const COUNT = [
  "",
  "hello",
  "DSML",
  C,
  rep(C, 2),
  rep(C, 3),
  C2,
  JUNKCLOSE,
  "</" + V + "DSML>",
  "</DSML" + V + ">",
  "Use " + C + " to close",
  O,
  OA,
  F,
  C + O + C + F,
];
const counts = COUNT.map((s) => ({ input: s, expect: d.countStrayClosers(s) }));

// ── 2) collapseStrayClosers ────────────────────────────────────────────
const COLLAPSE = [
  { label: "无 DSML", input: "plain text" },
  { label: "空串", input: "" },
  { label: "单个孤儿闭合", input: "a" + C + "b" },
  { label: "两个孤儿闭合", input: rep(C, 2) },
  { label: "三个孤儿闭合", input: rep(C, 3) },
  { label: "三个孤儿闭合带换行", input: C + "\n" + C + "\n" + C },
  { label: "三个孤儿闭合带前导空白", input: "x  " + rep(C, 3) },
  { label: "合法三层嵌套", input: OA + "<" + V + "DSML" + V + " invoke name=\"w\">" + O + "参数</" + V + "DSML" + V + " parameter></" + V + "DSML" + V + " invoke>" + C },
  { label: "合法三层 + 一个真孤儿", input: OA + O + "</" + V + "DSML" + V + " invoke>" + C + " tail " + rep(C, 3) },
  { label: "标签汤（闭合/空开/闭合/残片）", input: [C, OA, C, F, C, O, C, F].join("\n") },
  { label: "残片组", input: [F, FA, F].join(" ") },
  { label: "两个残片不删", input: [F, F].join(" ") },
  { label: "成片空开标签", input: [O, OA, O].join("\n") },
  { label: "两个空开标签不删", input: [O, OA].join(" ") },
  { label: "夹垃圾字的闭合", input: rep(JUNKCLOSE, 3) },
  { label: "正文打断连片", input: C + " words " + C + " more " + C },
  { label: "星平面正文", input: "🙂" + rep(C, 3) + "😀" },
  { label: "单侧竖线", input: rep("</" + V + "DSML>", 3) },
  { label: "混入合法词", input: "calls invoke parameter " + rep(C, 3) + " done" },
  { label: "闭合后接正文", input: rep(C, 3) + "tail" },
  { label: "只有闭合但不连片", input: C + " " + C + " " + C + " " + C },
  { label: "非 ASCII 空白不算分隔", input: C + "\u00A0" + C + "\u00A0" + C },
  { label: "两个闭合加一个带属性空开", input: [C, C, OA].join("\n") },
];
const collapse = COLLAPSE.map((c) => {
  const r = d.collapseStrayClosers(c.input);
  return { label: c.label, input: c.input, expect: { out: r.out, n: r.n } };
});

// ── 3) NativeLoopGuard ─────────────────────────────────────────────────
const GUARDS = [
  { limit: 5, chunks: [rep(C, 2), rep(C, 2), rep(C, 2)] },
  { limit: 5, chunks: [rep(C, 1), "no dsml", rep(C, 1)] },
  { limit: 0, chunks: [rep(C, 3)] },
  { limit: 3, chunks: [rep(C, 2), ""] },
  { limit: 3, chunks: ["nothing", rep(C, 3), rep(C, 99)] },
  { limit: 10, chunks: [rep(C, 9), rep(C, 2)] },
];
const guards = GUARDS.map((g) => {
  const loop = new d.NativeLoopGuard(g.limit);
  const steps = g.chunks.map((ch) => {
    const tripped = loop.scan(ch);
    return { tripped: tripped, seen: loop.seen };
  });
  return { limit: g.limit, chunks: g.chunks, steps: steps };
});

const doc = {
  counts: counts,
  collapse: collapse,
  guards: guards,
  consts: { STRAY_CLOSER_MIN_RUN: d.STRAY_CLOSER_MIN_RUN, LOOP_TRIP_CLOSERS: d.LOOP_TRIP_CLOSERS },
};

const body = JSON.stringify(doc, null, 2) + "\n";

if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("protocol_degeneration 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: counts=" + counts.length + " collapse=" + collapse.length +
  " guards=" + guards.length,
);
