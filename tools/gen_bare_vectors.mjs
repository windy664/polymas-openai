// tools/gen_bare_vectors.mjs —— 用 **TS 实现**生成 bareargs + usable 期望表
import { readFileSync, writeFileSync } from "node:fs";
import { recoverBareCalls } from "../src/protocol/bareargs.ts";
import { unusableCalls } from "../src/protocol/usable.ts";
import { toolSpecs } from "../src/protocol/tags.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const cpSpan = (t, i) => Array.from(t.slice(0, i)).length;
const cpSpans = (t, list) => list.map(([s, e]) => [cpSpan(t, s), cpSpan(t, e)]);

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
const RUN = tool("run_code", { description: { type: "string" }, timeout_ms: { type: "integer" }, code: { type: "string" } }, ["code", "description"]);
const SHELL = tool("shell", { command: { type: "string" }, workdir: { type: "string" } }, ["command"]);
const WRITE = tool("write", { path: { type: "string" }, content: { type: "string" } }, ["path", "content"]);
const TOOLS = [RUN, SHELL, WRITE];
const ALLOWED = ["run_code", "shell", "write"];
const L = (...xs) => xs.join("\n");

const BARE_CASES = [
  {
    id: "exact-match",
    why: "参数名集合正好是 run_code 的签名 ⇒ 反推成功",
    text: L(
      '<arg key="description" string="true">跑一下</arg>',
      '<arg key="timeout_ms" string="true">180000</arg>',
      '<arg key="code" string="true">print(1)</arg>',
    ),
  },
  {
    id: "parameter-variant",
    why: "开标签写成 <parameter name=…> 也认",
    text: L('<parameter name="command">ls -l</parameter>', '<parameter name="workdir">/tmp</parameter>'),
  },
  {
    id: "loose-but-missing",
    why: "只对上 write 的参数名，但缺 content ⇒ missing_required",
    text: L('<arg key="path">a.txt</arg>'),
  },
  {
    id: "ambiguous-two-tools",
    why: "两个工具的签名都能装下这组参数 ⇒ 不猜（ambiguous）",
    text: L('<arg key="path">a.txt</arg>'),
    allowed: ["alpha", "beta"],
    tools: [tool("alpha", { path: { type: "string" } }, []), tool("beta", { path: { type: "string" } }, [])],
  },
  {
    id: "missing-required",
    why: "对上 shell 但缺 command ⇒ 半截命令不许执行",
    text: L('<arg key="workdir">/tmp</arg>'),
  },
  {
    id: "no-schema-hit",
    why: "参数名不在任何 schema 里",
    text: L('<arg key="totally_unknown">x</arg>'),
  },
  {
    id: "arg-unclosed",
    why: "有开没闭 ⇒ 整体放弃",
    text: L('<arg key="command">ls'),
  },
  {
    id: "no-args",
    why: "没有裸参数块",
    text: "只是一段正文",
  },
  {
    id: "orphan-close",
    why: "首参开标签整行丢了（孤儿闭合）⇒ 空行后那段裸文本当该参数",
    text: L('<arg key="description" string="true">说明</arg>', "", "print('hi')", "</parameter>"),
  },
  {
    id: "tail-tool",
    why: "尾部孤儿 </tool> 一并剥掉（开标签早已丢失）",
    text: L('<arg key="command">pwd</arg>', "</tool>"),
  },
  {
    id: "tool-open-present",
    why: "前面有 <tool …> 开标签 ⇒ 尾部 </tool> 不算孤儿，不动",
    text: L('<tool name="shell">', '<arg key="command">pwd</arg>', "</tool>"),
  },
  {
    id: "coerce-types",
    why: "按 schema 转 integer（timeout_ms）",
    text: L('<arg key="description">d</arg>', '<arg key="timeout_ms">42</arg>', '<arg key="code">x</arg>'),
  },
];

const USABLE_CASES = [
  { id: "ok", why: "参数齐全", calls: [["shell", '{"command": "ls"}']] },
  { id: "missing-key", why: "缺必填", calls: [["shell", '{"workdir": "/tmp"}']] },
  { id: "empty-string", why: "必填是空串", calls: [["write", '{"path": "", "content": "x"}']] },
  { id: "whitespace-string", why: "必填只有空白", calls: [["write", '{"path": "   ", "content": "x"}']] },
  { id: "null-value", why: "必填是 null", calls: [["shell", '{"command": null}']] },
  { id: "no-required", why: "没声明 required ⇒ 一律可用", calls: [["noop", '{}']] },
  { id: "bad-json", why: "参数不是合法 JSON ⇒ 不判（不是本层职责）", calls: [["shell", "{oops}"]] },
  { id: "array-json", why: "参数是数组 ⇒ 不判", calls: [["shell", "[1,2]"]] },
  { id: "second-bad", why: "多条里只有第二条不可用（要带下标）", calls: [["shell", '{"command": "ls"}'], ["shell", '{"command": ""}']] },
];

