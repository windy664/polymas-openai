#!/usr/bin/env node
// tools/gen_catalog_speed_vectors.mjs
//
// catalog/speed 层（686 行）的期望表（**由 TS 实现产出**）。
// 每个场景用独立临时目录；io（now/random/randint）脚本化。
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as s from "../src/catalog/speed.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/catalog_speed_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const dumps = (v) => pyDumps(v);
const errOf = (e) => ({ ok: false, expect: null,
  pyName: e && e.pyName ? e.pyName : "Error", message: String(e && e.message ? e.message : e) });

// ── 纯函数组 ─────────────────────────────────────────────────────────
const bucket = [undefined, null, 0, 1, 9999, 10000, 59999, 60000, 149999, 150000,
  200000, "70000", "x", true, false, 1.9, "1e400"].map((v) => ({
  input: text(v === undefined ? null : v), expect: s.bucketOf(v),
}));
const label = [undefined, null, 0, 1, 4, 5, -1, -5, "1", 1.9, "x"].map((v) => ({
  input: text(v === undefined ? null : v), expect: s.bucketLabel(v),
}));
const newStats = dumps(s.newStats());
const defaultPath = [
  { POLYMAS_SPEED_FILE: "/tmp/a.json" }, { POLYMAS_SPEED_FILE: "  /tmp/b.json  " },
  // ⚠️ 不放 {} / {POLYMAS_SPEED_FILE:""}：会退到**宿主机 HOME** ⇒ 期望表随机器变
].map((env) => ({ env, expect: (() => { try { return s.defaultPath(env); }
  catch (e) { return "ERR:" + e.message; } })() }));
const enabled = [{}, { POLYMAS_AUTO_SPEED: "0" }, { POLYMAS_AUTO_SPEED: " 0 " },
  { POLYMAS_AUTO_SPEED: "1" }, { POLYMAS_AUTO_SPEED: "x" }].map((env) => ({
  env, expect: s.enabled(env),
}));

// ── 注册表场景 ───────────────────────────────────────────────────────
function makeIo(cfg) {
  const nows = [...(cfg.nows || [])];
  const randoms = [...(cfg.randoms || [])];
  const randints = [...(cfg.randints || [])];
  const calls = { now: 0, random: 0, randint: [] };
  return {
    calls,
    io: {
      now: () => { calls.now++; return nows.length ? nows.shift() : 1000 + calls.now; },
      random: () => { calls.random++; return randoms.length ? randoms.shift() : 0.5; },
      randint: (lo, hi) => {
        calls.randint.push([lo, hi]);
        return randints.length ? randints.shift() : lo;
      },
      env: cfg.env || {},
    },
  };
}

