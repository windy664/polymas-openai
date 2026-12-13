// tools/gen_native_vectors.mjs —— 用 **TS 实现**生成 native 层期望表（Rust 对拍用）
//
// ⭐ 三层覆盖：44 条合成（每家信封 + 生产实证的写残形状）+ corpus 199 条真实正文。
// ⚠️ spans 统一换算成**码点**下标（TS 是 UTF-16）——与 tags 表同一口径。
import { readFileSync, writeFileSync } from "node:fs";
import { extractNativeCalls, stripNativeEnvelopes } from "../src/protocol/native.ts";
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

const BAR = "\uFF5C"; // 全角竖线
const D = (s) => s.split("DSMLBAR").join(BAR); // 便于拼 DSML 标签
function dsml(tag, attrs) {
  return "<" + BAR + "DSML" + BAR + " " + tag + (attrs ? " " + attrs : "") + ">";
}
function dsmlClose(tag) {
  return "</" + BAR + "DSML" + BAR + " " + tag + ">";
}

function tool(name, props, required) {
  return { type: "function", function: { name, parameters: { type: "object", properties: props, required } } };
}
const SHELL = tool("shell", { command: { type: "string" } }, ["command"]);
const WRITE = tool("write", { path: { type: "string" }, content: { type: "string" } }, ["path", "content"]);
const READ = tool("read", { path: { type: "string" } }, ["path"]);
const TOOLS = [SHELL, WRITE, READ];

const L = (...xs) => xs.join("\n");