function specsOf(tools) {
  const parsed = pyLoads(JSON.stringify(tools));
  return parsed.ok ? toolSpecs(parsed.value) : new Map();
}

function runBare(c) {
  const d = {};
  const r = recoverBareCalls(c.text, c.allowed || ALLOWED, specsOf(c.tools || TOOLS), d);
  return {
    id: c.id,
    why: c.why,
    text: c.text,
    allowed: c.allowed || ALLOWED,
    tools: c.tools || TOOLS,
    spans: cpSpans(c.text, r.spans),
    expect: { calls: r.calls, keys: r.keys, reason: r.reason, matched: r.matched },
    diag: d,
  };
}

function runUsable(c) {
  const specs = specsOf(c.tools || [...TOOLS, tool("noop", {}, [])]);
  return { id: c.id, why: c.why, calls: c.calls, tools: c.tools || [...TOOLS, tool("noop", {}, [])], expect: unusableCalls(c.calls, specs) };
}

function runCorpus() {
  const idx = JSON.parse(readFileSync(ROOT + "/corpus/index.json", "utf8"));
  const allowed = idx.allowed || [];
  const items = [];
  for (const it of idx.items || []) {
    const text = it.text ?? readFileSync(ROOT + "/corpus/" + it.file, "utf8");
    const d = {};
    const r = recoverBareCalls(text, allowed, new Map(), d);
    items.push({
      id: it.id,
      spans: cpSpans(text, r.spans),
      expect: { calls: r.calls, keys: r.keys, reason: r.reason, matched: r.matched },
      diag_hash: fnv1a(JSON.stringify(d)),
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
    const text = c.fragment || "";
    const d = {};
    const r = recoverBareCalls(text, allowed, specsOf(tools), d);
    items.push({
      id: "prod-" + c.label,
      label: c.label,
      shape: c.prod_shape,
      spans: cpSpans(text, r.spans),
      expect: { calls: r.calls, keys: r.keys, reason: r.reason, matched: r.matched },
      diag: d,
    });
  }
  return { count: items.length, items };
}

const out = {
  meta: {
    generated_by: "tools/gen_bare_vectors.mjs",
    bare_count: 0,
    usable_count: 0,
    corpus_count: 0,
    prod_count: 0,
    note: "期望来自 TS 实现；spans 已换算成码点下标",
  },
  bare: BARE_CASES.map(runBare),
  usable: USABLE_CASES.map(runUsable),
  corpus: runCorpus(),
  prod: runProd(),
};
out.meta.bare_count = out.bare.length;
out.meta.usable_count = out.usable.length;
out.meta.corpus_count = out.corpus.count;
out.meta.prod_count = out.prod.count;

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/bare_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_bare_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致（" + out.meta.bare_count + " bare + " + out.meta.usable_count + " usable + " + out.meta.corpus_count + " 语料 + " + out.meta.prod_count + " 生产）");
} else if (write) {
  writeFileSync(path, text);
  const calls = out.bare.filter((c) => c.expect.calls.length).length;
  const reasons = {};
  for (const c of out.bare) if (c.expect.reason) reasons[c.expect.reason] = (reasons[c.expect.reason] || 0) + 1;
  console.log("写出 tools/fixtures/bare_vectors.json");
  console.log("bare 合成：" + out.bare.length + " 条，其中重建成功 " + calls + " 条；拒绝原因 " + JSON.stringify(reasons));
  const cCalls = out.corpus.items.filter((i) => i.expect.calls.length).length;
  const cMatch = out.corpus.items.filter((i) => i.expect.matched).length;
  console.log("corpus：有调用 " + cCalls + " / 判成调用意图 " + cMatch + "（共 " + out.corpus.count + "）");
  const pCalls = out.prod.items.filter((i) => i.expect.calls.length).length;
  const pReason = {};
  for (const i of out.prod.items) if (i.expect.reason) pReason[i.expect.reason] = (pReason[i.expect.reason] || 0) + 1;
  console.log("生产片段：有调用 " + pCalls + "；拒绝原因 " + JSON.stringify(pReason));
} else {
  console.log(JSON.stringify(out.bare.slice(0, 2), null, 1));
}
