// paths.ts —— 日志层的开关与路径（polymas_log.py 第 28~49、176~193 行）
//
// ⚠️ 全部**读时求值**（Python 每次调用都读 os.environ）⇒ 这里把 env 做成参数（可注入）。
import { pyStrip } from "../protocol/pyjson.ts";

export const PATH_ENV = "POLYMAS_LOG_FILE";
export const CONTENT_ENV = "POLYMAS_LOG_CONTENT";
export const IN_PATH_ENV = "POLYMAS_REQLOG_FILE";
export const FULL_ENV = "POLYMAS_REQLOG_FULL";
/** 单文件上限 + 保留份数 */
export const MAX_BYTES = 8 * 1024 * 1024;
export const KEEP = 3;
/** 网关**只读**的顶层字段 ⇒ 其余都是「客户端发了但网关没用」 */
export const READ_KEYS: readonly string[] = ["model", "messages", "tools", "stream"];

export type EnvLike = Record<string, string | undefined>;

const DEFAULT_LOG = "~/.local/share/polymas-openai/requests.jsonl";
const DEFAULT_IN = "~/.local/share/polymas-openai/requests_in.jsonl";

/**
 * Python os.path.expanduser("~/x")。
 * ⚠️ HOME 没设时 Python 会退到 pwd 数据库；TS 没有 ⇒ 原样返回（判据里 HOME 一定设了）。
 */
export function expanduser(p: string, env: EnvLike): string {
  if (!p.startsWith("~")) return p;
  const home = env["HOME"];
  if (!home) return p;
  return home + p.slice(1);
}

function envOr(env: EnvLike, name: string): string {
  return pyStrip(env[name] ?? "");
}

function isOff(e: string): boolean {
  return e === "off" || e === "none" || e === "-";
}

/** Python default_path() */
export function defaultPath(env: EnvLike = process.env as EnvLike): string {
  const e = envOr(env, PATH_ENV);
  if (isOff(e)) return "";
  if (e) return e;
  return expanduser(DEFAULT_LOG, env);
}

/** Python content_enabled() */
export function contentEnabled(env: EnvLike = process.env as EnvLike): boolean {
  const e = envOr(env, CONTENT_ENV);
  return !(e === "" || e === "0");
}

/** Python incoming_path() */
export function incomingPath(env: EnvLike = process.env as EnvLike): string {
  const e = envOr(env, IN_PATH_ENV);
  if (isOff(e)) return "";
  if (e) return e;
  return expanduser(DEFAULT_IN, env);
}

/** Python full_enabled() */
export function fullEnabled(env: EnvLike = process.env as EnvLike): boolean {
  const e = envOr(env, FULL_ENV);
  return !(e === "" || e === "0");
}
