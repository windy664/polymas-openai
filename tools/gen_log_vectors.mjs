// tools/gen_log_vectors.mjs —— 日志层纯文本部分的期望表（**由 TS 实现产出**）
//
// ⭐ 三件事决定了这张表的形状：
//   ① 日志是「给人看的一行」⇒ 期望值存整行的 UTF-8 hex（连空格都不能差）
//   ② 时间戳的 hms 与本机时区有关 ⇒ 期望行里的 hms 被替换成 @HMS@，Rust 侧也传 @HMS@
//      ⇒ 表里**不出现**「跑在哪台机器上」，时区单独由 Intl（ICU 时区库）当独立判据
//   ③ 字典一律存 pyDumps 字符串（保插入序）
import { readFileSync, writeFileSync } from "node:fs";
import {
  contentEnabled,
  defaultPath,
  expanduser,
  fullEnabled,
  incomingPath,
} from "../src/log/paths.ts";
import { human } from "../src/log/human.ts";
import { shape, summarizeBody } from "../src/log/summarize.ts";
import {
  pyAsFloat,
  pyFixed1,
  pyIntFromStr,
  pyIntOrZero,
  pyRoundTo,
  pyScale,
  pyStrftimeHms,
} from "../src/log/format.ts";
import { pyDump } from "../src/openai/pydump.ts";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const val = (json) => pyLoads(JSON.stringify(json)).value;
const hex = (s) => Buffer.from(s, "utf8").toString("hex");

// ── 开关与路径 ──────────────────────────────────────────────────────────
const PATH_CASES = [
  ["default", {}],
  ["off", { POLYMAS_LOG_FILE: "off" }],
  ["none-lower", { POLYMAS_LOG_FILE: "none" }],
  ["dash", { POLYMAS_LOG_FILE: "-" }],
  ["case-sensitive", { POLYMAS_LOG_FILE: "NONE" }],
  ["padded", { POLYMAS_LOG_FILE: "  /var/log/a.jsonl \t" }],
  ["tilde", { POLYMAS_LOG_FILE: "~/a.jsonl", HOME: "/home/u" }],
  ["tilde-no-home", { POLYMAS_LOG_FILE: "~/a.jsonl" }],
  ["in-off", { POLYMAS_REQLOG_FILE: "off" }],
  ["in-custom", { POLYMAS_REQLOG_FILE: "/tmp/in.jsonl" }],
  ["content-0", { POLYMAS_LOG_CONTENT: "0" }],
  ["content-padded-0", { POLYMAS_LOG_CONTENT: " 0 " }],
  ["content-1", { POLYMAS_LOG_CONTENT: "1" }],
  ["content-empty", { POLYMAS_LOG_CONTENT: "" }],
  ["full-0", { POLYMAS_REQLOG_FULL: "0" }],
  ["full-yes", { POLYMAS_REQLOG_FULL: "yes" }],
];

const PATHS = PATH_CASES.map(([id, env]) => ({
  id,
  env,
  default_path: defaultPath(env),
  incoming_path: incomingPath(env),
  content_enabled: contentEnabled(env),
  full_enabled: fullEnabled(env),
}));

const EXPAND = [
  ["plain", "/a/b", {}],
  ["tilde-home", "~/a", { HOME: "/home/u" }],
  ["tilde-no-env", "~/a", {}],
  ["tilde-only", "~", { HOME: "/home/u" }],
].map(([id, p, env]) => ({ id, p, env, out: expanduser(p, env) }));

// ── 数字 / 字符串格式化 ─────────────────────────────────────────────────
const FIXED1 = [0, 1.25, 1.35, 2.675, 0.05, 1.05, 1234.56, 0.0000001, 19.967, 9.99, 2.5, 123456789.95].map(
  (n) => ({ n, out: pyFixed1(n) }),
);
FIXED1.push({ n: 0, neg_zero: true, out: pyFixed1(-0) });

const ROUND = [
  [1797071820.62, 3],
  [0.0005, 3],
  [2.6745, 3],
  [1.0005, 3],
  [-1.0005, 3],
  [12345.6789, 3],
  [0.1, 0],
  [2.5, 0],
  [1.005, 2],
  [3.5, 0],
].map(([x, d]) => ({ x, digits: d, out: pyRoundTo(x, d) }));

const INT_STR = ["0", "-12", "1_000", "+7", " 42 ", "１２", "abc", "", "12.5", "  ", "\t9\n", "--3", "+"].map(
  (s) => {
    try {
      return { s, ok: pyIntFromStr(s).toString() };
    } catch (e) {
      return { s, py_name: e.pyName, msg: e.message };
    }
  },
);

