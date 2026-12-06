// tools/ts_fresh_probe.mjs —— src/fresh.ts 的离线探针（判据 tools/test_fresh.py 驱动）
//
// ⭐ 零副作用：只在**临时目录**里造 .ts 文件并 utimes 设 mtime；不碰生产、不碰仓库。
// ⭐ 时钟 / uptime 全部注入 ⇒ 结果可复现（判据用 TZ=UTC 跑，iso 可硬编码）。
import { mkdtempSync, mkdirSync, writeFileSync, utimesSync, rmSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { realFreshIo, freshness } from "../src/fresh.ts";

const root = mkdtempSync(join(tmpdir(), "polymas-fresh-"));

/** 造一个场景目录：files = { 相对路径: mtime秒 } */
function makeDir(name, files) {
  const dir = join(root, name);
  mkdirSync(dir, { recursive: true });
  for (const [rel, mt] of Object.entries(files)) {
    const p = join(dir, rel);
    mkdirSync(join(p, ".."), { recursive: true });
    writeFileSync(p, "// " + rel + "\n", "utf8");
    utimesSync(p, mt, mt);
  }
  return dir;
}

function run(name, dir, now, uptime, patch) {
  const base = realFreshIo(dir);
  const io = Object.assign({}, base, {
    srcDir: () => dir,
    now: () => now,
    uptime: typeof uptime === "function" ? uptime : () => uptime,
  }, patch || {});
  return Object.assign({ scenario: name }, freshness(io));
}

const out = [];

// S1 全部比进程旧：start = now - uptime = 1500 - 500 = 1000
out.push(run("all_older", makeDir("s1", { "a.ts": 900, "sub/b.ts": 950 }), 1500, 500));

// S2 有文件比进程新（超容忍）
out.push(run("one_newer", makeDir("s2", { "a.ts": 900, "c.ts": 1200 }), 1500, 500));

// S3 边界：比进程新 0.5s（< TOLERANCE=1.0）⇒ 不算 stale
out.push(run("within_tolerance", makeDir("s3", { "d.ts": 1000.5 }), 1500, 500));

// S4 刚超容忍：比进程新 1.5s ⇒ stale
out.push(run("just_over_tolerance", makeDir("s4", { "e.ts": 1001.5 }), 1500, 500));

// S5 拿不到启动时刻（uptime 抛）⇒ fresh 必须是 null（不许假装新鲜）
out.push(run("no_start_time", makeDir("s5", { "a.ts": 900 }), 1500,
  () => { throw new Error("uptime 不可用"); }));

// S6 空目录（没有 .ts）
out.push(run("empty_dir", makeDir("s6", {}), 1500, 500));

// S7 非 .ts 不算 + 递归子目录
out.push(run("only_ts_recursive", makeDir("s7", { "note.md": 5000, "sub/deep/x.ts": 900 }), 1500, 500));

// S8 mtime 拿不到（listTs 列出来了但 stat 失败）⇒ 跳过，不算 stale
out.push(run("mtime_missing", makeDir("s8", { "a.ts": 900 }), 1500, 500, {
  listTs: (d) => realFreshIo(d).listTs(d).concat(["ghost.ts"]),
  mtime: (rel) => (rel === "ghost.ts" ? null : realFreshIo(join(root, "s8")).mtime(rel)),
}));

rmSync(root, { recursive: true, force: true });
process.stdout.write(JSON.stringify(out) + "\n");
