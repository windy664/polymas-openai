#!/usr/bin/env node
// tools/gen_runtime_fresh_vectors.mjs
//
// runtime/fresh 层（142 行）的期望表（**由 TS 实现产出**）。
process.env.TZ = "UTC"; // 期望表不依赖宿主机时区（Rust 判据用固定 UTC 偏移）
import { readFileSync, writeFileSync } from "node:fs";
import * as f from "../src/fresh.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/runtime_fresh_vectors.json", import.meta.url);
const text = (o) => JSON.stringify(o);

const iso = [0, -10, 1, 1700000000, 1700000000.75, 86400 * 365].map((ts) => ({
  ts, expect: f.isoLocal(ts),
}));

function ioOf(cfg) {
  return {
    now: () => { if (cfg.nowThrow) throw new Error("now"); return cfg.now ?? 1000; },
    uptime: () => { if (cfg.upThrow) throw new Error("up");
      return cfg.uptime === "Infinity" ? Infinity : (cfg.uptime ?? 100); },
    srcDir: () => cfg.dir ?? "/src",
    listTs: () => cfg.files ?? [],
    mtime: (rel) => {
      if (cfg.mtimeThrow) throw new Error("mt");
      return (cfg.mtimes || {})[rel] ?? null;
    },
  };
}

const starts = [
  {}, { uptime: 100, now: 1000 }, { uptime: 0, now: 1000 },
  { uptime: -1 }, { uptime: 2000, now: 1000 }, { upThrow: true },
  { uptime: "Infinity" }, { uptime: 100, now: 50 },
].map((cfg) => ({ cfg, expect: f.processStartTime(ioOf(cfg)) }));

const times = [
  { files: [] },
  { files: ["a.ts"], mtimes: { "a.ts": 5 } },
  { files: ["a.ts", "b.ts", "c.ts"], mtimes: { "a.ts": 5, "b.ts": 5, "c.ts": 7 } },
  { files: ["a.ts", "b.ts"], mtimes: { "a.ts": 2 } },
  { files: ["a.ts"] },
].map((cfg) => ({ cfg, expect: f.sourceTimes(ioOf(cfg)) }));

const FRESH = [
  { label: "无源码", cfg: { files: [] } },
  { label: "新鲜", cfg: { now: 1000, uptime: 100, files: ["a.ts", "b.ts"],
    mtimes: { "a.ts": 800, "b.ts": 900 } } },
  { label: "stale", cfg: { now: 1000, uptime: 100, files: ["a.ts", "b.ts"],
    mtimes: { "a.ts": 905, "b.ts": 800 } } },
  { label: "恰好容忍边界", cfg: { now: 1000, uptime: 100, files: ["a.ts"],
    mtimes: { "a.ts": 901.0 } } },
  { label: "超出容忍", cfg: { now: 1000, uptime: 100, files: ["a.ts"],
    mtimes: { "a.ts": 901.5 } } },
  { label: "最新并列", cfg: { now: 1000, uptime: 100, files: ["a.ts", "b.ts", "c.ts"],
    mtimes: { "a.ts": 900, "b.ts": 900.5, "c.ts": 800 } } },
  { label: "拿不到启动", cfg: { upThrow: true, files: ["a.ts"],
    mtimes: { "a.ts": 900 } } },
  { label: "mtime 拿不到", cfg: { now: 1000, uptime: 100, files: ["a.ts", "b.ts"],
    mtimes: { "a.ts": 900 } } },
];
const fresh = FRESH.map((c) => ({ label: c.label, cfg: c.cfg,
  expect: f.freshness(ioOf(c.cfg)) }));

const doc = { tolerance: f.TOLERANCE, iso, starts, times, fresh };
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try { disk = readFileSync(OUT, "utf8"); }
  catch (e) { console.error("missing " + OUT.pathname); process.exit(1); }
  if (disk !== body) {
    console.error("runtime_fresh 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error("iso=" + iso.length + " fresh=" + fresh.length);
