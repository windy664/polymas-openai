// tools/ts_bareargs_probe.mjs —— 裸参数块（外壳丢失）签名重建探针
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法。期望值全在 tools/test_bareargs.py 里硬编码。
// ⭐ 主用例是**生产原文**（tools/fixtures/prod_proto_cases.json 的 144208）；
//   边界（ambiguous / missing_required / no_schema_hit / arg_unclosed）用最小形状钉住。
import { readFileSync } from "node:fs";
import { parseAgentReplySafe, toolSpecs, pyLoads } from "../src/protocol/index.ts";

const FIX = new URL("./fixtures/prod_proto_cases.json", import.meta.url);
const data = JSON.parse(readFileSync(FIX, "utf8"));
const sets = data.tool_sets || {};

function specsOf(tools) {
  const pr = pyLoads(JSON.stringify(tools));
  return pr.ok ? toolSpecs(pr.value) : new Map();
}

function run(text, allowed, specs) {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, d, specs, true);
  const calls = kind === "calls" ? val : [];
  const textOut = kind === "text" ? String(val === null || val === undefined ? "" : val) : String(d["answer_text"] || "");
  return {
    kind: kind,
    n_calls: calls.length,
    names: calls.map((c) => c[0]),
    args: calls.map((c) => c[1]),
    text: textOut,
    text_len: textOut.length,
    proto_broken: d["proto_broken"] ? 1 : 0,
    proto_shape: d["proto_shape"] ?? null,
    proto_recovered: d["proto_recovered"] ?? null,
    proto_rescue: d["proto_rescue"] ?? null,
    proto_degraded: d["proto_degraded"] ? 1 : 0,
    bare_keys: d["bare_keys"] ?? null,
    bare_orphan: d["bare_orphan_arg"] ?? null,
  };
}

const out = {};

// ── ① 生产原文：12-07 14:42:08 deepseek-v4.1-flash（裸 <arg key=… string="true">）──
const prod = (data.cases || []).find((c) => c.label === "prod_12-07_144208_silent");
if (prod) {
  const sp = specsOf(sets[prod.tool_set] || []);
  const r = run(prod.fragment, prod.allowed || [], sp);
  out.prod = {
    exists: true,
    kind: r.kind,
    n_calls: r.n_calls,
    names: r.names,
    args: r.args,
    proto_broken: r.proto_broken,
    proto_shape: r.proto_shape,
    proto_recovered: r.proto_recovered,
    proto_degraded: r.proto_degraded,
    bare_keys: r.bare_keys,
    // 正文里的散文必须还在（块外正文不许丢）
    keep_prose: r.text.includes("先摸清现场"),
    // 裸标签必须被剥掉（不许喂回历史）
    no_bare_tag: !/<arg\b/i.test(r.text),
    text_len: r.text_len,
    frag_len: prod.fragment.length,
  };
} else {
  out.prod = { exists: false };
}

// ── ② 边界：同一组 key 命中两个工具 ⇒ ambiguous（不许瞎猜）──
const twoTools = [
  { type: "function", function: { name: "write", parameters: { type: "object", properties: { path: { type: "string" }, content: { type: "string" } }, required: ["path", "content"] } } },
  { type: "function", function: { name: "append", parameters: { type: "object", properties: { path: { type: "string" }, content: { type: "string" } }, required: ["path"] } } },
];
out.ambiguous = run(
  "结论先说。\n<arg key=\"path\" string=\"true\">/tmp/a.txt</arg>\n<arg key=\"content\" string=\"true\">hi</arg>",
  ["write", "append"],
  specsOf(twoTools),
);

// ── 单工具 schema（必填 path+content）──
const only = [
  { type: "function", function: { name: "write", parameters: { type: "object", properties: { path: { type: "string" }, content: { type: "string" } }, required: ["path", "content"] } } },
];
// ── ③ 边界：参数名对得上但必填没给全 ⇒ missing_required（半截命令不许执行）──
//    ⭐ 只用**一个**工具（必填 path+content）：只给 path ⇒ 唯一命中但必填缺 content
//:       ⇒ missing_required。（若给两个工具、其中 append 只要 path ⇒ 那就不算 missing 了。）
out.missing = run(
  "结论先说。\n<arg key=\"path\" string=\"true\">/tmp/a.txt</arg>",
  ["write"],
  specsOf(only),
);

// ── ④ 边界：参数名跟任何 schema 都不沾边 ⇒ 原样一个字都不动 ──
const untouchSrc = "正文里提到 <arg key=\"foo\" string=\"true\">bar</arg> 这个形状。";
const untouch = run(untouchSrc, ["write"], specsOf(only));
out.no_hit = {
  kind: untouch.kind,
  n_calls: untouch.n_calls,
  text: untouch.text,
  proto_broken: untouch.proto_broken,
  proto_degraded: untouch.proto_degraded,
  proto_rescue: untouch.proto_rescue,
  same_text: untouch.text === untouchSrc,
};

// ── ⑤ 边界：参数没闭合 ⇒ 不许派发（半截命令）──
out.unclosed = run(
  "结论先说。\n<arg key=\"path\" string=\"true\">/tmp/a.txt",
  ["write", "append"],
  specsOf(twoTools),
);

// ── ⑥ 单工具命中（唯一签名）⇒ 必须派发，且参数类型按 schema 转 ──
out.single = run(
  "结论先说。\n<arg key=\"path\" string=\"true\">/tmp/a.txt</arg>\n<arg key=\"content\" string=\"true\">hello</arg>",
  ["write"],
  specsOf(only),
);


// ── ⑦ 孤儿闭合（2026-12-08 生产实证）：<tool name="shell"> 与首个 <arg name="command"> **整行丢失**，
//    只剩裸命令 + </arg> + 后两个完整 arg + </tool>。空行之前是正文，空行之后是命令。
const shellTools = [{ type: "function", function: { name: "shell", description: "跑命令",
  parameters: { type: "object", properties: { command: { type: "string" }, workdir: { type: "string" }, timeout: { type: "integer" } }, required: ["command"] } } }];
const ORPHAN_CMD = "LC_ALL=C pacman -Qi omarchy hyprgraphics xdg-desktop-portal-hyprland 2>&1 | grep -E '^(Name|Version|Repository|Depends On|Provides|Install Date)'";
const orphanSrc = "先把「上游到底修没修」这条线查清楚——这决定了是继续等，还是仓库里已经有新包能直接用。\n\n"
  + ORPHAN_CMD + "</arg>\n"
  + "<arg name=\"workdir\">/home/user</arg>\n"
  + "<arg name=\"timeout\">60000</arg>\n"
  + "</tool>";
out.orphan = run(orphanSrc, ["shell"], specsOf(shellTools));

process.stdout.write(JSON.stringify(out) + "\n");
