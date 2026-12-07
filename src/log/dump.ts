// dump.ts —— 出站响应体按需转储（2026-12-07 补观测盲区）
//
// ⚠️ 三条纪律：
//   ① **缺省关**：POLYMAS_DUMP_RESPONSE 未设 ⇒ 一行都不写，生产行为逐字不变。
//   ② **静默失败不许静默**（纪律③）：转储失败必须喊到 stderr，不许 catch 里空转。
//   ③ **期望值不共表**（纪律①）：判据自己硬编码，不引用本文件的常量。
//
// ⭐ 为什么要有它：ISS-001（deepseek 问卷乱码）判不了 A/B 分支，就是因为
//    日志只记元数据与上游原文，**不记网关最终吐给客户端的字节**。
import { appendFileSync, mkdirSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname } from "node:path";
import { PyDict, PyNum, pyLower, pyStrip } from "../protocol/pyjson.ts";
import { pyDump, encodeUtf8Strict } from "../openai/pydump.ts";
import { pyRoundTo } from "./format.ts";
import { pyFloatNum } from "./write.ts";
import { expanduser, type EnvLike } from "./paths.ts";
import { rotate } from "./rotate.ts";

export const DUMP_ENV = "POLYMAS_DUMP_RESPONSE";
export const DUMP_PATH_ENV = "POLYMAS_DUMP_FILE";
export const DUMP_MAX_ENV = "POLYMAS_DUMP_MAX_BYTES";
export const DEFAULT_MAX_BYTES = 65536;
export const DUMP_FILE_MAX = 8 * 1024 * 1024;
export const DUMP_KEEP = 3;

const DEFAULT_DUMP = "~/.local/share/polymas-openai/responses.jsonl";

/** Python: (os.environ.get(X) or "").strip().lower() in ("1","on","true","yes") */
export function dumpEnabled(env: EnvLike): boolean {
  const v = pyLower(pyStrip(env[DUMP_ENV] ?? ""));
  return v === "1" || v === "on" || v === "true" || v === "yes";
}

/** 空 / off / none / - ⇒ 不写；否则用给定路径；缺省走 responses.jsonl */
export function dumpPath(env: EnvLike): string {
  const raw = pyStrip(env[DUMP_PATH_ENV] ?? "");
  if (raw === "off" || raw === "none" || raw === "-") return "";
  if (raw) return raw;
  return expanduser(DEFAULT_DUMP, env);
}

/** 单条正文最多存多少**字节**；非法值退回缺省 */
export function dumpMaxBytes(env: EnvLike): number {
  const raw = pyStrip(env[DUMP_MAX_ENV] ?? "");
  if (!raw) return DEFAULT_MAX_BYTES;
  if (!/^[+-]?[0-9]+$/.test(raw)) return DEFAULT_MAX_BYTES;
  const n = parseInt(raw, 10);
  if (!Number.isSafeInteger(n) || n < 0) return DEFAULT_MAX_BYTES;
  return n;
}

/** 严格解码：valid=false 表示这段字节不是合法 UTF-8（乱码的硬信号） */
export function decodeStrict(body: Uint8Array): { text: string; valid: boolean } {
  try {
    const dec = new TextDecoder("utf-8", { fatal: true });
    return { text: dec.decode(body), valid: true };
  } catch {
    return { text: new TextDecoder("utf-8").decode(body), valid: false };
  }
}

function countFffd(s: string): number {
  let n = 0;
  for (const ch of s) {
    if (ch === "\ufffd") n += 1;
  }
  return n;
}

export interface DumpFields {
  model: string | null;
  course: string | null;
  stream: 0 | 1;
  status: number;
  contentType: string | null;
}

export interface DumpOpts {
  env?: EnvLike;
  now: number;
  /** 失败喊话的出口（判据捕获；缺省 stderr） */
  sink?: (line: string) => void;
}

/** 写一条转储记录。返回 true=写了；false=没开 / 没路径 / 写失败（后者已喊话） */
export function dumpResponse(fields: DumpFields, body: Uint8Array, opts: DumpOpts): boolean {
  const env = opts.env ?? (process.env as EnvLike);
  if (!dumpEnabled(env)) return false;
  const path = dumpPath(env);
  if (!path) return false;
  const max = dumpMaxBytes(env);
  const over = max > 0 && body.length > max;
  const whole = decodeStrict(body);
  const kept = over ? decodeStrict(body.subarray(0, max)).text : whole.text;

  const rec = new PyDict();
  rec.set("ts", pyFloatNum(pyRoundTo(opts.now, 3)));
  rec.set("kind", "response_dump");
  rec.set("stream", new PyNum(fields.stream === 1 ? "1" : "0"));
  rec.set("status", new PyNum(String(fields.status)));
  if (fields.model !== null) rec.set("model", fields.model);
  if (fields.course !== null) rec.set("course", fields.course);
  if (fields.contentType !== null) rec.set("content_type", fields.contentType);
  rec.set("bytes", new PyNum(String(body.length)));
  rec.set("stored_chars", new PyNum(String([...kept].length)));
  rec.set("truncated", new PyNum(over ? "1" : "0"));
  rec.set("utf8_valid", new PyNum(whole.valid ? "1" : "0"));
  rec.set("fffd", new PyNum(String(countFffd(kept))));
  try {
    const h = createHash("sha256").update(Buffer.from(body)).digest("hex");
    rec.set("sha256_16", h.slice(0, 16));
  } catch {
    // 摘要拿不到不影响转储
  }
  rec.set("body", kept);

  try {
    mkdirSync(dirname(path) || ".", { recursive: true });
    rotate(path, DUMP_FILE_MAX, DUMP_KEEP);
    appendFileSync(path, encodeUtf8Strict(pyDump(rec) + "\n"));
    return true;
  } catch (e) {
    const nm = e instanceof Error ? e.constructor.name : typeof e;
    const msg = e instanceof Error ? e.message : String(e);
    const line = "[polymas-ts] 响应体转储失败：" + nm + ": " + msg;
    try {
      if (opts.sink) opts.sink(line);
      else process.stderr.write(line + "\n");
    } catch {
      // 连喊都失败就算了，但不能影响请求
    }
    return false;
  }
}