const SCENARIOS = [
  { label: "record 基本", ops: [
    { op: "record", model: "m", seconds: 2, prompt: 5000 },
    { op: "snapshot" }, { op: "bucketStats" }] },
  { label: "record 分桶+多模型", ops: [
    { op: "record", model: "m", seconds: 1, prompt: 5000 },
    { op: "record", model: "m", seconds: 3, prompt: 70000 },
    { op: "record", model: "n", seconds: 2, ok: false, tool: true, prompt: 200000 },
    { op: "snapshot" }, { op: "bucketStats" }] },
  { label: "record 字符串秒/坏秒/空模型", ops: [
    { op: "record", model: " m ", seconds: "1.5", prompt: 0 },
    { op: "record", model: "m", seconds: "bad", prompt: 0 },
    { op: "record", model: "", seconds: 1, prompt: 0 },
    { op: "record", model: "m", seconds: 2, ok: false, tool: false, prompt: 0 },
    { op: "snapshot" }] },
  { label: "record buckets 非 dict", ops: [
    { op: "record", model: "m", seconds: 1, prompt: 0 },
    { op: "prewrite", stats: { m: { n: 1, ok: 1, tool_ok: 0, ema: 1, last: 1,
      last_ok: true, last_tool_ok: false, ts: 1, buckets: "x" } } },
    { op: "record", model: "m", seconds: 2, prompt: 0 },
    { op: "snapshot" }] },
  { label: "rank 无实测走静态", ops: [
    { op: "rank", codes: ["a", "b", "c"], static: ["c", "a"] }] },
  { label: "rank 过滤/去重", ops: [
    { op: "rank", codes: ["a", "a", "", "b"], static: ["b", "z", "a"] }] },
  { label: "rank 该桶没样本退回静态", ops: [
    { op: "record", model: "b", seconds: 1, prompt: 5000 },
    { op: "record", model: "b", seconds: 1, prompt: 5000 },
    { op: "record", model: "b", seconds: 1, prompt: 5000 },
    { op: "rank", codes: ["a", "b"], static: ["a", "b"], prompt: 70000 }] },
  { label: "rank 按成功率/EMA", ops: [
    { op: "record", model: "slow", seconds: 10, prompt: 0 },
    { op: "record", model: "slow", seconds: 10, prompt: 0 },
    { op: "record", model: "slow", seconds: 10, prompt: 0 },
    { op: "record", model: "bad", seconds: 1, ok: false, prompt: 0 },
    { op: "record", model: "bad", seconds: 1, ok: false, prompt: 0 },
    { op: "record", model: "bad", seconds: 1, ok: false, prompt: 0 },
    { op: "rank", codes: ["slow", "bad"], static: ["bad", "slow"], prompt: 0 }] },
  { label: "rank ema null 多候选抛", ops: [
    { op: "prewrite", stats: {
      a: { n: 5, ok: 5, tool_ok: 0, ema: null, last: 1, last_ok: true,
        last_tool_ok: false, ts: 1, buckets: {} },
      b: { n: 5, ok: 5, tool_ok: 0, ema: 1, last: 1, last_ok: true,
        last_tool_ok: false, ts: 1, buckets: {} } } },
    { op: "rank", codes: ["a", "b"], static: ["a", "b"] }] },
  { label: "rank ema NaN 稳定", ops: [
    { op: "prewriteText", text: '{"saved_at": 1, "stats": {"a": {"n": 5, "ok": 5, "tool_ok": 0, "ema": NaN, "last": 1, "last_ok": true, "last_tool_ok": false, "ts": 1, "buckets": {}}, "b": {"n": 5, "ok": 5, "tool_ok": 0, "ema": 1, "last": 1, "last_ok": true, "last_tool_ok": false, "ts": 1, "buckets": {}}}}' },
    { op: "rank", codes: ["a", "b"], static: ["a", "b"] }] },
  { label: "pick 冷启动不探索", ops: [
    { op: "pick", codes: ["a", "b"], static: ["b"], random: [0] }] },
  { label: "pick 探索挑未实测", ops: [
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "pick", codes: ["a", "b", "c"], static: ["a"], random: [0], randints: [0] }] },
  { label: "pick 探索无未实测", ops: [
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "pick", codes: ["a"], static: ["a"], random: [0] }] },
  { label: "pick toolFloor", ops: [
    { op: "record", model: "a", seconds: 1, tool: false, prompt: 0 },
    { op: "record", model: "a", seconds: 1, tool: false, prompt: 0 },
    { op: "record", model: "a", seconds: 1, tool: false, prompt: 0 },
    { op: "record", model: "b", seconds: 5, tool: true, prompt: 0 },
    { op: "record", model: "b", seconds: 5, tool: true, prompt: 0 },
    { op: "record", model: "b", seconds: 5, tool: true, prompt: 0 },
    { op: "pick", codes: ["a", "b"], static: ["a", "b"], toolFloor: 0.5 }] },
  { label: "record 缺 ema 第二次抛", ops: [
    { op: "prewriteText", text: '{"saved_at": 1, "stats": {"m": {"n": 1, "ok": 1, "tool_ok": 0, "last": 1, "last_ok": true, "last_tool_ok": false, "ts": 1, "buckets": {}}}}' },
    { op: "record", model: "m", seconds: 2, prompt: 0 },
    { op: "snapshot" }] },
  { label: "rank 成功率恰好等于门槛", ops: [
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, ok: false, prompt: 0 },
    { op: "record", model: "b", seconds: 5, prompt: 0 },
    { op: "record", model: "b", seconds: 5, prompt: 0 },
    { op: "record", model: "b", seconds: 5, prompt: 0 },
    { op: "rank", codes: ["b", "a"], static: ["b", "a"], prompt: 0 }] },
  { label: "pick 四个未实测 randint 上界", ops: [
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "pick", codes: ["a", "b", "c", "d", "e"], static: ["a"], random: [0],
      randints: [0] }] },
  { label: "save 与磁盘合并", ops: [
    { op: "prewrite", stats: { m: { n: 9, ok: 9, tool_ok: 0, ema: 1, last: 1,
      last_ok: true, last_tool_ok: false, ts: 9, buckets: {} } } },
    { op: "record", model: "m", seconds: 2, prompt: 0 },
    { op: "snapshot" }] },
  { label: "save 外部进程更新", ops: [
    { op: "externalWrite", stats: { m: { n: 9, ok: 9, tool_ok: 0, ema: 1, last: 1,
      last_ok: true, last_tool_ok: false, ts: 9, buckets: {} } } },
    { op: "record", model: "m", seconds: 2, prompt: 0 },
    { op: "snapshot" }] },
  { label: "merge 键序", ops: [
    { op: "externalWrite", stats: { aaa: { n: 1, ok: 1, tool_ok: 0, ema: 1, last: 1,
      last_ok: true, last_tool_ok: false, ts: 1, buckets: {} } } },
    { op: "record", model: "zzz", seconds: 1, prompt: 0 }] },
  { label: "merge 逐桶", ops: [
    { op: "externalWrite", stats: { m: { n: 9, ok: 9, tool_ok: 0, ema: 1, last: 1,
      last_ok: true, last_tool_ok: false, ts: 9,
      buckets: { "0": { n: 9, ok: 9, tool_ok: 0, ema: 1, last: 1, last_ok: true,
        last_tool_ok: false, ts: 9, buckets: {} } } } } },
    { op: "record", model: "m", seconds: 1, prompt: 70000 }] },
  { label: "record 统计值非 dict", ops: [
    { op: "injectStats", model: "m", value: "x" },
    { op: "record", model: "m", seconds: 1, prompt: 0 }] },
  { label: "pickWith 开关关", ops: [
    { op: "record", model: "b", seconds: 1, prompt: 0 },
    { op: "record", model: "b", seconds: 1, prompt: 0 },
    { op: "record", model: "b", seconds: 1, prompt: 0 },
    { op: "pickWith", codes: ["b", "a"], static: ["a", "b"], env: {} }] },
  { label: "pickWith 开关开", ops: [
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "record", model: "a", seconds: 1, prompt: 0 },
    { op: "pickWith", codes: ["b", "a"], static: ["a", "b"],
      env: { POLYMAS_AUTO_SPEED: "1" } }] },
  { label: "save 失败吞掉", ops: [
    { op: "record", model: "m", seconds: 1, prompt: 0 }], badMkdir: true },
];

