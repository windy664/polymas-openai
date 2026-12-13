#!/usr/bin/env node
// tools/gen_log_io_vectors.mjs —— 日志层**落盘**部分的期望表（**由 TS 实现产出**）
//
// ⭐ 与 gen_log_vectors.mjs 的分工：
//   · 那张表管「纯文本」：开关 / 路径 / 格式化 / 人类行 / 摘要
//   · 这张表管「真的写文件」：轮转序列、目录创建、转储字段、静默失败
//
// ⭐ 判据的做法（Rust 侧）：用**注入的 MemFs** 跑同一串 steps，导出「虚拟文件系统快照」
//    逐字节对拍。所以表里存的是 { 相对路径: hex }，不含随机 tmp 路径。
//
// ⭐ hms 不进表：sink 行里的 HH:MM:SS 被替换成 @HMS@（与本机时区无关），
//    Rust 判据对同一行做同样的替换 —— 两边都归一化，时区不可能造成漂移。
import { mkdtempSync, mkdirSync, writeFileSync, readFileSync, readdirSync, statSync, rmSync } from "node:fs";
import { join, dirname, relative } from "node:path";
import { tmpdir } from "node:os";
import { createHash } from "node:crypto";
import { append, event, incoming } from "../src/log/write.ts";
import { dumpResponse } from "../src/log/dump.ts";
import { rotate } from "../src/log/rotate.ts";
import { pyLoads } from "../src/protocol/pyjson.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

// 固定时钟：ts 是 pyRoundTo(NOW, 3) ⇒ 表里出现确定的数字
const NOW = 1796000000.123456;

const hex = (s) => Buffer.from(s, "utf8").toString("hex");
const pyv = (json) => pyLoads(json).value;
const colons = /\b\d{2}:\d{2}:\d{2}\b/g;

function snapshot(root) {
  const out = {};
  const walk = (d) => {
    for (const name of readdirSync(d).sort()) {
      const p = join(d, name);
      if (statSync(p).isDirectory()) walk(p);
      else out[relative(root, p)] = readFileSync(p).toString("hex");
    }
  };
  walk(root);
  return out;
}