// ── 合成用例：每条都说清守哪个生产实证 ──────────────────────────────────
const CASES = [
  {
    id: "dsml-official",
    why: "官方 DSML（单竖线 + 带前导空格的标签名）",
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="shell"'),
      dsml("parameter", 'name="command" string="true"') + "ls -l" + dsmlClose("parameter"),
      dsmlClose("invoke"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "dsml-double-bar",
    why: "上游吐双竖线（我们教错过，但解析侧必须容忍）",
    text: L(
      "<" + BAR + BAR + "DSML" + BAR + BAR + " calls>",
      "<" + BAR + BAR + "DSML" + BAR + BAR + " invoke name=\"shell\">",
      "<" + BAR + BAR + "DSML" + BAR + BAR + " parameter name=\"command\" string=\"true\">ls",
      "</" + BAR + BAR + "DSML" + BAR + BAR + " parameter>",
      "</" + BAR + BAR + "DSML" + BAR + BAR + " invoke>",
      "</" + BAR + BAR + "DSML" + BAR + BAR + " calls>",
    ),
  },
  {
    id: "dsml-one-sided",
    why: "漏写一侧竖线（</DSML｜ calls> / <｜DSML>）",
    text: L(
      "<" + BAR + "DSML" + BAR + " calls>",
      "<" + BAR + "DSML" + BAR + " invoke name=\"read\">",
      "<" + BAR + "DSML" + BAR + ' parameter name="path" string="true">a.txt',
      "</DSML" + BAR + " parameter>",
      "</DSML" + BAR + " invoke>",
      "</DSML" + BAR + " calls>",
    ),
  },
  {
    id: "dsml-abbrev-close",
    why: "无名闭合标签 </｜DSML｜>（标签名整个省掉）",
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="read"'),
      dsml("parameter", 'name="path" string="true"') + "/a/b.yml" + "</" + BAR + "DSML" + BAR + ">",
      dsmlClose("invoke"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "dsml-outer-close",
    why: "不写 </invoke>、只靠外层 </calls> 收口（215 条里只有 25 条写 invoke）",
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="read"'),
      dsml("parameter", 'name="path" string="true"') + "x.yml",
      dsmlClose("parameter"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "dsml-implicit-no-invoke",
    why: "invoke 行整行丢了 ⇒ 建隐式块，工具名留空",
    text: L(
      dsml("calls"),
      dsml("parameter", 'name="path" string="true"') + "y.yml",
      dsmlClose("parameter"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "dsml-string-false",
    why: 'string="false" ⇒ 值是 JSON 字面量（要 pyLoads，不是字符串）',
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="write"'),
      dsml("parameter", 'name="path" string="true"') + "z.txt",
      dsmlClose("parameter"),
      dsml("parameter", 'name="content" string="false"') + "\"hello\"",
      dsmlClose("parameter"),
      dsmlClose("invoke"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "dsml-curly-quotes",
    why: "属性名写弯引号（name=“message”）",
    text: L(
      dsml("calls"),
      "<" + BAR + "DSML" + BAR + " invoke name=\u201cshell\u201d>",
      "<" + BAR + "DSML" + BAR + " parameter name=\u201ccommand\u201d string=\u201ctrue\u201d>pwd",
      "</" + BAR + "DSML" + BAR + " parameter>",
      "</" + BAR + "DSML" + BAR + " invoke>",
      "</" + BAR + "DSML" + BAR + " calls>",
    ),
  },
  {
    id: "dsml-truncated",
    why: "calls 没闭合 ⇒ 判截断（半截命令不许执行）",
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="shell"'),
      dsml("parameter", 'name="command" string="true"') + "rm -rf /",
    ),
  },
  {
    id: "dsml-name-rejected",
    why: "白名单外",
    text: L(
      dsml("calls"),
      dsml("invoke", 'name="nope"'),
      dsml("parameter", 'name="a" string="true"') + "1",
      dsmlClose("parameter"),
      dsmlClose("invoke"),
      dsmlClose("calls"),
    ),
  },
  {
    id: "bare-invoke",
    why: "完全丢掉前缀的裸标签（<tool> 外壳与裸 <invoke> 混用）",
    text: L(
      '<tool name="shell">',
      '<parameter name="command">ls</parameter>',
      "</tool>",
      '<invoke name="read"><parameter name="path">b.txt</parameter></invoke>',
    ),
  },
  {
    id: "kimi-xtml",
    why: "Kimi K3 XTML 标准形状（tools → call → argument）",
    text: L(
      "<|open|>tools<|sep|>",
      '<|open|>call tool="read" index="1"<|sep|>',
      '<|open|>argument key="path" type="string"<|sep|>c.txt<|close|>argument<|sep|>',
      "<|close|>call<|sep|>",
      "<|close|>tools<|sep|>",
    ),
  },
  {
    id: "kimi-broken-sep",
    why: "分隔符写成 |sep|> / ||sep|>（少 < / 多 |）",
    // ⚠️ 标记本身要写对（<|open|>），只把**分隔符**写坏（|sep|> / ||sep|>）——
    //    第一版把标记也写坏了 ⇒ 整段根本没被识别 ⇒ 这条用例啥也没测（变异 E 抓到的盲区）
    text: L(
      "<|open|>tools|sep|>",
      '<|open|>call tool="read"|sep|>',
      '<|open|>argument key="path" type="string|sep|>d.txt<|close|>argument||sep|>',
      "<|close|>call|sep|>",
      "<|close|>tools|sep|>",
    ),
  },
  {
    id: "kimi-lost-quote",
    why: '属性收尾引号被吞：type="string<|sep|>',
    text: L(
      "<|open|>tools<|sep|>",
      '<|open|>call tool="read"<|sep|>',
      '<|open|>argument key="path" type="string<|sep|>e.txt<|close|>argument<|sep|>',
      "<|close|>call<|sep|>",
      "<|close|>tools<|sep|>",
    ),
  },
  {
    id: "kimi-json-block",
    why: "参数不是合法 JSON 对象时的 <|open|>json 整块",
    text: L(
      "<|open|>tools<|sep|>",
      '<|open|>call tool="write"<|sep|>',
      '<|open|>json type="object"<|sep|>{"path": "f.txt", "content": "x"}<|close|>json<|sep|>',
      "<|close|>call<|sep|>",
      "<|close|>tools<|sep|>",
    ),
  },
  {
    id: "kimi-no-arguments",
    why: "段里声明了 argument 却一个都没解析出来 ⇒ 拒绝派发（native_bad_args）",
    text: L(
      "<|open|>tools<|sep|>",
      '<|open|>call tool="read"<|sep|>',
      "<|close|>call<|sep|>",
      "<|close|>tools<|sep|>",
    ),
  },
  {
    id: "kimi-truncated",
    why: "只有 open 没有 sep ⇒ 截断",
    text: L("<|open|>tools<|sep|>", '<|open|>call tool="read"', "半截"),
  },
  {
    id: "glm-tool-call",
    why: "GLM-5.x：函数名 + <arg_key>/<arg_value> 对",
    text: L(
      "<tool_call>read<arg_key>path</arg_key><arg_value>g.txt</arg_value></tool_call>",
    ),
  },
  {
    id: "glm-truncated",
    why: "GLM 块没闭合 ⇒ 截断（残片不许漏给客户端）",
    text: L("<tool_call>read<arg_key>path</arg_key><arg_value>h.txt</arg_value>"),
  },
  {
    id: "glm-partial-arg",
    why: "有 <arg_key 但一对都没闭合 ⇒ 仍要认（否则截断残片会被当正文漏给客户端）",
    text: L("<tool_call>read<arg_key>path</arg_key></tool_call>"),
  },
  {
    id: "glm-mention",
    why: "正文里提到 <tool_call> 但没有 arg_key ⇒ 不认（不许误伤正文）",
    text: "正文里说一句 <tool_call> 这种写法，但没有 arg_key",
  },
  {
    id: "qwen-function",
    why: "Qwen3.8：<function=名字> + <parameter=键>",
    text: L(
      "<tool_call>",
      "<function=read>",
      "<parameter=path>",
      "q.txt",
      "</parameter>",
      "</function>",
      "</tool_call>",
    ),
  },
  {
    id: "qwen-truncated",
    why: "有 <function= 却没闭合 ⇒ 截断",
    text: L("<tool_call>", "<function=read>", "<parameter=path>", "r.txt"),
  },
  {
    id: "empty",
    why: "空正文",
    text: "",
  },
];

const STRIP_CASES = [
  {
    id: "strip-dsml",
    text: L("前言", dsml("calls"), dsml("invoke", 'name="read"'), dsml("parameter", 'name="path" string="true"') + "a", dsmlClose("parameter"), dsmlClose("invoke"), dsmlClose("calls"), "后语"),
  },
  {
    id: "strip-xtml",
    text: L("前言", "<|open|>tools<|sep|>", '<|open|>call tool="read"<|sep|>', "<|close|>call<|sep|>", "<|close|>tools<|sep|>", "后语"),
  },
  {
    id: "strip-plain",
    text: "没有任何信封的正文",
  },
  {
    id: "strip-stray-closers",
    text: L("a", "</DSML>", "</DSML>", "</DSML>", "b"),
  },
];

function runCase(c) {
  const parsed = pyLoads(JSON.stringify(TOOLS));
  const specs = parsed.ok ? toolSpecs(parsed.value) : new Map();
  const d = {};
  const r = extractNativeCalls(c.text, ["shell", "write", "read"], specs, d);
  const st = stripNativeEnvelopes(c.text);
  return {
    id: c.id,
    why: c.why,
    text: c.text,
    specs: TOOLS,
    allowed: ["shell", "write", "read"],
    families: r.families,
    spans: cpSpans(c.text, r.spans),
    expect: { calls: r.calls, blocked: r.blocked, truncated: r.truncated },
    diag: d,
    strip: { out: st.out, n: st.n },
  };
}

function runCorpus() {
  const idx = JSON.parse(readFileSync(ROOT + "/corpus/index.json", "utf8"));
  const allowed = idx.allowed || [];
  const items = [];
  for (const it of idx.items || []) {
    const text = it.text ?? readFileSync(ROOT + "/corpus/" + it.file, "utf8");
    const d = {};
    const r = extractNativeCalls(text, allowed, new Map(), d);
    const st = stripNativeEnvelopes(text);
    items.push({
      id: it.id,
      families: r.families,
      spans: cpSpans(text, r.spans),
      expect: { calls: r.calls, blocked: r.blocked, truncated: r.truncated },
      strip_n: st.n,
      strip_len: st.out.length,
      strip_hash: fnv1a(st.out),
    });
  }
  return { allowed, count: items.length, items };
}


// ── ③ 生产片段（tools/fixtures/prod_proto_cases.json 的 23 条真实上游原文）──
//    ⭐ 这是**真实产线字节**，比合成用例更能证明「宽容忍没写坏」。
const PROD = (() => {
  const p = JSON.parse(readFileSync(ROOT + "/tools/fixtures/prod_proto_cases.json", "utf8"));
  const items = [];
  for (const c of p.cases) {
    const tools = p.tool_sets[c.tool_set] || [];
    const parsed = pyLoads(JSON.stringify(tools));
    const specs = parsed.ok ? toolSpecs(parsed.value) : new Map();
    const allowed = c.allowed || [];
    const d = {};
    const r = extractNativeCalls(c.fragment || "", allowed, specs, d);
    const st = stripNativeEnvelopes(c.fragment || "");
    // ⚠️ 原文不进表（23 条生产片段 ≈ 0.5MB）：正文与 tools 仍在
    //    tools/fixtures/prod_proto_cases.json 里，Rust 判据自己去读，这里只存期望。
    items.push({
      id: "prod-" + c.label,
      label: c.label,
      model: c.model,
      shape: c.prod_shape,
      families: r.families,
      spans: cpSpans(c.fragment || "", r.spans),
      expect: { calls: r.calls, blocked: r.blocked, truncated: r.truncated },
      diag: d,
      strip_n: st.n,
      strip_len: st.out.length,
      strip_hash: fnv1a(st.out),
    });
  }
  return { count: items.length, items };
})();

const out = {
  meta: {
    generated_by: "tools/gen_native_vectors.mjs",
    count: CASES.length + STRIP_CASES.length,
    corpus_count: 0,
    note: "期望来自 TS 实现（在跑的那份）；span 已换算成码点下标",
  },
  cases: CASES.map(runCase),
  strips: STRIP_CASES.map((c) => {
    const st = stripNativeEnvelopes(c.text);
    return { id: c.id, text: c.text, out: st.out, n: st.n };
  }),
  corpus: runCorpus(),
  prod: PROD,
};
out.meta.corpus_count = out.corpus.count;
out.meta.prod_count = PROD.count;

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/native_vectors.json";
if (check) {
  const cur = readFileSync(path, "utf8");
  if (cur !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_native_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致（" + out.meta.count + " 合成 + " + out.meta.corpus_count + " 语料）");
} else if (write) {
  writeFileSync(path, text);
  console.log("写出 tools/fixtures/native_vectors.json（" + out.meta.count + " 合成 + " + out.meta.corpus_count + " 语料）");
  const withCalls = out.corpus.items.filter((i) => i.expect.calls.length).length;
  const blocked = out.corpus.items.filter((i) => i.expect.blocked.length).length;
  const trunc = out.corpus.items.filter((i) => i.expect.truncated).length;
  console.log("语料覆盖：有调用 " + withCalls + " / 被拒派 " + blocked + " / 截断 " + trunc + "（共 " + out.corpus.count + "）");
  const fam = {};
  for (const i of out.corpus.items) for (const f of i.families) fam[f] = (fam[f] || 0) + 1;
  console.log("语料里的家族：", fam);
} else {
  console.log(JSON.stringify(out.cases.slice(0, 2), null, 1));
}