function seedFile(dir, file) {
  const p = join(dir, "speed.json");
  if (file !== undefined) {
    const out = { saved_at: 1, stats: file };
    writeFileSync(p, JSON.stringify(out));
  } else {
    mkdirSync(dir, { recursive: true });
  }
  return p;
}

function seedPre(dir, stats) {
  const p = join(dir, "speed.json");
  const out = { saved_at: 1, stats: load(stats) };
  const body = "".padEnd(0); // 用 pyDumpIndent 形式写
  const text = pyDumps(load(out.stats));
  // 直接写 JSON（pyLoads 两种都认）
  writeFileSync(p, JSON.stringify({ saved_at: 1, stats: stats }));
  return p;
}

const scenarios = [];
// ⚠️ 路径必须**确定**（不能带随机后缀）⇒ 期望表才能 --check
const BASE = "/tmp/opencode/polymas-speed-vec";
for (const sc of SCENARIOS) {
  rmSync(BASE, { recursive: true, force: true });
  mkdirSync(BASE, { recursive: true });
  let path = join(BASE, "speed.json");
  if (sc.badMkdir) {
    // 让父路径是一个**文件** ⇒ mkdir 必失败
    writeFileSync(join(BASE, "blocker"), "x");
    path = join(BASE, "blocker", "speed.json");
  }
  const { io, calls } = makeIo({ env: { POLYMAS_SPEED_FILE: path },
    nows: Array.from({ length: 40 }, (_, i) => i + 1),
    randoms: [], randints: [] });
  // 允许每个 op 带自己的 random（pick）
  const results = [];
  let reg;
  try {
    reg = new s.SpeedRegistry(io, path);
    for (const op of sc.ops) {
      try {
        let v = null;
        if (op.op === "externalWrite") {
          writeFileSync(path, pyDumps(load({ saved_at: 1, stats: op.stats })));
          v = null;
        } else if (op.op === "injectStats") {
          reg.stats.set(op.model, load(op.value));
          v = null;
        } else if (op.op === "pickWith") {
          v = s.pickWith(reg, op.env || {}, op.codes.map(load), op.static.map(load),
            op.prompt === undefined ? null : load(op.prompt));
        } else if (op.op === "prewriteText") {
          writeFileSync(path, op.text);
          reg = new s.SpeedRegistry(io, path);
          v = null;
        } else if (op.op === "prewrite") {
          writeFileSync(path, pyDumps(load({ saved_at: 1, stats: op.stats })));
          reg = new s.SpeedRegistry(io, path);
          v = null;
        } else if (op.op === "record") {
          reg.record(op.model, op.seconds, op.ok === undefined ? true : op.ok,
            op.tool === undefined ? null : op.tool, op.prompt === undefined ? 0 : op.prompt);
          v = null;
        } else if (op.op === "snapshot") v = reg.snapshot();
        else if (op.op === "bucketStats") v = reg.bucketStats();
        else if (op.op === "rank") {
          v = reg.rank(op.codes.map(load), op.static.map(load),
            op.prompt === undefined ? null : load(op.prompt));
        } else if (op.op === "pick") {
          if (op.random) io.random = (() => { const q = [...op.random]; calls.random = 0;
            return () => q.shift(); })();
          if (op.randints) io.randint = ((lo, hi) => {
            calls.randint.push([lo, hi]); return op.randints.shift();
          });
          v = reg.pick(op.codes.map(load), op.static.map(load),
            op.prompt === undefined ? null : load(op.prompt),
            op.toolFloor === undefined ? null : load(op.toolFloor));
        }
        results.push({ op: op.op, ok: true, expect: dumps(v) });
      } catch (e) {
        results.push({ op: op.op, ...errOf(e) });
      }
    }
  } catch (e) {
    results.push({ op: "ctor", ...errOf(e) });
  }
  let fileText = null;
  try { fileText = readFileSync(path, "utf8"); } catch { fileText = null; }
  const finalStats = (() => {
    try {
      const r = pyLoads(fileText === null ? "" : fileText);
      return r.ok ? dumps(r.value) : null;
    } catch { return null; }
  })();
  // prewrite 的 stats 运行时用**原始插入序**；存盘时转成文本（避免 JSON 对象键序被排序）
  const opsOut = sc.ops.map((op) => {
    if (op.op === "prewrite") {
      return { op: "prewriteText",
        text: pyDumps(load({ saved_at: 1, stats: op.stats })) };
    }
    if (op.op === "externalWrite") {
      return { op: "externalWriteText",
        text: pyDumps(load({ saved_at: 1, stats: op.stats })) };
    }
    return op;
  });
  scenarios.push({
    label: sc.label, ops: opsOut, badMkdir: !!sc.badMkdir,
    path, results, file: fileText, parsedFile: finalStats,
    callCounts: { now: calls.now, random: calls.random, randint: calls.randint },
  });

}

const doc = { bucket, label, newStats, defaultPath, enabled, scenarios };
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try { disk = readFileSync(OUT, "utf8"); }
  catch (e) { console.error("missing " + OUT.pathname); process.exit(1); }
  if (disk !== body) {
    console.error("catalog_speed 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("bucket=" + bucket.length + " scenarios=" + scenarios.length);
