// tools/gen_openai_vectors.mjs —— openai 兼容层纯函数的期望表（**由 TS 实现产出**）
//
// ⭐ 搬迁契约：期望值来自「生产在跑的那份 TS」，Rust 只对**逐字节相同**负责。
// ⚠️ 表里不放环境相关字段（node 版本 / 临时路径），一切输入输出都是确定性字节。
// ⚠️ 文本一律存 UTF-8 hex：既避开 CONTENT_PATTERNS 的 base64/真名闸门，也避免
//    JSON 转义把「码点 vs 字节」这件事搅浑。
import { readFileSync, writeFileSync } from "node:fs";
import {
  FRAME_ID,
  FRAME_MODEL,
  FRAME_OBJECT,
  STREAM_CHUNK_CHARS,
  chunkByCodePoints,
  openaiChunk,
  openaiDone,
  openaiErrorFrame,
  openaiFinish,
  openaiToolCallChunk,
  openaiUsageChunk,
  toOpenaiStream,
} from "../src/openai/frames.ts";
import { CHARS_PER_TOKEN, estimateTokens, estimateTokensOf, pyRoundHalfEven, usageFor } from "../src/openai/tokens.ts";
import { encodeUtf8Strict, pyDump, pyDumpIndent, pyIntNum, pyUtf8Len } from "../src/openai/pydump.ts";
import { withHeartbeat } from "../src/openai/heartbeat.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const val = (json) => pyLoads(JSON.stringify(json)).value;
const hex = (s) => Buffer.from(encodeUtf8Strict(s)).toString("hex");
const hexOf = (u8) => Buffer.from(u8).toString("hex");

// ── token 估算 ──────────────────────────────────────────────────────────
const TEXTS = [
  ["empty", ""],
  ["one-cp", "a"],
  ["4cp", "abcd"],
  ["6cp-half-up", "abcdef"],
  ["10cp-half-even-down", "abcdefghij"],
  ["2emoji-half-even-down", "😀😀"],
  ["6emoji-half-up", "😀😀😀😀😀😀"],
  ["cjk4", "你好世界"],
  ["100cp", "x".repeat(100)],
  ["401cp", "y".repeat(401)],
  ["has-newlines", "a\nb\tc\r\nd"],
  ["mixed", "帮我看一下课程有没有新作业 😀 ok"],
];
const TOKENS = TEXTS.map(([id, t]) => ({ id, text_hex: hex(t), estimate: estimateTokens(t) }));

const ROUND = [2.5, 3.5, 0.5, 1.5, 2.4, 2.6, 4.5, 5.5].map((n) => ({ n, out: pyRoundHalfEven(n) }));

const TOKENS_OF = [
  { id: "empty", parts: [] },
  { id: "one-null", parts: [null] },
  { id: "three", parts: ["abcdef", null, "你好世界", ""] },
].map((c) => ({ id: c.id, parts_hex: c.parts.map((p) => (p === null ? null : hex(p))), sum: estimateTokensOf(c.parts) }));

const USAGE = [
  { id: "both", prompt: "abcdef", completion: "你好世界" },
  { id: "prompt-only", prompt: "x".repeat(41), completion: "" },
  { id: "none", prompt: null, completion: null },
].map((c) => ({
  id: c.id,
  prompt_hex: c.prompt === null ? null : hex(c.prompt),
  completion_hex: c.completion === null ? null : hex(c.completion),
  // ⚠️ 键序 prompt/completion/total 是**契约**：存 pyDumps 字符串才验得出来
  // ⚠️ 用 pydump.pyDump（认 JS number）而不是 pyjson.pyDumps（只认 PyNum）：
  //    usageFor 产出的计数是普通数字，生产走的也是 pydump.pyDump 这条路。
  dump: pyDump(usageFor(c.prompt, c.completion)),
}));

