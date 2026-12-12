// tools/gen_upstream_vectors.mjs —— 用 **TS 实现**生成 upstream 纯函数层的期望表
//
// 覆盖：headers（含 urllib 两处改写）/ body（键序=字节序）/ sse（分块、CR、坏 JSON、非 dict）。
import { readFileSync, writeFileSync } from "node:fs";
import { buildHeaders, wireHeaders } from "../src/upstream/headers.ts";
import { buildChatBody } from "../src/upstream/body.ts";
import { parseSseChunks, chatOnce } from "../src/upstream/sse.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

// ⚠️ 字节块存成**字节数值数组**：仓库 content check 有一条（隐形的）「长不透明串」
//    规则，会把表里的长 base64/hex 当成疑似凭证拦下来（2026-12-12 两次踩过）。
const byteArray = (buf) => Array.from(buf);
const bytes = (s) => Buffer.from(s, "utf8");

// ── headers ─────────────────────────────────────────────────────────────
const HEADER_CFGS = [
  {
    id: "plain",
    why: "普通凭证 + 非 sse",
    cfg: { cookie: "ai-poly=abc; x=1", token: "T0KEN", zhsuid: "u1" },
    sse: false,
  },
  {
    id: "sse",
    why: "sse 变体的 accept 不同",
    cfg: { cookie: "ai-poly=abc", token: "T", zhsuid: "u" },
    sse: true,
  },
  {
    id: "chinese-cookie",
    why: "中文 cookie ⇒ urllib latin-1 兜底把非 ASCII 落成 ?，且键名 capitalize",
    cfg: { cookie: "name=中文; v=1", token: "T", zhsuid: "u" },
    sse: false,
  },
  {
    id: "empty",
    why: "空凭证也要带这几个 header（值是空串）",
    cfg: { cookie: "", token: "", zhsuid: "" },
    sse: false,
  },
];

const HEADERS = HEADER_CFGS.map((c) => {
  const raw = buildHeaders(c.cfg, c.sse);
  return { id: c.id, why: c.why, cfg: c.cfg, sse: c.sse, built: raw, wire: wireHeaders(raw) };
});

// ── body ────────────────────────────────────────────────────────────────
const BODY_CASES = [
  {
    id: "basic",
    why: "普通问句：键序就是字节序（appCode/userNid/question/metadata/msgId）",
    input: { appCode: "app", question: "你好", model: "deepseek-v4.1-flash", userNid: "uid-1", now: 1765500000, rand: "1234567890" },
    env: {},
  },
  {
    id: "clean-time",
    why: "cleanTime 非空 ⇒ 追加在 configMsg 末尾",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", cleanTime: "2026-12-12 20:00:00", now: 1765500001, rand: "9876543210" },
    env: {},
  },
  {
    id: "clean-time-empty",
    why: "cleanTime 是空串 ⇒ 不带这个键",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", cleanTime: "", now: 1, rand: "1111111111" },
    env: {},
  },
  {
    id: "env-task",
    why: "POLYMAS_SYSTEM_PROMPT=task ⇒ 换成 TASK_PROMPT",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", now: 2, rand: "2222222222" },
    env: { POLYMAS_SYSTEM_PROMPT: " task " },
  },
  {
    id: "env-custom",
    why: "custom:<文本> ⇒ 用它（原串切前 7 个字符）",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", now: 3, rand: "3333333333" },
    env: { POLYMAS_SYSTEM_PROMPT: "custom:  你是一个测试助手  " },
  },
  {
    id: "env-custom-empty",
    why: "custom: 后面是空的 ⇒ 回落 SYSTEM_PROMPT",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", now: 4, rand: "4444444444" },
    env: { POLYMAS_SYSTEM_PROMPT: "custom:   " },
  },
  {
    id: "env-garbage",
    why: "写错的值 ⇒ SYSTEM_PROMPT（不误改行为）",
    input: { appCode: "app", question: "q", model: "m", userNid: "u", now: 5, rand: "5555555555" },
    env: { POLYMAS_SYSTEM_PROMPT: "persona" },
  },
  {
    id: "multiline-question",
    why: "问句带换行/引号/emoji ⇒ dumps 的转义规则",
    input: { appCode: "app", question: "第一行\n第二行 \"引号\" 😀", model: "m", userNid: "u", now: 6, rand: "6666666666" },
    env: {},
  },
];

const BODIES = BODY_CASES.map((c) => {
  const r = buildChatBody({ ...c.input, env: c.env });
  return { id: c.id, why: c.why, input: c.input, env: c.env, json: r.json, msg_id: r.msgId };
});

// ── sse ─────────────────────────────────────────────────────────────────
function chunksOf(text, sizes) {
  const buf = bytes(text);
  const out = [];
  let i = 0;
  for (const n of sizes) {
    if (i >= buf.length) break;
    out.push(buf.subarray(i, i + n));
    i += n;
  }
  if (i < buf.length) out.push(buf.subarray(i));
  return out.map((c) => byteArray(c));
}

