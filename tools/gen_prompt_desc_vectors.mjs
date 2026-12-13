#!/usr/bin/env node
// tools/gen_prompt_desc_vectors.mjs
//
// prompt/desc 层的期望表（**由 TS 实现产出**）。
//
// 这一层是「约束感知压缩」：分词/切句/优先级/分层预算，全是文本结构判断，
// 读代码推出来的期望和真跑一遍经常不是一回事（词边界、Python 空白、稳定排序）
// ⇒ 直接 import 生产在跑的 src/prompt/desc.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import * as d from "../src/prompt/desc.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_desc_vectors.json", import.meta.url);

const seg2json = (s) => ({
  lead: s.lead,
  units: s.units.map((u) => ({ kind: u.kind, text: u.text, prio: u.prio })),
});

// ── 1) cleanExample ────────────────────────────────────────────────────
const CLEAN = [
  "Use the path. (e.g. /tmp/x) Keep it raw.",
  "Accepts values such as `foo` and `bar`.",
  "Set the flag for example the first one, then continue.",
  "This is i.e. a thing.",
  "a  b\tc\n\nd",
  "preserve bracket notation .",
  "no examples here",
  "",
  "  padded  ",
  "multi (for example x) and (i.e. y)",
  "such as\n`x` and such as `y`",
];
const clean = CLEAN.map((s) => ({ input: s, expect: d.cleanExample(s) }));

// ── 2) truncateWords ───────────────────────────────────────────────────
const TRUNC = [
  "The file path, then more words here",
  "Key: value and a long tail after it",
  "Short",
  "alpha beta gamma delta epsilon zeta eta theta",
  "a,b:c;d e f g h i j k",
  "必须保留原文，换行、引号、反斜杠都不用转义。",
];
const trunc = [];
for (const s of TRUNC) {
  for (const lim of [0, 1, 5, 10, 20, 40]) {
    trunc.push({ input: s, limit: lim, expect: d.truncateWords(s, lim) });
  }
}

// ── 3) splitClauses / classify / itemLabel / sentences ─────────────────
const CLAUSES = [
  "This must be raw; never escape it. Use it exactly.",
  "alpha; beta; gamma",
  "No strong markers here; just prose. More prose.",
  "Must `exact` value; otherwise fail.",
  "required; unless stated; no details",
];
const clauses = CLAUSES.map((s) => ({ input: s, expect: d.splitClauses(s) }));

const CLASSIFY = [
  "You must keep it verbatim",
  "It is required unless told otherwise",
  "Use `raw` here",
  "The object is true: name",
  "Just a normal sentence",
  "xmustword",
  "mustard is yellow",
  "必须must",
  "not available right now",
  "not part of the list",
  "no details given",
  "(Recommended)",
  "Current year is important",
];
const classify = CLASSIFY.map((s) => ({ input: s, expect: d.classify(s) }));

const LABELS = [
  "path: The file path",
  "a.b-c_d: desc",
  "has space: desc",
  ": leading colon",
  "1. numbered item",
  "x".repeat(45),
  "verylongname".repeat(5),
  "no colon at all",
  "k:",
  "  name  :  desc",
];
const label = LABELS.map((s) => {
  const r = d.itemLabel(s);
  return { input: s, expect: [r[0], r[1]] };
});

const SENT_IN = [
  ["a", "b", "c."],
  ["already.", "with:", "punct;"],
  ["", "  ", "x!"],
  ["end", "no punct"],
];
const sent = SENT_IN.map((p) => ({ input: p, expect: d.sentences(p) }));