// ── 场景 ────────────────────────────────────────────────────────────────
const SCEN = [
  {
    id: "append-new-dirs",
    steps: [{ kind: "append", path: "a/b/out.jsonl", rec: '{"event":"request","ts":1.5,"model":"m1"}' }],
  },
  {
    id: "append-twice",
    steps: [
      { kind: "append", path: "out.jsonl", rec: '{"a":1}' },
      { kind: "append", path: "out.jsonl", rec: '{"b":2}' },
    ],
  },
  {
    id: "append-pydumps-forms",
    steps: [{ kind: "append", path: "f.jsonl", rec: '{"z":1,"a":[1,2,{"k":true}],"f":1.0,"n":null,"s":"中文 \\u00e9"}' }],
  },
  {
    id: "rotate-under-threshold",
    steps: [
      { kind: "seed", path: "logs/r.jsonl", size: 99 },
      { kind: "rotate", path: "logs/r.jsonl", max: 100, keep: 3 },
    ],
  },
  {
    id: "rotate-at-threshold",
    steps: [
      { kind: "seed", path: "logs/r.jsonl", size: 100 },
      { kind: "rotate", path: "logs/r.jsonl", max: 100, keep: 3 },
    ],
  },
  {
    id: "rotate-chain-keep3",
    steps: [
      { kind: "seed", path: "logs/r.jsonl", size: 200 },
      { kind: "seed", path: "logs/r.jsonl.1", size: 10 },
      { kind: "seed", path: "logs/r.jsonl.2", size: 11 },
      { kind: "rotate", path: "logs/r.jsonl", max: 100, keep: 3 },
    ],
  },
  {
    id: "rotate-chain-keep2",
    steps: [
      { kind: "seed", path: "r.jsonl", size: 200 },
      { kind: "seed", path: "r.jsonl.1", size: 10 },
      { kind: "seed", path: "r.jsonl.2", size: 11 },
      { kind: "rotate", path: "r.jsonl", max: 100, keep: 2 },
    ],
  },
  {
    id: "rotate-missing-file",
    steps: [{ kind: "rotate", path: "nope.jsonl", max: 100, keep: 3 }],
  },
  {
    id: "rotate-gap-no-src",
    steps: [
      { kind: "seed", path: "r.jsonl", size: 200 },
      { kind: "seed", path: "r.jsonl.2", size: 11 },
      { kind: "rotate", path: "r.jsonl", max: 100, keep: 3 },
    ],
  },
  {
    id: "event-request",
    env: { POLYMAS_LOG_FILE: "logs/requests.jsonl" },
    steps: [
      {
        kind: "event",
        name: "request",
        fields: '{"model":"deepseek-v3","ok":1,"stream":1,"status":200,"prompt_chars":199670,"total_ms":1234.5}',
      },
    ],
  },
  {
    id: "event-skips-null-and-empty",
    env: { POLYMAS_LOG_FILE: "logs/requests.jsonl" },
    steps: [{ kind: "event", name: "custom", fields: '{"a":null,"b":0,"c":"","d":false,"e":[],"f":{}}' }],
  },
  {
    id: "event-off",
    env: { POLYMAS_LOG_FILE: "off" },
    steps: [{ kind: "event", name: "custom", fields: '{"a":1}' }],
  },
  {
    id: "incoming-basic",
    env: { POLYMAS_REQLOG_FILE: "logs/in.jsonl" },
    steps: [
      {
        kind: "incoming",
        body: '{"model":"m","messages":[{"role":"user","content":"hello"},{"role":"assistant","content":[{"type":"text","text":"x"}]}]}',
        extra: '{"peer":"1.2.3.4"}',
      },
    ],
  },
  {
    id: "incoming-content-on",
    env: { POLYMAS_REQLOG_FILE: "logs/in.jsonl", POLYMAS_LOG_CONTENT: "1" },
    steps: [{ kind: "incoming", body: '{"model":"m","messages":[{"role":"user","content":"秘密正文"}]}', extra: null }],
  },
  {
    id: "incoming-full-on",
    env: { POLYMAS_REQLOG_FILE: "logs/in.jsonl", POLYMAS_REQLOG_FULL: "1" },
    steps: [{ kind: "incoming", body: '{"model":"m","messages":[{"role":"user","content":"hi"}]}', extra: null }],
  },
  {
    id: "incoming-no-path",
    env: { POLYMAS_REQLOG_FILE: "-" },
    steps: [{ kind: "incoming", body: '{"model":"m","messages":[]}', extra: null }],
  },
  {
    id: "dump-basic",
    env: { POLYMAS_DUMP_RESPONSE: "1", POLYMAS_DUMP_FILE: "logs/resp.jsonl" },
    steps: [
      {
        kind: "dump",
        fields: { model: "m1", course: "c1", stream: 1, status: 200, contentType: "application/json" },
        body_hex: hex("hello world"),
      },
    ],
  },
  {
    id: "dump-truncated",
    env: { POLYMAS_DUMP_RESPONSE: "1", POLYMAS_DUMP_FILE: "logs/resp.jsonl", POLYMAS_DUMP_MAX_BYTES: "10" },
    steps: [
      {
        kind: "dump",
        fields: { model: null, course: null, stream: 0, status: 500, contentType: null },
        body_hex: hex("AAAAAAAAAAAAAAAAAAAA"),
      },
    ],
  },
  {
    id: "dump-invalid-utf8",
    env: { POLYMAS_DUMP_RESPONSE: "1", POLYMAS_DUMP_FILE: "logs/resp.jsonl" },
    steps: [
      {
        kind: "dump",
        fields: { model: "m", course: null, stream: 0, status: 200, contentType: "text/plain" },
        body_hex: "41ff42",
      },
    ],
  },
  {
    id: "dump-disabled",
    env: { POLYMAS_DUMP_FILE: "logs/resp.jsonl" },
    steps: [
      {
        kind: "dump",
        fields: { model: "m", course: null, stream: 0, status: 200, contentType: null },
        body_hex: hex("x"),
      },
    ],
  },
  {
    id: "dump-path-off",
    env: { POLYMAS_DUMP_RESPONSE: "1", POLYMAS_DUMP_FILE: "off" },
    steps: [
      {
        kind: "dump",
        fields: { model: "m", course: null, stream: 0, status: 200, contentType: null },
        body_hex: hex("x"),
      },
    ],
  },
  {
    id: "dump-max-odd-values",
    env: { POLYMAS_DUMP_RESPONSE: "yes", POLYMAS_DUMP_FILE: "logs/resp.jsonl", POLYMAS_DUMP_MAX_BYTES: " 20 " },
    steps: [
      {
        kind: "dump",
        fields: { model: "m", course: "c", stream: 0, status: 200, contentType: null },
        body_hex: hex("0123456789012345678901234567890123456789"),
      },
    ],
  },
];