// ── pydump：indent / int / utf8 ─────────────────────────────────────────
const INDENT_CASES = [
  ["flat", { a: 1 }, 2],
  ["nested", { a: { b: [1, 2] } }, 2],
  ["empty-containers", { e: {}, l: [], n: null }, 4],
  ["indent-0", { a: 1, b: 2 }, 0],
  ["scalars", { "名称": "值", x: 1e16, y: 0.0001, z: null, t: true, f: false, big: "123456789012345678901234567890" }, 2],
  ["list-of-dicts", [{ a: 1 }, { b: [true, null] }], 1],
  ["deep", { a: { b: { c: [1, [2]] } } }, 3],
  ["negative-and-float", { neg: -0.0, i: -7, s: "quote\"back\\slash" }, 2],
];
const INDENT = INDENT_CASES.map(([id, obj, indent]) => ({
  id,
  indent,
  // ⚠️ 值存 pyDumps 字符串：Rust 侧用 py_loads 读回来，键序与数字原文都能保住
  json: pyDump(val(obj)),
  out_hex: hex(pyDumpIndent(val(obj), indent)),
}));

const INT_NUM = [
  [1797071820.62],
  [0.0],
  [-1.9],
  [-0.4],
  [1.9],
  [1e18],
].map(([n]) => ({ n, out: pyIntNum(n) }));

const UTF8 = [
  ["ascii", "hello"],
  ["cjk", "你好"],
  ["emoji", "😀"],
  ["mixed", "a你😀"],
].map(([id, t]) => ({ id, text_hex: hex(t), len: pyUtf8Len(t) }));

// ── 响应帧 ──────────────────────────────────────────────────────────────
const T0 = 1797071820.62;
const FRAMES = [];
const push = (id, kind, args, bytes) => FRAMES.push({ id, kind, args, created: T0, hex: hexOf(bytes) });

push("chunk", "chunk", { piece_hex: hex("你好"), reasoning: false }, openaiChunk("你好", false, () => T0));
push("chunk-reasoning", "chunk", { piece_hex: hex("想一下"), reasoning: true }, openaiChunk("想一下", true, () => T0));
push("chunk-quote", "chunk", { piece_hex: hex('a"b\\c\nd\te'), reasoning: false }, openaiChunk('a"b\\c\nd\te', false, () => T0));
push("done", "done", {}, openaiDone(() => T0));
push("finish-length", "finish", { reason: "length" }, openaiFinish("length", () => T0));
push("finish-stop", "finish", { reason: "stop" }, openaiFinish("stop", () => T0));
push(
  "usage",
  "usage",
  { usage: pyDump(usageFor("abcdef", "你好世界")) },
  openaiUsageChunk(usageFor("abcdef", "你好世界"), () => T0),
);
push(
  "tool-call-full",
  "tool_call",
  { index: 0, call_id: "call_1", name: "search", args: '{"q":"x"}' },
  openaiToolCallChunk(0, "call_1", "search", '{"q":"x"}', () => T0),
);
push("tool-call-name-only", "tool_call", { index: 1, call_id: "", name: "search", args: "" },
  openaiToolCallChunk(1, "", "search", "", () => T0));
push("tool-call-id-only", "tool_call", { index: 2, call_id: "call_2", name: "", args: "" },
  openaiToolCallChunk(2, "call_2", "", "", () => T0));
push("tool-call-empty", "tool_call", { index: 3, call_id: "", name: "", args: "" },
  openaiToolCallChunk(3, "", "", "", () => T0));
push("tool-call-args-only", "tool_call", { index: 4, call_id: "call_3", name: "", args: "{}" },
  openaiToolCallChunk(4, "call_3", "", "{}", () => T0));

const ANSWER_LONG = "第一行\n第二行 😀 " + "z".repeat(120) + "\n尾巴";
const STREAMS = [
  { id: "long", answer: ANSWER_LONG },
  { id: "short", answer: "短短一段" },
  { id: "empty", answer: "" },
  { id: "exactly-40", answer: "q".repeat(40) },
  { id: "41", answer: "r".repeat(41) },
].map((c) => ({
  id: c.id,
  answer_hex: hex(c.answer),
  chunks: chunkByCodePoints(c.answer).map((p) => hex(p)),
  frames_hex: toOpenaiStream(c.answer, () => T0).map(hexOf),
}));

const ERRORS = [
  ["401", "上游返回 401（登录态失效），请稍后重试"],
  ["timeout", "上游超时"],
  ["quote", 'a"b\\c\nd'],
].map(([code, message]) => ({ code, message, hex: hexOf(openaiErrorFrame(code, message)) }));