// ── 4) segment ─────────────────────────────────────────────────────────
const SEGS = [
  "Reads a file. The path must be absolute; never relative.",
  "Writes content to a file. The content must be raw. (e.g. `hello`) Then close it.",
  "A long constraint sentence that goes on and on and on and must be split; because it exceeds the one hundred and seventy character limit for a single unit, and it also contains another clause after the semicolon that is strong.",
  "Network access. Options:\n- host: The host name, must be set\n- port: The port number, required\n- flag: Optional toggle",
  "Tools:\n1. read: Reads files\n2. write: Writes files",
  "A summary paragraph. Another sentence here.\n\nA second paragraph with details.",
  "",
  "   \n\n  ",
  "Header line before the list:\n- alpha: first thing\n- beta: second thing\n- gamma",
  "中文描述。必须保留原文；不要转义。第二句是事实。",
  "List with prose:\n- just some words here\n- more words without labels",
  "Bullets:\n+ alpha: first thing\n+ beta: second thing",
  "Para line here\n- only one bullet\nplain closing line",
  "Mixed list:\n- alpha: first thing\n- beta: second thing\n- just prose here",
  "Single line lead\n- a: b",
  "First. Second must be raw.\nThird paragraph.",
];
const segment = SEGS.map((s) => ({ input: s, expect: seg2json(d.segment(s)) }));

// ── 5) compressAll ─────────────────────────────────────────────────────
const DESCS = [
  "Reads a file from disk. The path must be absolute; never relative. Returns raw bytes.",
  "Writes content to a file. The content must be raw. Options:\n- path: The target path, required\n- content: The raw content, required",
  "Search the repo. Use it when the user asks about code. (e.g. `TODO`) Prefer exact matches.",
  "Network access. Options:\n- host: The host name, must be set\n- port: The port number, required\n- flag: Optional toggle",
  "A normal helper with no constraints. It does a thing and returns a value.",
];
const compress = [];
for (const budget of [0, 10, 40, 120, 300, 800, 5000]) {
  compress.push({ budget: budget, input: DESCS, expect: d.compressAll(DESCS, budget) });
}
compress.push({ budget: 5, input: [], expect: d.compressAll([], 5) });
compress.push({ budget: 5, input: [""], expect: d.compressAll([""], 5) });

// 细粒度预算：钉住「每层额度 +1」这类 off-by-one 与事实层排序
const FACTS = [
  "Helper. AA. A much longer fact sentence that should not fit when the budget is tight. Short fact. Medium fact here.",
  "Other. Short. A very long fact sentence here. Another medium one.",
  "Third helper. Tiny. This sentence is quite long and should be dropped first. Mid length sentence.",
];
for (let b = 20; b <= 300; b += 2) {
  compress.push({ budget: b, input: FACTS, expect: d.compressAll(FACTS, b) });
}
for (let b = 60; b <= 420; b += 2) {
  compress.push({ budget: b, input: DESCS, expect: d.compressAll(DESCS, b) });
}

// ── 6) keepTrigger ─────────────────────────────────────────────────────
const ORIG = "Reads a file. Use it when you need bytes. The path must be absolute. Never use a relative path. Returns the raw content.";
const KEEP = [
  { orig: ORIG, compressed: "Reads a file.", min: 220 },
  { orig: ORIG, compressed: "Reads a file.", min: 50 },
  { orig: ORIG, compressed: ORIG, min: 220 },
  { orig: "", compressed: "x", min: 220 },
  { orig: "当用户需要时必须先询问。第二句。第三句。", compressed: "短。", min: 220 },
  { orig: "One. Two. Three. Four.", compressed: "One.", min: 10 },
];
const keep = KEEP.map((c) => ({
  orig: c.orig,
  compressed: c.compressed,
  min: c.min,
  expect: d.keepTrigger(c.orig, c.compressed, c.min),
}));

const doc = {
  clean: clean,
  trunc: trunc,
  clauses: clauses,
  classify: classify,
  labels: label,
  sentences: sent,
  segment: segment,
  compress: compress,
  keep: keep,
  consts: { LEAD_CAP: d.LEAD_CAP, DESC_MIN_CHARS: d.DESC_MIN_CHARS },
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
    console.error("prompt_desc 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: clean=" + clean.length + " trunc=" + trunc.length +
  " clauses=" + clauses.length + " classify=" + classify.length +
  " labels=" + label.length + " sentences=" + sent.length +
  " segment=" + segment.length + " compress=" + compress.length +
  " keep=" + keep.length,
);