function runScenario(sc) {
  const dir = mkdtempSync(join(tmpdir(), "polymas-io-"));
  const sink = [];
  const pushSink = (l) => sink.push(l.replace(colons, "@HMS@"));
  const env = { ...(sc.env || {}) };
  const cwd0 = process.cwd();
  try {
    process.chdir(dir);
    for (const s of sc.steps) {
      if (s.kind === "seed") {
        mkdirSync(dirname(s.path), { recursive: true });
        writeFileSync(s.path, Buffer.alloc(s.size, 0x41));
      } else if (s.kind === "append") {
        append(s.path, pyv(s.rec));
      } else if (s.kind === "event") {
        event(s.name, s.fields ? pyv(s.fields) : null, { env, now: NOW, sink: pushSink });
      } else if (s.kind === "incoming") {
        incoming(
          s.body ? pyv(s.body) : undefined,
          s.extra && s.extra !== "null" ? pyv(s.extra) : null,
          { env, now: NOW },
        );
      } else if (s.kind === "dump") {
        dumpResponse(s.fields, Buffer.from(s.body_hex, "hex"), { env, now: NOW, sink: pushSink });
      } else if (s.kind === "rotate") {
        rotate(s.path, s.max, s.keep);
      } else {
        throw new Error("unknown step kind: " + s.kind + " (in " + sc.id + ")");
      }
    }
    return {
      id: sc.id,
      env: sc.env || {},
      steps: sc.steps,
      fs: snapshot(dir),
      sink_lines_hex: sink.map(hex),
      sink_called: sink.length > 0,
    };
  } finally {
    process.chdir(cwd0);
    rmSync(dir, { recursive: true, force: true });
  }
}

const RESULTS = SCEN.map(runScenario);

// ── sha256（dump 的 sha256_16 字段）─────────────────────────────────────
const SHA_INPUTS = ["", "A", "hello world", "中文日志", "A".repeat(1000), "0123456789"];
const SHA = SHA_INPUTS.map((s, i) => ({
  id: "sha-" + i,
  input_hex: hex(s),
  expect_hex16: createHash("sha256").update(Buffer.from(s, "utf8")).digest("hex").slice(0, 16),
}));

const OUT = {
  meta: {
    generator: "tools/gen_log_io_vectors.mjs（从 TS 实现产出）",
    note: "每场景 = steps + 期望最终文件系统快照（值=hex）+ sink 行（hex，hms 已归一化为 @HMS@）",
    now: NOW,
    scenarios: RESULTS.length,
    sha256: SHA.length,
  },
  scenarios: RESULTS,
  sha256: SHA,
};

const text = JSON.stringify(OUT, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/log_io_vectors.json";

if (doCheck) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_log_io_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (doWrite) {
  writeFileSync(path, text);
  console.log("写出 tools/fixtures/log_io_vectors.json（" + RESULTS.length + " 场景 / sha256 " + SHA.length + "）");
  for (const r of RESULTS) {
    console.log("  " + r.id.padEnd(26) + " files=" + Object.keys(r.fs).length + " sink=" + r.sink_lines_hex.length);
  }
} else {
  console.log(JSON.stringify(RESULTS.slice(0, 2), null, 1));
}