const INT_OR_ZERO = [null, true, false, 0, 1, -0, 1.5, "42", " 7 ", "", "abc", 1e21].map((v) => {
  const pv = val(v);
  try {
    return { json: pyDumps(pv), ok: pyIntOrZero(pv).toString() };
  } catch (e) {
    return { json: pyDumps(pv), py_name: e.pyName, msg: e.message };
  }
});

const AS_FLOAT = [true, false, 0, 1.5, "x", [], {}, null].map((v) => {
  const pv = val(v);
  try {
    return { json: pyDumps(pv), ok: pyAsFloat(pv) };
  } catch (e) {
    return { json: pyDumps(pv), py_name: e.pyName, msg: e.message };
  }
});

const SCALE = [0, 9999, 10000, 199670, -1, " 20000 ", 999999999999, 100000000].map((v) => {
  const pv = val(v);
  try {
    return { json: pyDumps(pv), out: pyScale(pv) };
  } catch (e) {
    return { json: pyDumps(pv), py_name: e.pyName, msg: e.message };
  }
});

// ── hms：用 Intl（ICU 时区库）当**独立判据**，不用 pyStrftimeHms 自己比自己 ──
function hmsByIcU(epoch, tz) {
  const fmt = new Intl.DateTimeFormat("en-GB", {
    timeZone: tz,
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  // ⚠️ 与 TS/Python 同一条截断规则：先 floor 到整秒再进 Date
  return fmt.format(new Date(Math.floor(epoch) * 1000));
}
const HMS = [
  [0, 0, "UTC"],
  [0, 28800, "Asia/Shanghai"],
  [1797071820, 0, "UTC"],
  [1797071820, 28800, "Asia/Shanghai"],
  [1797071820.99, 28800, "Asia/Shanghai"],
  [-1, 0, "UTC"],
  [86399, 0, "UTC"],
].map(([epoch, offset, tz]) => ({ epoch, offset, tz, hms: hmsByIcU(epoch, tz) }));

// ── 给人看的一行 ────────────────────────────────────────────────────────
const NOW = 1797071820;
const HMS_LOCAL = pyStrftimeHms(NOW);
function humanCase(id, recObj, cap) {
  const rec = val(recObj);
  try {
    const line = human(rec, NOW, () => BigInt(cap));
    // ⚠️ 只替换第一处（行里 hms 只出现一次）
    return {
      id,
      cap: String(cap),
      rec_json: pyDumps(rec),
      expect_hex: hex(line.replace(HMS_LOCAL, "@HMS@")),
    };
  } catch (e) {
    // 抛异常也是一条**契约**（例如 think_ms 是字符串 ⇒ TypeError），照样记下来
    return { id, cap: String(cap), rec_json: pyDumps(rec), py_name: e.pyName, msg: e.message };
  }
}

const HUMAN = [
  humanCase(
    "req-full",
    {
      ts: 1797071820.123,
      event: "request",
      ok: 1,
      model: "kimi-k3.1-pro",
      upstream: "kimi-k3.1-pro",
      ms: 12345,
      first_r_ms: 800,
      think_ms: null,
      prompt_chars: 199670,
      tokens_in: 10,
      tokens_out: 20,
      reasoning_chars: 50000,
      status: 200,
      tool_calls: 0,
      error: "上游超时",
    },
    0,
  ),
  humanCase(
    "req-diff-model",
    { ts: 1, event: "request", ok: 1, model: "glm-5.3", upstream: "kimi-k3.1-pro", ms: 1500 },
    0,
  ),
  humanCase("req-fail", { ts: 1, event: "request", ok: 0, model: "m", upstream: "m", ms: 0 }, 0),
  humanCase("req-missing-optional", { ts: 1, event: "request", ok: 1, ms: 2000 }, 0),
  humanCase(
    "req-cap-hit",
    { ts: 1, event: "request", ok: 1, model: "m", upstream: "m", ms: 1, reasoning_chars: 60000 },
    50000,
  ),
  humanCase(
    "req-cap-zero",
    { ts: 1, event: "request", ok: 1, model: "m", upstream: "m", ms: 1, reasoning_chars: 60000 },
    0,
  ),
  humanCase(
    "req-error-long",
    {
      ts: 1,
      event: "request",
      ok: 0,
      model: "m",
      upstream: "m",
      ms: 1,
      error: "错".repeat(150),
    },
    0,
  ),
  humanCase(
    "req-think-string",
    { ts: 1, event: "request", ok: 1, model: "m", upstream: "m", ms: 1, think_ms: "abc" },
    0,
  ),
  humanCase(
    "ev-basic",
    {
      ts: 1.5,
      event: "warn",
      a: 1,
      b: null,
      c: "",
      d: [1, 2],
      e: { x: 1 },
      f: true,
      g: "中文 空格",
      h: 3.25,
    },
    0,
  ),
  humanCase("ev-no-name", { ts: 1, a: 1 }, 0),
  humanCase("ev-null-name", { ts: 1, event: null, a: 1 }, 0),
];

// ── 隐私摘要 ────────────────────────────────────────────────────────────
function summarizeCase(id, bodyObj, env = {}) {
  const out = summarizeBody(val(bodyObj), env);
  // ⚠️ 用 pydump.pyDump（认 JS number）：summarize 的计数字段是普通数字，不是 PyNum
  return { id, body_json: pyDumps(val(bodyObj)), env, expect: pyDump(out) };
}

const SUMMARIZE = [
  summarizeCase("minimal", {
    model: "kimi-k3.1-pro",
    messages: [{ role: "user", content: "帮我看一下作业" }],
    stream: true,
  }),
  summarizeCase(
    "tools-and-content",
    {
      model: "glm-5.3",
      messages: [
        { role: "system", content: "  你是助手  " },
        { role: "user", content: "帮我查一下" },
        { role: "tool", content: "结果" },
      ],
      tools: [{ type: "function", function: { name: "search" } }, { type: "function", name: "fallback" }],
      max_tokens: 4096,
      stream: false,
    },
    {},
  ),
  summarizeCase(
    "content-off",
    {
      model: "glm-5.3",
      messages: [{ role: "system", content: "  你是助手  " }, { role: "user", content: "帮我查一下" }],
    },
    { POLYMAS_LOG_CONTENT: "0" },
  ),
  summarizeCase("shapes", {
    model: "m",
    messages: [
      { role: "user", content: [{ type: "text" }, { not: "a-dict" }, { type: null }] },
      { role: "assistant", content: "", tool_calls: [{ id: "a" }, { id: "b" }] },
      { role: null, content: 42 },
      "not-a-dict",
    ],
    tools: [{ function: { name: "x" } }, "loose"],
  }),
  summarizeCase("empty", {}),
  summarizeCase("extra-keys", { model: "m", messages: [], temperature: 0.7, top_p: 0.9 }),
];

// ── shape 单独一条（它是 summarize 的内部函数，但闭包语义要单独钉） ──
const SHAPE = [
  ["str", "abc"],
  ["list-mixed", [{ type: "text" }, { not: "dict" }, { type: null }, { type: "image" }]],
  // ⚠️ 必须含**非 dict** 元素：上面那条四个都是 dict（{not:"dict"} 也是 dict），
  //    漏了这条 ⇒ "非 dict 跳过" 这个分支没有用例，变异改坏也照样绿（12-12 实测逃逸）。
  ["list-nondict", [{ type: "text" }, "loose", 42, null, ["nested"], false, { type: "image" }]],
  ["list-empty", []],
  ["none", null],
  ["num", 1.5],
  ["dict", { a: 1 }],
  ["bool", true],
].map(([id, v]) => ({ id, value_json: pyDumps(val(v)), out: shape(val(v)) }));

const out = {
  meta: {
    generated_by: "tools/gen_log_vectors.mjs",
    paths: PATHS.length,
    expand: EXPAND.length,
    fixed1: FIXED1.length,
    round: ROUND.length,
    int_str: INT_STR.length,
    int_or_zero: INT_OR_ZERO.length,
    as_float: AS_FLOAT.length,
    scale: SCALE.length,
    hms: HMS.length,
    human: HUMAN.length,
    summarize: SUMMARIZE.length,
    shape: SHAPE.length,
    note: "行 / 摘要一律 hex 或 pyDumps 字符串；hms 在期望行里是 @HMS@（时区不进表）",
  },
  paths: PATHS,
  expand: EXPAND,
  fixed1: FIXED1,
  round: ROUND,
  int_str: INT_STR,
  int_or_zero: INT_OR_ZERO,
  as_float: AS_FLOAT,
  scale: SCALE,
  hms: HMS,
  human: HUMAN,
  summarize: SUMMARIZE,
  shape: SHAPE,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/log_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_log_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log(
    "写出 tools/fixtures/log_vectors.json（paths " + PATHS.length + " / human " + HUMAN.length +
      " / summarize " + SUMMARIZE.length + " / hms " + HMS.length + "）",
  );
  for (const h of HUMAN) {
    console.log("  " + h.id + " → " + (h.py_name ?? Buffer.from(h.expect_hex, "hex").toString("utf8")));
  }
  for (const h of HMS) console.log("  hms " + h.epoch + " off=" + h.offset + " " + h.tz + " → " + h.hms);
} else {
  console.log(JSON.stringify(HUMAN.slice(0, 3), null, 1));
}