const SSE_CASES = [
  {
    id: "simple",
    why: "单个完整事件",
    chunks: chunksOf('event: ANSWER\ndata: {"text": "hi"}\n\n', [1024]),
  },
  {
    id: "split-lines",
    why: "TCP 把 data 行切成两半 ⇒ 必须拼回一行",
    chunks: chunksOf('event: ANSWER\ndata: {"text": "hello world"}\n\n', [10, 7, 5, 1024]),
  },
  {
    id: "split-multibyte",
    why: "分块切在多字节汉字中间 ⇒ 逐行 decode 后仍正确",
    // 边界要真的落在汉字中间：前缀 29 字节后是「中」(29..32)，切在 31 就在它里面
    chunks: chunksOf('event: ANSWER\ndata: {"text": "中文测试"}\n\n', [31, 2, 3, 1024]),
  },
  {
    id: "crlf",
    why: "CRLF 行尾 ⇒ strip 去掉 \\r",
    chunks: chunksOf('event: ANSWER\r\ndata: {"text": "a"}\r\n\r\n', [1024]),
  },
  {
    id: "many-events",
    why: "reasoning + answer + 未知事件名",
    chunks: chunksOf(
      'event: REASONING\ndata: {"text": "想"}\n\nevent: ANSWER\ndata: {"text": "答"}\n\nevent: OTHER\ndata: {"text": "x"}\n\n',
      [1024],
    ),
  },
  {
    id: "out-complete",
    why: "OUT_COMPLETE 带全量文本",
    chunks: chunksOf('event: OUT_COMPLETE\ndata: {"text": "全文"}\n\n', [1024]),
  },
  {
    id: "broken-json",
    why: "data 不是合法 JSON ⇒ 合成 __sse_parse_error__ 留痕（不许静默丢）",
    chunks: chunksOf('event: ANSWER\ndata: {"text": "x" \n\n', [1024]),
  },
  {
    id: "empty-data",
    why: "事件没带 data ⇒ 静默跳过（正常空事件）",
    chunks: chunksOf("event: ANSWER\n\n", [1024]),
  },
  {
    id: "empty-event",
    why: "event: 后面没内容 ⇒ ev 为空串 ⇒ 不触发",
    chunks: chunksOf('event:\ndata: {"text": "x"}\n\n', [1024]),
  },
  {
    id: "lowercase-answer",
    why: "小写 answer 落 else 分支（事件名大小写敏感）",
    chunks: chunksOf('event: answer\ndata: {"text": "x"}\n\n', [1024]),
  },
  {
    id: "non-dict",
    why: "载荷是数组 ⇒ Python 抛 AttributeError；出错前的事件要保留",
    chunks: chunksOf('event: ANSWER\ndata: {"text": "ok"}\n\nevent: ANSWER\ndata: [1,2]\n\n', [1024]),
  },
  {
    id: "no-trailing-newline",
    why: "EOF 前的半行也要处理（readline 在 EOF 返回残余）",
    chunks: chunksOf('event: ANSWER\ndata: {"text": "tail"}', [1024]),
  },
  {
    id: "comments",
    why: "注释行/未知前缀不动状态",
    chunks: chunksOf(': keepalive\nfoo: bar\nevent: ANSWER\ndata: {"text": "y"}\n\n', [1024]),
  },
  {
    id: "invalid-utf8",
    why: "非法 UTF-8 字节 ⇒ replace 成 U+FFFD（不中断）",
    chunks: [
      byteArray(Buffer.concat([bytes('event: ANSWER\ndata: {"text": "'), Buffer.from([0xff]), bytes('"}\n\n')])),
    ],
  },
];

const SSE = SSE_CASES.map((c) => {
  const bufs = c.chunks.map((a) => Buffer.from(a));
  const r = parseSseChunks(bufs);
  return { id: c.id, why: c.why, chunks: c.chunks, events: r.events, error: r.error };
});

const FOLD = [
  {
    id: "fold-answer-reasoning",
    events: [["reasoning", "想"], ["answer", "答"], ["answer", "案"]],
  },
  {
    id: "fold-out-complete",
    events: [["OUT_COMPLETE", "全文"], ["answer", "增"]],
  },
  {
    id: "fold-out-complete-only",
    events: [["out_complete", "全文"]],
  },
  {
    id: "fold-unknown",
    events: [["OTHER", "x"], ["answer", "y"]],
  },
].map((c) => ({ id: c.id, events: c.events, result: chatOnce(c.events) }));

const out = {
  meta: {
    generated_by: "tools/gen_upstream_vectors.mjs",
    headers: HEADERS.length,
    bodies: BODIES.length,
    sse: SSE.length,
    folds: FOLD.length,
    note: "期望来自 TS 实现；sse 的 chunks 是 hex 字节（base64 会被 content check 误拦），分块边界是判据的一部分",
  },
  headers: HEADERS,
  bodies: BODIES,
  sse: SSE,
  folds: FOLD,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/upstream_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_upstream_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log(
    "写出 tools/fixtures/upstream_vectors.json（headers " +
      out.meta.headers +
      " / bodies " +
      out.meta.bodies +
      " / sse " +
      out.meta.sse +
      " / folds " +
      out.meta.folds +
      "）",
  );
  for (const s of SSE) {
    console.log("  sse " + s.id + " → " + JSON.stringify(s.events) + (s.error ? " err=" + s.error : ""));
  }
} else {
  console.log(JSON.stringify(out.headers.slice(0, 2), null, 1));
}
