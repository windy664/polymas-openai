// tools/gen_tag_vectors.mjs —— 用 **TS 实现**生成 tags 层的期望表（Rust 对拍用）
//
// ⭐ 分工：TS 是**在跑的那份实现** ⇒ 它是搬迁的契约来源；Rust 只对「同样的输入 →
//    同样的输出」负责。表由本脚本产出，人不许手改（--check 会拦）。
// ⚠️ 语料 199 条的正文太长，不进表（表里只放 hash + 长度）；正文仍从 corpus/index.json 读。
import { readFileSync } from "node:fs";
import { extractTagCalls, stripAllTagBlocks, stripDanglingTags, toolSpecs } from "../src/protocol/tags.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

function fnv1a(s) {
  // FNV-1a 64（BigInt）：与 Rust 侧逐字节一致，避免把上兆正文塞进表
  let h = 0xcbf29ce484222325n;
  const bytes = Buffer.from(s, "utf8");
  for (const b of bytes) {
    h ^= BigInt(b);
    h = (h * 0x100000001b3n) & 0xffffffffffffffffn;
  }
  return h.toString(16).padStart(16, "0");
}

function tool(name, props, required) {
  return { type: "function", function: { name, parameters: { type: "object", properties: props, required } } };
}

const BASH = tool("bash", { command: { type: "string" }, timeout: { type: "integer" } }, ["command"]);
const EDIT = tool("edit", { path: { type: "string" }, content: { type: "string" } }, ["path", "content"]);
const READ = tool("read", { path: { type: "string" } }, ["path"]);
const FLAG = tool("flag", { on: { type: "boolean" }, n: { type: "number" }, obj: { type: "object" } }, []);

const L = (...lines) => lines.join("\n");

