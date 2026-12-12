// tools/gen_index_vectors.mjs —— 用 **TS 实现**生成协议总入口（index）期望表
//
// 覆盖：15 条合成（每条守一条规则）+ corpus 199 条 × 2 个 repair 臂 + 生产片段 23 条。
// ⚠️ 正文太长时不进表（只存 len + FNV hash）；短正文存原文便于定位。
import { readFileSync, writeFileSync } from "node:fs";
import { parseAgentReplySafe, stripProviderDecoration, traceTagOf } from "../src/protocol/index.ts";
import { toolSpecs } from "../src/protocol/tags.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

function fnv1a(s) {
  let h = 0xcbf29ce484222325n;
  for (const b of Buffer.from(s, "utf8")) {
    h ^= BigInt(b);
    h = (h * 0x100000001b3n) & 0xffffffffffffffffn;
  }
  return h.toString(16).padStart(16, "0");
}

function tool(name, props, required) {
  return { type: "function", function: { name, parameters: { type: "object", properties: props, required } } };
}
const RUN = tool("run_code", { description: { type: "string" }, code: { type: "string" } }, ["code", "description"]);
const READ = tool("read", { path: { type: "string" } }, ["path"]);
const WRITE = tool("write", { path: { type: "string" }, content: { type: "string" } }, ["path", "content"]);
const TOOLS = [RUN, READ, WRITE];
const ALLOWED = ["run_code", "read", "write"];
const L = (...xs) => xs.join("\n");

const BAR = "\uFF5C";

const CASES = [
  { id: "plain", why: "纯正文 ⇒ 一个字都不动", text: "这是回答正文，没有任何标签。", repair: false },
  {
    id: "decoration",
    why: "剥离「（AI生成）」与尾部 br",
    text: "答案是 42<span>（AI生成）</span><br/>",
    repair: false,
  },
  {
    id: "fullwidth-token",
    why: "A 类：官方 token 的全角竖线还原（</｜close｜> 这类）",
    text: L("<|open|>tools<" + BAR + "sep|>", "<|close|>tools<" + BAR + "sep|>"),
    repair: false,
  },
  {
    id: "dsml-sep-kept",
    why: "DSML 分隔符里的全角竖线**不许**被 A 类还原",
    text: L(
      "<" + BAR + "DSML" + BAR + " calls>",
      "<" + BAR + "DSML" + BAR + ' invoke name="read">',
      "<" + BAR + "DSML" + BAR + ' parameter name="path" string="true">a',
      "</" + BAR + "DSML" + BAR + " parameter>",
      "</" + BAR + "DSML" + BAR + " invoke>",
      "</" + BAR + "DSML" + BAR + " calls>",
    ),
    repair: false,
  },
  {
    id: "repair-b1",
    why: "B1：参数都收尾了、只缺块收尾 ⇒ 补 </tool>",
    text: L('<tool name="read">', '<arg name="path">x.txt</arg>'),
    repair: true,
  },
  {
    id: "repair-b1-off",
    why: "同一形状但 repair 关 ⇒ 不补（判截断）",
    text: L('<tool name="read">', '<arg name="path">x.txt</arg>'),
    repair: false,
  },
  {
    id: "repair-b2",
    why: "B2：最后一个参数没收尾，但值是完整 JSON 对象 ⇒ 补收尾",
    text: L('<tool name="write">', '<arg name="path">p.txt</arg>', '<arg name="content">{"k": 1}'),
    repair: true,
  },
  {
    id: "repair-b3",
    why: "B3：参数开标签缺 > ⇒ 补尖括号后按 B1 处理",
    text: L('<tool name="read">', '<arg name="path"', "/x.dart</arg>"),
    repair: true,
  },
  {
    id: "bare-recover",
    why: "trace_no_call + 签名反推（外壳丢了但参数名在）",
    text: L('<arg key="description">d</arg>', '<arg key="code">print(1)</arg>'),
    repair: false,
  },
  {
    id: "bare-no-schema",
    why: "有标签但参数名不在任何 schema ⇒ 正文一字不动",
    text: L('<arg key="whatever">x</arg>'),
    repair: false,
  },
  {
    id: "backtick-mention",
    why: "反引号里的标签是「提及」⇒ 不算调用意图",
    text: "正文里提到 \u0060<parameter name=\"path\">\u0060 这种写法。",
    repair: false,
  },
  {
    id: "tag-truncated",
    why: "标签块截断 ⇒ proto_broken + 剥残片",
    text: L('<tool name="read">', '<arg name="path">y.txt'),
    repair: false,
  },
  {
    id: "native-blocked",
    why: "原生信封认出来但派不了 ⇒ proto_broken，不许静默当正文",
    text: L(
      "<" + BAR + "DSML" + BAR + " calls>",
      "<" + BAR + "DSML" + BAR + ' invoke name="read">',
      "<" + BAR + "DSML" + BAR + ' parameter name="path" string="true">z',
    ),
    repair: false,
  },
  {
    id: "block-plus-text",
    why: "正文 + 调用并存 ⇒ 正文进 answer_text，不许丢",
    text: L("先说结论：已经修好了。", '<tool name="read">', '<arg name="path">a.txt</arg>', "</tool>"),
    repair: false,
  },
  {
    id: "merge-dedupe",
    why: "tag 与原生认出同一个调用 ⇒ 合并去重只留一份",
    text: L(
      '<tool name="read">',
      '<arg name="path">dup.txt</arg>',
      "</tool>",
      "<" + BAR + "DSML" + BAR + " calls>",
      "<" + BAR + "DSML" + BAR + ' invoke name="read">',
      "<" + BAR + "DSML" + BAR + ' parameter name="path" string="true">dup.txt',
      "</" + BAR + "DSML" + BAR + " parameter>",
      "</" + BAR + "DSML" + BAR + " invoke>",
      "</" + BAR + "DSML" + BAR + " calls>",
    ),
    repair: false,
  },
];

