// fresh.ts —— **「跑着的实例是不是最新代码」**的可查证判据（polymas_fresh.py 的 TS 等价物）
//
// ⭐⭐ 为什么要有（2026-12-02 用户提问驱动）：
//   改了源码**不会**自动重启（systemd 的 Restart=always 只在进程挂了才拉起）
//   ⇒「是不是最新」原来取决于**有没有人记得 restart**。
//   本模块把它变成**可查证的事实**：进程启动时刻 vs 运行时源码的最新 mtime。
//
// ⛔ 2026-12-06 之前 main.ts 的 freshness() 恒返回 `fresh: null`
//   ⇒ /health 对外暴露 `code_fresh` 却永远没有值（「看起来有、实际没有」）。
//
// ⚠️ 与 Python 的差异（刻意，无行为影响）：
//   · Python 只看固定 9 个 polymas_*.py；TS 侧运行时源码 = **src/ 下全部 .ts**
//     （生产是 `node src/main.ts` 直跑，改任何 .ts 都必须重启才生效）
//   · 进程启动时刻用 `process.uptime()` 反推（等价于 Python 读 /proc/<pid>/stat 第 22 字段）
//   · 文件名报**相对 src 的路径**（Python 报 basename）⇒ 多层目录下能区分是哪个文件
//
// ⚠️ 判据只对「运行时源码」生效：tools/ 下的脚本改了**不用**重启（不参与 import）。
import { readdirSync, statSync } from "node:fs";
import { join, relative } from "node:path";

/** 文件系统时间戳粒度容忍（秒）—— 防止「同一秒内写文件」被判成 stale */
export const TOLERANCE = 1.0;

export interface FreshIo {
  /** 墙上时间（epoch 秒） */
  now(): number;
  /** 进程已运行秒数 */
  uptime(): number;
  /** 运行时源码根目录（绝对路径） */
  srcDir(): string;
  /** 递归列目录下的 .ts 文件（相对 srcDir，POSIX 分隔） */
  listTs(dir: string): string[];
  /** 该文件的 mtime（epoch 秒）；拿不到 ⇒ null（跳过，不算 stale） */
  mtime(rel: string): number | null;
}

export interface Freshness {
  started_at: number;
  started_at_iso: string;
  source_newest: number;
  source_newest_iso: string;
  source_newest_files: string[];
  stale_files: string[];
  /** true/false；**拿不到启动时刻**时为 null（= 不知道，不是「新鲜」） */
  fresh: boolean | null;
}

function pad2(n: number): string {
  return (n < 10 ? "0" : "") + String(n);
}

/** Python `_iso(ts)`：`time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""` */
export function isoLocal(ts: number): string {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return d.getFullYear() + "-" + pad2(d.getMonth() + 1) + "-" + pad2(d.getDate())
    + " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
}

/** 进程启动的墙上时间（epoch 秒）；拿不到 ⇒ 0.0 */
export function processStartTime(io: FreshIo): number {
  let up: number;
  try {
    up = io.uptime();
  } catch {
    return 0.0;
  }
  if (typeof up !== "number" || !Number.isFinite(up) || up < 0) return 0.0;
  const started = io.now() - up;
  return Number.isFinite(started) && started > 0 ? started : 0.0;
}

/** ⇒ [(mtime, 相对路径)]，按时间倒序（同 mtime 按名字升序 ⇒ 可复现） */
export function sourceTimes(io: FreshIo): [number, string][] {
  const rows: [number, string][] = [];
  for (const rel of io.listTs(io.srcDir())) {
    const mt = io.mtime(rel);
    if (mt === null) continue;
    rows.push([mt, rel]);
  }
  rows.sort((a, b) => (b[0] - a[0]) || (a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
  return rows;
}

/** ⇒ 新鲜度报告（可直接塞进 /health） */
export function freshness(io: FreshIo): Freshness {
  const started = processStartTime(io);
  const rows = sourceTimes(io);
  const newest = rows.length > 0 ? rows[0][0] : 0.0;
  const stale = rows
    .filter(([mt]) => started > 0 && mt > started + TOLERANCE)
    .map(([, name]) => name);
  return {
    started_at: started,
    started_at_iso: isoLocal(started),
    source_newest: newest,
    source_newest_iso: isoLocal(newest),
    source_newest_files: rows
      .filter(([mt]) => mt >= newest - TOLERANCE)
      .map(([, name]) => name),
    stale_files: stale,
    fresh: started > 0 ? stale.length === 0 : null,
  };
}

/** 真实文件系统 + 真实时钟（网关用） */
export function realFreshIo(srcDir: string): FreshIo {
  return {
    now: () => Date.now() / 1000,
    uptime: () => process.uptime(),
    srcDir: () => srcDir,
    listTs: (dir: string): string[] => {
      const out: string[] = [];
      const walk = (d: string): void => {
        let ents: ReturnType<typeof readdirSync>;
        try {
          ents = readdirSync(d, { withFileTypes: true });
        } catch {
          return;
        }
        for (const e of ents as unknown as { name: string; isDirectory(): boolean; isFile(): boolean }[]) {
          if (e.name.startsWith(".")) continue;
          const p = join(d, e.name);
          if (e.isDirectory()) walk(p);
          else if (e.isFile() && e.name.endsWith(".ts")) {
            out.push(relative(dir, p).split("\\").join("/"));
          }
        }
      };
      walk(dir);
      out.sort();
      return out;
    },
    mtime: (rel: string): number | null => {
      try {
        return statSync(join(srcDir, rel)).mtimeMs / 1000;
      } catch {
        return null;
      }
    },
  };
}
