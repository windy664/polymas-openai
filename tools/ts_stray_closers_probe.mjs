// tools/ts_stray_closers_probe.mjs —— tools/test_stray_closers.py 的探针
//
// 背景（2026-12-13 生产事故）：上游吐**无限的** `</｜DSML｜>`（成片无名闭合标签）。
// 旧行为实测（18000 个标签）：解析层判 kind=text 且**整坨当正文**下发；入站清洗返回 n=0
// ⇒ 垃圾回给客户端 ⇒ 存进历史 ⇒ 下一轮再喂回上游 ⇒ 自我强化。
//
// ⚠️ 期望值**全部硬编码**在 tools/test_stray_closers.py（纪律①），本文件只喂输入、吐 JSON。
import { collapseStrayClosers, countStrayClosers, NativeLoopGuard } from "../src/protocol/degeneration.ts";
import { stripNativeEnvelopes } from "../src/protocol/native.ts";
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const B = "\uFF5C";
const CL = "</" + B + "DSML" + B + ">";
const OP = (tag, attrs) => "<" + B + "DSML" + B + (tag ? " " + tag : "") + (attrs ? " " + attrs : "") + ">";
const PARAM = (name, val) => OP("parameter", 'name="' + name + '" string="true"') + val + CL;
/** 有名闭合标签（\uFF5C + 标签名）—— 这些**永远不许**被当成孤立标签 */
const CLN = (tag) => "</" + B + "DSML" + B + " " + tag + ">";

const LEGIT_BLOCK =
  OP("calls") + "\n" + OP("invoke", 'name="bash"') + "\n" + PARAM("command", "echo hi") + "\n" + CLN("calls");
// 合法形状：三段**缩写收口**的参数（每个 closer 后面紧跟下一个开标签 ⇒ 不构成连片）
const ABBREV_BLOCK =
  OP("calls") + "\n" + OP("invoke", 'name="bash"') + "\n"
  + PARAM("command", "echo hi") + "\n" + PARAM("description", "看目录") + "\n" + PARAM("timeout_ms", "60")
  + "\n" + CLN("calls");

const CASES = [
  ["2000 个连写闭合标签", CL.repeat(2000)],
  ["3 个连写闭合标签", CL + CL + CL],
  ["2 个连写闭合标签（不到阈值）", CL + CL],
  ["正文里提到一次", "正文里提到 " + CL + " 这种写法。"],
  ["空白隔开的 10 个", ("  " + CL + "\n").repeat(10)],
  ["半角竖线 4 个", "</|DSML|>".repeat(4)],
  ["漏写左竖线 3 个", ("</DSML" + B + ">").repeat(3)],
  ["两侧都没竖线 4 个", "</DSML>".repeat(4)],
  ["合法调用块（有名标签）", LEGIT_BLOCK],
  ["合法调用块 + 三段缩写收口", ABBREV_BLOCK],
];

const cases = [];
for (const [label, text] of CASES) {
  const r = collapseStrayClosers(text);
  cases.push({
    label,
    in_len: text.length,
    count: countStrayClosers(text),
    out_len: r.out.length,
    n: r.n,
    unchanged: r.out === text,
  });
}

// 熔断：每次喂一个闭合标签
function tripAt(limit) {
  const g = limit === undefined ? new NativeLoopGuard() : new NativeLoopGuard(limit);
  let at = 0;
  for (let i = 1; i <= 2000; i++) {
    if (g.scan(CL)) { at = i; break; }
  }
  return { at, seen: g.seen };
}

// 入站清洗（历史里的毒饵）
const strip = (text) => {
  const r = stripNativeEnvelopes(text);
  return { n: r.n, out_len: r.out.length, unchanged: r.out === text, has_dsml: r.out.indexOf("DSML") >= 0 };
};

// 解析层：塌陷后再解析（出口侧的接线顺序）
const parse = (text) => {
  const cg = collapseStrayClosers(text);
  const diag = {};
  const [kind, val] = parseAgentReplySafe(
    cg.out, ["bash"], diag, new Map([["bash", { props: new Map([["command", "string"]]), required: ["command"] }]]));
  return {
    kind,
    val_len: typeof val === "string" ? val.length : null,
    calls: Array.isArray(val) ? val.length : null,
    broken: diag["proto_broken"] ? 1 : 0,
  };
};

const out = {
  cases,
  trip_default: tripAt(),
  trip_custom_4: tripAt(4),
  strip_big: strip(CL.repeat(2000)),
  strip_prose: strip("正文里提到 " + CL + " 这种写法。"),
  strip_legit_block: strip(LEGIT_BLOCK),
  parse_big_after_collapse: parse(CL.repeat(2000)),
  parse_big_without_collapse: (() => {
    const diag = {};
    const [kind, val] = parseAgentReplySafe(CL.repeat(2000), ["bash"], diag, new Map());
    return { kind, val_len: typeof val === "string" ? val.length : null };
  })(),
};
process.stdout.write(JSON.stringify(out) + "\n");