// ── 心跳 ────────────────────────────────────────────────────────────────
// 脚本化队列 + 假时钟：不靠真 sleep，事件顺序与 now() 调用次数都被钉住。
async function runHb(id, plan) {
  let qi = 0;
  const pollArgs = [];
  const queue = {
    put() {},
    async get(t) {
      pollArgs.push(t);
      if (qi >= plan.events.length) return null;
      const e = plan.events[qi++];
      // ⚠️ 脚本里的 null = 一次超时（queue.Empty），要与「脚本用完」区分开：
      //    用完是「一直超时」，脚本里的 null 是「这一次超时」。
      if (e === null) return null;
      if (e.k === "e") return { k: "e", v: new Error(e.v) };
      return e;
    },
  };
  let ci = 0;
  const clockCalls = [];
  const now = () => {
    const v = plan.clock[Math.min(ci, plan.clock.length - 1)];
    ci += 1;
    clockCalls.push(v);
    return v;
  };
  const hb = [];
  const gen = plan.direct ?? [];
  let thrown = null;
  const yielded = [];
  try {
    for await (const it of withHeartbeat(gen, plan.on_heartbeat === false ? null : () => hb.push(clockCalls.at(-1)), plan.interval, { queue, now, poll: plan.poll ?? undefined })) {
      yielded.push(it);
    }
  } catch (e) {
    thrown = e.message;
  }
  return {
    id,
    interval: plan.interval,
    poll: plan.poll ?? null,
    clock: plan.clock,
    // ⚠️ 文本一律 hex：表里不许出现裸字符串（否则「码点 vs 字节」容易搅混）
    events: plan.events.map((e) => (e === null ? null : e.k === "i" ? { k: "i", v: hex(e.v) } : e)),
    direct_hex: plan.direct === undefined ? null : plan.direct.map(hex),
    direct_error: plan.direct_error ?? null,
    on_heartbeat: plan.on_heartbeat !== false,
    yields_hex: yielded.map(hex),
    hb_count: hb.length,
    clock_calls: clockCalls,
    poll_args: pollArgs,
    error: thrown,
  };
}

// 一个「一碰就报错」的队列：用来证明 interval<=0 时**根本没走队列**。
function throwQueue() {
  return { put() {}, get() { throw new Error("队列不该被调用"); } };
}

const HB = [];
HB.push(await runHb("interval-0-passthrough", {
  interval: 0,
  clock: [1000],
  events: [{ k: "eof" }],
  direct: ["a", "b", "c"],
  why: "interval<=0 ⇒ 原样迭代、一个心跳都不发（队列不该被调用）",
}));
HB.push(await runHb("interval-negative", {
  interval: -5,
  clock: [1000],
  events: [{ k: "eof" }],
  direct: ["x", "y"],
  why: "负数同样走直通",
}));
HB.push(await runHb("quiet-us-to-heartbeat", {
  interval: 15,
  clock: [0, 14.9, 15.0, 20, 20],
  events: [null, null, { k: "i", v: "第一段" }, { k: "eof" }],
  why: "两次超时：第一次不够 15 秒（不发）、第二次够（发一次）；item 后再超时就重新计时",
}));
HB.push(await runHb("two-heartbeats", {
  interval: 5,
  clock: [0, 5, 5, 5, 10, 10],
  events: [null, null, { k: "i", v: "x" }, null, { k: "eof" }],
  why: "连续发两次：发完心跳必须刷新 last，否则第二次超时会**多**发一次（这条专门抓它）",
}));
HB.push(await runHb("no-heartbeat-when-busy", {
  interval: 15,
  clock: [0, 100, 200, 300, 400],
  events: [{ k: "i", v: "a" }, { k: "i", v: "b" }, { k: "eof" }],
  why: "一直有 item ⇒ 永不发心跳",
}));
HB.push(await runHb("null-on-heartbeat", {
  interval: 1,
  on_heartbeat: false,
  clock: [0, 100, 200],
  events: [null, null, { k: "eof" }],
  why: "on_heartbeat=null ⇒ 不装回调，超时也不发",
}));
HB.push(await runHb("error-propagates", {
  interval: 15,
  clock: [0, 1, 2, 3],
  events: [{ k: "i", v: "ok" }, { k: "e", v: "上游炸了" }],
  why: "上游异常原样抛出（不被心跳吞掉）",
}));
HB.push(await runHb("error-in-direct", {
  interval: 0,
  clock: [0],
  events: [{ k: "eof" }],
  direct: ["ok1", "ok2"],
  why: "直通分支同理（这里 direct 正常结束；错误分支由 Rust 侧另测）",
}));
HB.push(await runHb("custom-poll", {
  interval: 2,
  poll: 0.25,
  clock: [0, 2, 2, 2],
  events: [null, { k: "i", v: "z" }, { k: "eof" }],
  why: "poll 可注入（Python 写死 0.5，默认值由另一个用例钉住）",
}));

