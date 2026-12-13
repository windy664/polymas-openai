#!/usr/bin/env node
// tools/gen_prompt_pystr_vectors.mjs
//
// prompt/pystr 层的期望表（**由 TS 实现产出**）。
//
// 这一层全是「Python 语义在 JS 里的模拟」：码点 vs 码元、Python 空白 vs JS 空白、
// int()/float() 的严格程度。读代码推出来的期望和真跑一遍经常不是一回事。
//
// ⚠️ 表里不放孤立代理项：JSON 的 \uD800 不是合法 UTF-8，serde_json 会拒绝，
//    Rust 的 &str 也存不下。这类输入的 TS 行为写进 §9.5.27，不靠判据覆盖。
import { readFileSync, writeFileSync } from "node:fs";
import * as ps from "../src/prompt/pystr.ts";
import { PyDict, PyNum } from "../src/protocol/pyjson.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_pystr_vectors.json", import.meta.url);

// 码点/码元、四种 Python 空白、控制字符、星平面
const STRS = [
  "",
  "abc",
  "  abc  ",
  "\t\n\v\f\r abc \t\n",
  "\u001c\u001d\u001e\u001fabc\u001f",
  "\u0085nel\u0085",
  "\ufeffbom",
  "\u00a0nbsp\u3000全角 ",
  "必须must",
  "a\u0301b",
  "𠮷野家",
  "🙂🙂",
  "a𠮷b",
  "𠮷",
  "x𠮷",
  "line1\nline2\n",
];

const unary = STRS.map((s) => ({
  s: s,
  len: ps.pyLen(s),
  strip: ps.pyStrip(s),
  lstrip: ps.pyLstrip(s),
  rstrip: ps.pyRstrip(s),
}));

// 正负下标、越界、start >= end
const SLICE_CASES = [
  [0, null],
  [0, 3],
  [1, null],
  [1, 3],
  [-2, null],
  [-3, -1],
  [5, 99],
  [99, 100],
  [3, 1],
];
const slices = [];
for (const s of STRS) {
  for (const [start, end] of SLICE_CASES) {
    slices.push({
      s: s,
      start: start,
      end: end,
      expect: end === null ? ps.pySlice(s, start) : ps.pySlice(s, start, end),
    });
  }
}

const FIND_SUBS = ["", "a", "ab", "𠮷", "x", "\n"];
const rfind = [];
for (const s of STRS) {
  for (const sub of FIND_SUBS) {
    rfind.push({ s: s, sub: sub, expect: ps.pyRfind(s, sub) });
  }
}

const lastChar = STRS.map((s) => ({ s: s, expect: ps.pyLastChar(s) }));

// chars 是字符集合；星平面那一组钉住 TS 的「削不掉」行为
const RSTRIP_CHARS = [" ,;:.—-", "abc", "𠮷", " ", ""];
const rstripChars = [];
for (const s of STRS) {
  for (const chars of RSTRIP_CHARS) {
    rstripChars.push({ s: s, chars: chars, expect: ps.pyRstripChars(s, chars) });
  }
}

const splitWs = STRS.map((s) => ({ s: s, expect: ps.pySplitWs(s) }));

// ── 值模型：tagged 形式，避免 JSON 里丢类型 ────────────────────────────
const VALUES = [
  { t: "none" },
  { t: "bool", v: true },
  { t: "bool", v: false },
  { t: "num", raw: "0" },
  { t: "num", raw: "-0" },
  { t: "num", raw: "1" },
  { t: "num", raw: "-3" },
  { t: "num", raw: "0.0" },
  { t: "num", raw: "-0.0" },
  { t: "num", raw: "0.5" },
  { t: "num", raw: "NaN" },
  { t: "num", raw: "Infinity" },
  { t: "num", raw: "-Infinity" },
  { t: "str", s: "" },
  { t: "str", s: "hi" },
  { t: "str", s: "it's" },
  { t: "str", s: 'a"b' },
  { t: "str", s: "a'b\"c" },
  { t: "str", s: "a\\b" },
  { t: "str", s: "a\nb\tc\rd" },
  { t: "str", s: "\u0000\u001f\u007f" },
  { t: "str", s: "必须must" },
  { t: "str", s: "𠮷🙂" },
  { t: "list", n: 0 },
  { t: "list", n: 2 },
  { t: "dict", n: 0 },
  { t: "dict", n: 1 },
];

function build(v) {
  switch (v.t) {
    case "none":
      return null;
    case "bool":
      return v.v;
    case "num":
      return new PyNum(v.raw);
    case "str":
      return v.s;
    case "list":
      return Array.from({ length: v.n }, (_, i) => i);
    case "dict": {
      const d = new PyDict();
      for (let i = 0; i < v.n; i++) d.set("k" + i, i);
      return d;
    }
    default:
      throw new Error("unknown tag " + v.t);
  }
}

const truthy = VALUES.map((v) => ({ val: v, expect: ps.pyTruthy(build(v)) }));
const repr = VALUES.map((v) => ({ val: v, expect: ps.pyRepr(build(v)) }));
const strOf = VALUES.map((v) => ({ val: v, expect: ps.pyStr(build(v)) }));

// ── 严格数值：能解析的给字符串，失败给逐字消息 ────────────────────────
function numStr(v) {
  if (Number.isNaN(v)) return "NaN";
  if (v === Infinity) return "Infinity";
  if (v === -Infinity) return "-Infinity";
  return String(v);
}

function numCase(fn, input) {
  try {
    return { input: input, ok: numStr(fn(input)) };
  } catch (e) {
    return { input: input, err: String(e && e.message ? e.message : e) };
  }
}

const INT_INPUTS = [
  "",
  " ",
  "42",
  "+42",
  "-0",
  "007",
  "  1_000  ",
  "12_",
  "_12",
  "1__2",
  "4.2",
  "0x10",
  "1e3",
  "١٢",
  "abc",
  "999999999999999999999",
];
const FLOAT_INPUTS = [
  "",
  " ",
  "0",
  "0.4",
  " 0.5 ",
  "-2.5",
  "1e3",
  "1E-3",
  ".5",
  "+.5",
  "-.5",
  "5.",
  "1_5",
  "1_0.5",
  "inf",
  "+Inf",
  "-Infinity",
  "nan",
  "NaN",
  "-NaN",
  "abc",
  "4.2.1",
  "1e",
  "0x10",
];

const intStrict = INT_INPUTS.map((s) => numCase(ps.pyIntStrict, s));
const floatStrict = FLOAT_INPUTS.map((s) => numCase(ps.pyFloatStrict, s));

const doc = {
  note: "prompt/pystr 期望表：由 node 直接 import src/prompt/pystr.ts 产出",
  wordClass: ps.PY_WORD_CLASS,
  dollar: ps.PY_DOLLAR,
  unary: unary,
  slices: slices,
  rfind: rfind,
  lastChar: lastChar,
  rstripChars: rstripChars,
  splitWs: splitWs,
  truthy: truthy,
  repr: repr,
  str: strOf,
  intStrict: intStrict,
  floatStrict: floatStrict,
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
    console.error("prompt_pystr 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: unary=" + unary.length + " slices=" + slices.length + " rfind=" + rfind.length +
  " lastChar=" + lastChar.length + " rstripChars=" + rstripChars.length +
  " splitWs=" + splitWs.length + " truthy=" + truthy.length + " repr=" + repr.length +
  " str=" + strOf.length + " int=" + intStrict.length + " float=" + floatStrict.length,
);