function summarizeText(t) {
  return t.length <= 400 ? { full: t } : { len: t.length, hash: fnv1a(t) };
}

function runOne(text, allowed, tools, repair) {
  const parsed = pyLoads(JSON.stringify(tools));
  const specs = parsed.ok ? toolSpecs(parsed.value) : null;
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, d, specs, repair);
  return {
    kind,
    calls: kind === "calls" ? val : null,
    text: kind === "text" ? summarizeText(val) : null,
    diag: d,
    trace: traceTagOf(text),
    decorated: summarizeText(stripProviderDecoration(text)),
  };
}

function runCorpus() {
  const idx = JSON.parse(readFileSync(ROOT + "/corpus/index.json", "utf8"));
  const allowed = idx.allowed || [];
  const items = [];
  for (const it of idx.items || []) {
    const text = it.text ?? readFileSync(ROOT + "/corpus/" + it.file, "utf8");
    items.push({
      id: it.id,
      no_repair: runOne(text, allowed, [], false),
      with_repair: runOne(text, allowed, [], true),
    });
  }
  return { allowed, count: items.length, items };
}

function runProd() {
  const p = JSON.parse(readFileSync(ROOT + "/tools/fixtures/prod_proto_cases.json", "utf8"));
  const items = [];
  for (const c of p.cases) {
    const tools = p.tool_sets[c.tool_set] || [];
    const allowed = c.allowed || [];
    items.push({
      id: "prod-" + c.label,
      label: c.label,
      shape: c.prod_shape,
      no_repair: runOne(c.fragment || "", allowed, tools, false),
      with_repair: runOne(c.fragment || "", allowed, tools, true),
    });
  }
  return { count: items.length, items };
}

const CASES_OUT = CASES.map((c) => ({
  id: c.id,
  why: c.why,
  text: c.text,
  allowed: ALLOWED,
  tools: TOOLS,
  repair: c.repair,
  expect: runOne(c.text, ALLOWED, TOOLS, c.repair),
}));

const out = {
  meta: {
    generated_by: "tools/gen_index_vectors.mjs",
    case_count: CASES_OUT.length,
    corpus_count: 0,
    prod_count: 0,
    note: "期望来自 TS 实现（在跑的那份）；正文超 400 字只存 len+hash",
  },
  cases: CASES_OUT,
  corpus: runCorpus(),
  prod: runProd(),
};
out.meta.corpus_count = out.corpus.count;
out.meta.prod_count = out.prod.count;

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/index_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_index_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  const calls = out.cases.filter((c) => c.expect.kind === "calls").length;
  console.log("写出 tools/fixtures/index_vectors.json（" + out.meta.case_count + " 合成 + " + out.meta.corpus_count + " 语料 + " + out.meta.prod_count + " 生产）");
  console.log("合成里判成 calls 的：" + calls + "/" + out.meta.case_count);
  const kinds = { calls: 0, text: 0 };
  for (const i of out.corpus.items) kinds[i.no_repair.kind] += 1;
  console.log("corpus（repair=false）kind 分布：" + JSON.stringify(kinds));
  const rkinds = { calls: 0, text: 0 };
  for (const i of out.corpus.items) rkinds[i.with_repair.kind] += 1;
  console.log("corpus（repair=true）kind 分布：" + JSON.stringify(rkinds));
  const pk = { calls: 0, text: 0 };
  for (const i of out.prod.items) pk[i.no_repair.kind] += 1;
  console.log("生产片段 kind 分布：" + JSON.stringify(pk));
} else {
  console.log(JSON.stringify(out.cases.slice(0, 2), null, 1));
}
