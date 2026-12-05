// write.ts —— Python _append() / event() / request() / incoming()（polymas_log.py 第 147~314 行）
//
// ⚠️ 三条照搬的语义：
//   ① 写文件一律 `json.dumps(rec, ensure_ascii=False) + "\n"`，编码失败（孤立代理对）**静默不写**
//   ② event() 里 `_human(rec)` 在 try **之外** ⇒ 它抛就抛（不吞）
//   ③ incoming() 整体包在 try 里 ⇒ 留痕失败绝不能影响正常服务
import { appendFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { PyDict, PyNum, type PyVal } from "../protocol/pyjson.ts";
import { encodeUtf8Strict, pyDump, pyFloatRepr } from "../openai/pydump.ts";
import { pyRoundTo } from "./format.ts";
import { defaultPath, expanduser, fullEnabled, incomingPath, type EnvLike } from "./paths.ts";
import { rotate } from "./rotate.ts";
import { human } from "./human.ts";
import { summarizeBody } from "./summarize.ts";
import { reasoningCap } from "./cap.ts";

/** Python float ⇒ PyNum（保证 dumps 时走 float repr，哪怕值是整数） */
export function pyFloatNum(n: number): PyNum {
  return new PyNum(pyFloatRepr(n));
}

/** Python _append(path, rec) */
export function append(path: string, rec: PyDict): void {
  try {
    mkdirSync(dirname(path) || ".", { recursive: true });
    rotate(path);
    // ⚠️ encode 严格：孤立代理对 ⇒ 抛 ⇒ 被下面的 catch 吞掉 ⇒ **文件不写**
    appendFileSync(path, encodeUtf8Strict(pyDump(rec) + "\n"));
  } catch {
    // Python: except Exception: pass
  }
}

export interface EventOpts {
  env?: EnvLike;
  now: number;
  /** print(line, flush=True) 的替代（判据要捕获这一行） */
  sink?: (line: string) => void;
  capFn?: () => bigint;
}

/** Python event(name, **fields) */
export function event(name: string, fields: PyDict | null, opts: EventOpts): void {
  const env = opts.env ?? (process.env as EnvLike);
  const rec = new PyDict();
  rec.set("ts", pyFloatNum(pyRoundTo(opts.now, 3)));
  rec.set("event", name);
  if (fields) {
    for (const k of fields.keys) {
      const v = fields.get(k);
      if (v === null) continue; // ⚠️ Python: if v is not None
      rec.set(k, v); // ⚠️ 已存在的键保持原位置（dict.update 语义）
    }
  }
  // ⚠️ _human 在 try 之外 ⇒ 它抛就抛
  const line = human(rec, opts.now, opts.capFn ?? reasoningCap);
  try {
    if (opts.sink) opts.sink(line);
  } catch {
    // Python: except Exception: pass
  }
  const path = defaultPath(env);
  if (!path) return;
  append(path, rec);
}

/** Python request(**fields) */
export function request(fields: PyDict | null, opts: EventOpts): void {
  event("request", fields, opts);
}

/** Python incoming(body, **extra) */
export function incoming(
  body: PyVal | undefined,
  extra: PyDict | null,
  opts: { env?: EnvLike; now: number },
): void {
  try {
    const env = opts.env ?? (process.env as EnvLike);
    const rec = new PyDict();
    rec.set("ts", pyFloatNum(pyRoundTo(opts.now, 3)));
    rec.set("event", "incoming");
    const s = summarizeBody(body, env);
    for (const k of s.keys) rec.set(k, s.get(k));
    if (extra) {
      for (const k of extra.keys) {
        const v = extra.get(k);
        if (v === null) continue;
        rec.set(k, v);
      }
    }
    const path = incomingPath(env);
    if (path) append(path, rec);
    if (fullEnabled(env)) {
      const base = path ? dirname(path) : expanduser("~/.local/share/polymas-openai", env);
      const full = new PyDict();
      full.set("ts", rec.get("ts"));
      full.set("event", "incoming_full");
      full.set("body", body === undefined ? null : body);
      append(join(base, "requests_full.jsonl"), full);
    }
  } catch {
    // Python: except Exception: pass —— 留痕失败绝不能影响正常服务
  }
}