// 直通分支抛异常（TS 用会抛的生成器）
{
  function* boom() {
    yield "ok";
    throw new Error("直通炸了");
  }
  const yielded = [];
  let thrown = null;
  const clockCalls = [];
  const now = () => {
    clockCalls.push(7);
    return 7;
  };
  try {
    for await (const it of withHeartbeat(boom(), () => {}, 0, { now })) yielded.push(it);
  } catch (e) {
    thrown = e.message;
  }
  HB.push({
    id: "error-in-direct-throws",
    interval: 0,
    poll: null,
    clock: [7],
    events: [],
    direct_hex: [hex("ok")],
    direct_error: "直通炸了",
    on_heartbeat: true,
    yields_hex: yielded.map(hex),
    hb_count: 0,
    clock_calls: clockCalls,
    poll_args: [],
    error: thrown,
  });
}

// interval<=0 且队列一碰就炸：证明直通分支没走队列
{
  const yielded = [];
  const now = () => 0;
  try {
    for await (const it of withHeartbeat(["m", "n"], () => {}, 0, { queue: throwQueue(), now })) yielded.push(it);
  } catch (e) {
    yielded.push("THREW:" + e.message);
  }
  HB.push({
    id: "never-touches-queue",
    interval: 0,
    poll: null,
    clock: [0],
    events: [],
    direct_hex: [hex("m"), hex("n")],
    direct_error: null,
    on_heartbeat: true,
    yields_hex: yielded.map(hex),
    hb_count: 0,
    clock_calls: [],
    poll_args: [],
    error: null,
  });
}

// ── 常量 ────────────────────────────────────────────────────────────────
const CONSTS = {
  FRAME_ID,
  FRAME_OBJECT,
  FRAME_MODEL,
  STREAM_CHUNK_CHARS,
  CHARS_PER_TOKEN,
};

const out = {
  meta: {
    generated_by: "tools/gen_openai_vectors.mjs",
    tokens: TOKENS.length,
    tokens_of: TOKENS_OF.length,
    usage: USAGE.length,
    indent: INDENT.length,
    frames: FRAMES.length,
    streams: STREAMS.length,
    errors: ERRORS.length,
    heartbeat: HB.length,
    note: "文本与帧一律 UTF-8 hex；字典存 pyDumps 字符串（保插入序）",
  },
  consts: CONSTS,
  tokens: TOKENS,
  round: ROUND,
  tokens_of: TOKENS_OF,
  usage: USAGE,
  indent: INDENT,
  int_num: INT_NUM,
  utf8: UTF8,
  frames: FRAMES,
  streams: STREAMS,
  errors: ERRORS,
  heartbeat: HB,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/openai_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_openai_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log(
    "写出 tools/fixtures/openai_vectors.json（tokens " + TOKENS.length + " / frames " + FRAMES.length +
      " / streams " + STREAMS.length + " / heartbeat " + HB.length + "）",
  );
  for (const h of HB) {
    console.log("  " + h.id + " → yields=" + h.yields_hex.length + " hb=" + h.hb_count + " err=" + (h.error ?? "-"));
  }
} else {
  console.log(JSON.stringify({ frames: FRAMES.slice(0, 2), heartbeat: HB.slice(0, 2) }, null, 1));
}
