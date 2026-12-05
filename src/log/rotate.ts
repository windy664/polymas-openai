// rotate.ts —— 日志轮转（polymas_log.py 第 52~67 行）
//
// ⚠️ 顺序照搬：先把 path.2 → path.3、path.1 → path.2，最后 path → path.1。
// ⚠️ Python 只捕 OSError；中途失败时**已做的 rename 不回滚**（这里同样如此）。
import { existsSync, renameSync, statSync } from "node:fs";
import { KEEP, MAX_BYTES } from "./paths.ts";

export function rotate(path: string, maxBytes: number = MAX_BYTES, keep: number = KEEP): void {
  try {
    if (statSync(path).size < maxBytes) return;
  } catch {
    return; // Python: except OSError: return（文件不存在等）
  }
  try {
    for (let i = keep - 1; i > 0; i--) {
      const src = path + "." + i;
      const dst = path + "." + (i + 1);
      if (existsSync(src)) renameSync(src, dst);
    }
    renameSync(path, path + ".1");
  } catch {
    // Python: except OSError: pass
  }
}