// ── 合成用例：每条都能说出它在守哪个规则 ───────────────────────────────
const CASES = [
  {
    id: "single-prop",
    why: "④ 工具有且仅有一个参数 ⇒ body 直接当该参数",
    text: L('<tool name="read">', "/etc/hosts", "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "tag-attrs",
    why: "① 开标签上的属性（除 name）当参数",
    text: L('<tool name="bash" command="ls -l" timeout="30">', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "arg-tag",
    why: "② <arg name=\"k\">…</arg> 覆盖属性",
    text: L('<tool name="bash" command="ignored">', '<arg name="command">', "ls", "</arg>", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "argument-key",
    why: "参数开标签漂移成 <argument key=…>（XTML 味）",
    text: L('<tool name="bash">', '<argument key="command">', "pwd", "</argument>", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "parameter-tag",
    why: "参数开标签漂移成 <parameter name=…>（Qwen 味）",
    text: L('<tool name="edit">', '<parameter name="path">', "a.txt", "</parameter>", '<parameter name="content">', "x", "</parameter>", "</tool>"),
    allowed: ["edit"],
    tools: [EDIT],
  },
  {
    id: "dsml-prefix",
    why: "参数标签带 DSML 前缀（deepseek 混写）",
    text: L('<tool name="read">', '<｜DSML｜ parameter name="path">', "b.txt", "</｜DSML｜ parameter>", "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "foreign-block-close",
    why: "块收尾写成 </invoke>（缺 </tool>）",
    text: L('<tool name="read">', '<arg name="path">', "c.txt", "</arg>", "</invoke>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "junk-after-close",
    why: "收尾之后紧跟外来残片 ⇒ 一并剥掉",
    text: L('<tool name="read">', '<arg name="path">d.txt</arg>', "</tool></function>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "json-body",
    why: "③ body 本身是 JSON 对象 ⇒ 当参数表",
    text: L('<tool name="bash">', '{"command": "echo hi", "timeout": 5}', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "json-body-unknown-key",
    why: "③ 的拒绝面：JSON 体里有 schema 外的键",
    text: L('<tool name="bash">', '{"cmd": "echo hi"}', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "single-required",
    why: "⑤ 没有「唯一参数」但「唯一必填」⇒ 也算得出",
    text: L('<tool name="edit">', "just a string", "</tool>"),
    allowed: ["edit"],
    tools: [EDIT],
  },
  {
    id: "ambiguous",
    why: "判不出参数 ⇒ 拒派（宁可明说）",
    text: L('<tool name="flag">', "whatever", "</tool>"),
    allowed: ["flag"],
    tools: [FLAG],
  },
  {
    id: "coerce-int",
    why: "按 schema 转 integer",
    text: L('<tool name="bash">', '<arg name="command">e</arg>', '<arg name="timeout">30</arg>', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "coerce-int-fallback",
    why: "转不动 ⇒ 原样保留字符串 + diag（不许静默丢）",
    text: L('<tool name="bash">', '<arg name="command">e</arg>', '<arg name="timeout">soon</arg>', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "coerce-bool",
    why: "按 schema 转 boolean",
    text: L('<tool name="flag">', '<arg name="on">TRUE</arg>', '<arg name="n">1.5</arg>', "</tool>"),
    allowed: ["flag"],
    tools: [FLAG],
  },
  {
    id: "truncated",
    why: "没闭合 ⇒ 整块拒派（半截命令不许执行）",
    text: L('<tool name="bash">', '<arg name="command">', "rm -rf /"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "name-rejected",
    why: "白名单外 ⇒ 拒派",
    text: L('<tool name="nope">', "x", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "no-name",
    why: "开标签没名字 ⇒ 拒派",
    text: L("<tool>", "x", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "inline-mention",
    why: "行内「提到」标签不算调用（不许吃掉正文）",
    text: "正文里说一句 <tool name=\"bash\"> 但不是调用",
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "two-blocks",
    why: "多个块 ⇒ 多个调用，顺序保持",
    text: L('<tool name="read">', '<arg name="path">a</arg>', "</tool>", '<tool name="read">', '<arg name="path">b</arg>', "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "nested",
    why: "嵌套开标签：只派最后一个（不许跨块吞）",
    text: L('<tool name="read">', '<tool name="read">', '<arg name="path">x</arg>', "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "arg-unclosed",
    why: "参数开标签有、收尾没 ⇒ 拒派",
    text: L('<tool name="bash">', '<arg name="command">ls', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "zero-width",
    why: "标签名里夹零宽字符的收尾也认",
    text: L('<tool name="read">', '<arg name="path">z</arg>', "</in\u200bvoke>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "empty",
    why: "空正文",
    text: "",
    allowed: ["bash"],
    tools: [BASH],
  },
];


// ── 补充用例：把注释里记的**真实生产形状**逐条钉住 ─────────────────────
const EDIT1 = tool("edit1", { path: { type: "string" }, content: { type: "string" } }, ["path"]);
const OBJ = tool("obj", { payload: { type: "object" }, n: { type: "number" } }, ["payload"]);

CASES.push(
  {
    id: "single-required-1of2",
    why: "⑤ 两个参数、只有一个必填 ⇒ 用那一个",
    text: L('<tool name="edit1">', "body text", "</tool>"),
    allowed: ["edit1"],
    tools: [EDIT1],
  },
  {
    id: "attr-quotes",
    why: "属性值的三种引号形态（双/单/无）",
    text: L("<tool name='bash' command=ls timeout='30'>", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "name-with-spaces",
    why: "name 两侧空白要 strip",
    text: L('<tool name="  bash  ">', '<arg name="command">ls</arg>', "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "uppercase-tag",
    why: "标签大小写不敏感",
    text: L('<TOOL NAME="bash">', '<ARG NAME="command">ls</ARG>', "</TOOL>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "args-suffix-close",
    why: "</args> 这类变体也算参数收尾（</arg[a-z]*>）",
    text: L('<tool name="bash">', '<arg name="command">ls', "</args>", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "arg-no-name",
    why: "参数开标签没名字 ⇒ 拒派（不许瞎认）",
    text: L('<tool name="bash">', "<arg>", "ls", "</arg>", "</tool>"),
    allowed: ["bash"],
    tools: [BASH],
  },
  {
    id: "arg-close-parameter",
    why: "开 <arg> 收 </parameter>（混写）",
    text: L('<tool name="read">', '<arg name="path">p', "</parameter>", "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "json-body-array",
    why: "③ body 是 JSON 数组 ⇒ 不是 dict ⇒ 退回单参数规则",
    text: L('<tool name="read">', '["x"]', "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "json-body-not-json",
    why: "③ body 不是 JSON ⇒ 退回单参数规则",
    text: L('<tool name="read">', "{not json}", "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "coerce-object-ok",
    why: "type=object 且 body 是合法 JSON ⇒ 转成对象值",
    text: L('<tool name="obj">', '<arg name="payload">', '{"a": 1}', "</arg>", '<arg name="n">2.5</arg>', "</tool>"),
    allowed: ["obj"],
    tools: [OBJ],
  },
  {
    id: "coerce-object-bad",
    why: "type=object 但 JSON 非法 ⇒ 原样字符串 + arg_json_fallback",
    text: L('<tool name="obj">', '<arg name="payload">', "{oops}", "</arg>", "</tool>"),
    allowed: ["obj"],
    tools: [OBJ],
  },
  {
    id: "multiline-value",
    why: "参数值跨多行、标签各占一行 ⇒ 只去掉紧邻标签的那个换行",
    text: L('<tool name="edit1">', '<arg name="content">', "第一行", "  第二行", "</arg>", "</tool>"),
    allowed: ["edit1"],
    tools: [EDIT1],
  },
  {
    id: "crlf",
    why: "CRLF 换行同样只去一个",
    text: '<tool name="read">\r\n<arg name="path">\r\nc.txt\r\n</arg>\r\n</tool>',
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "empty-allowed",
    why: "白名单为空 ⇒ 一律拒派",
    text: L('<tool name="bash">', '<arg name="command">ls</arg>', "</tool>"),
    allowed: [],
    tools: [BASH],
  },
  {
    id: "junk-multi",
    why: "块收尾后跟多个外来残片 ⇒ 全部剥掉",
    text: L('<tool name="read">', '<arg name="path">a</arg>', "</tool>", "</function>", "<tool_call>", "</tool_call>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "text-around-block",
    why: "调用块前后各有正文 ⇒ spans 只覆盖块",
    text: L("前面的正文", '<tool name="read">', '<arg name="path">a</arg>', "</tool>", "后面的正文"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "attr-overridden-by-arg",
    why: "同名参数：<arg> 覆盖开标签属性",
    text: L('<tool name="read" path="from-attr">', '<arg name="path">from-arg</arg>', "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "three-levels",
    why: "三层嵌套开标签（上游写残的极端形状）",
    text: L('<tool name="read">', '<tool name="read">', '<tool name="read">', '<arg name="path">x</arg>', "</tool>"),
    allowed: ["read"],
    tools: [READ],
  },
  {
    id: "no-props",
    why: "工具没有任何参数（schema 空）且 body 空 ⇒ 派出空参数表",
    text: L('<tool name="noop">', "</tool>"),
    allowed: ["noop"],
    tools: [tool("noop", {}, [])],
  },
  {
    id: "foreign-close-zw",
    why: "零宽字符在标签名**之前**才被容忍（</invoke>）",
    text: L('<tool name="read">', '<arg name="path">a</arg>', "</\u200binvoke>"),
    allowed: ["read"],
    tools: [READ],
  },
);

const STRIP_CASES = [
  { id: "strip-whole-block", text: L("你好", '<tool name="read">', '<arg name="path">a</arg>', "</tool>", "再见") },
  { id: "strip-orphan-arg", text: L("派发后残留", '<arg name="path">a</arg>') },
  { id: "strip-dangling-open", text: L("头", '<tool name="read">', "尾") },
  { id: "strip-backtick", text: "正文讨论 <arg> 与 </arg> 但不该被吃：\u0060</parameter>\u0060" },
];

// ⚠️ TS 的 spans 是 **UTF-16 下标**，Rust 侧用**码点**下标 ⇒ 表里统一换算成码点，
//    否则含 emoji 的正文两边永远对不上（2026-12-12 建表时定的口径）。
const cpSpan = (t, i) => Array.from(t.slice(0, i)).length;

function runCase(c) {
  const parsed = pyLoads(JSON.stringify(c.tools));
  const specs = parsed.ok ? toolSpecs(parsed.value) : new Map();
  const d = {};
  const r = extractTagCalls(c.text, c.allowed, specs, d);
  return {
    id: c.id,
    why: c.why,
    text: c.text,
    allowed: c.allowed,
    tools: c.tools,
    spans: r.spans.map(([s, e]) => [cpSpan(c.text, s), cpSpan(c.text, e)]),
    expect: { calls: r.calls, blocked: r.blocked, truncated: r.truncated },
    diag: d,
    strip_all: stripAllTagBlocks(c.text),
    strip_dangling: stripDanglingTags(c.text, false),
    strip_dangling_aggressive: stripDanglingTags(c.text, true),
  };
}

function runCorpus() {
  const idx = JSON.parse(readFileSync(ROOT + "/corpus/index.json", "utf8"));
  const allowed = idx.allowed || [];
  const items = [];
  for (const it of idx.items || []) {
    const text = it.text ?? readFileSync(ROOT + "/corpus/" + it.file, "utf8");
    const r = extractTagCalls(text, allowed, new Map(), {});
    const sa = stripAllTagBlocks(text);
    const sd = stripDanglingTags(text, false);
    items.push({
      id: it.id,
      spans: r.spans.map(([s, e]) => [cpSpan(text, s), cpSpan(text, e)]),
      expect: { calls: r.calls, blocked: r.blocked, truncated: r.truncated },
      strip_all_len: sa.length,
      strip_all_hash: fnv1a(sa),
      strip_dangling_len: sd.length,
      strip_dangling_hash: fnv1a(sd),
    });
  }
  return { allowed, count: items.length, items };
}

const out = {
  meta: {
    generated_by: "tools/gen_tag_vectors.mjs",
    count: CASES.length + STRIP_CASES.length,
    corpus_count: 0,
    note: "期望来自 TS 实现（在跑的那份）；不许手改，改语义先改 tags.ts 再重跑",
  },
  cases: CASES.map(runCase),
  strips: STRIP_CASES.map((c) => ({
    id: c.id,
    text: c.text,
    strip_all: stripAllTagBlocks(c.text),
    strip_dangling: stripDanglingTags(c.text, false),
    strip_dangling_aggressive: stripDanglingTags(c.text, true),
  })),
  corpus: runCorpus(),
};
out.meta.corpus_count = out.corpus.count;

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/tag_vectors.json";
if (check) {
  const cur = readFileSync(path, "utf8");
  if (cur !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_tag_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致（" + out.meta.count + " 合成 + " + out.meta.corpus_count + " 语料）");
} else if (write) {
  (await import("node:fs")).writeFileSync(path, text);
  console.log("写出 tools/fixtures/tag_vectors.json（" + out.meta.count + " 合成 + " + out.meta.corpus_count + " 语料）");
} else {
  console.log(JSON.stringify(out.cases.slice(0, 3), null, 1));
}
