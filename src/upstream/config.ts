// config.ts —— Config（凭证/超时/env 读取）与 timeout_for
//
// ⚠️ 两条纪律：
//  ① **缺省值逐个对齐**（Python: os.environ.get(K, DEFAULT) ⇒ 设成空串就是空串，不是缺省）
//  ② timeout 是 **socket 读超时**（两次读之间的间隔），不是总时长
import { pyStrip } from "../protocol/pyjson.ts";
import { pyIntStrict } from "../prompt/pystr.ts";
import {
  DEFAULT_SIDECAR_CONTAINER,
  DEFAULT_SIDECAR_SSH,
  defaultCookieFile,
} from "./consts.ts";

export type Env = Record<string, string | undefined>;

export interface UpstreamConfig {
  cookieFile: string;
  sidecarSsh: string;
  sidecarContainer: string;
  cookie: string;
  token: string;
  zhsuid: string;
  casToken: string;
  addr: string;
  modelName: string;
  apiKey: string | null;
  timeout: number;
  timeoutLong: number;
  timeoutLongChars: number;
  kgTimeout: number;
  userNid: string;
  traceDir: string;
  schoolId: string;
  credSource: string;
}

/** Python: os.environ.get(K, D) —— 设了空串就是空串 */
function envGet(env: Env, key: string, dflt: string): string {
  const v = env[key];
  return v === undefined ? dflt : v;
}

/**
 * Python Config.__init__（**求值顺序与 Python 源一致** ⇒ 多个非法值时抛的是同一个）。
 * ⚠️ int() 非法即抛（Python 是构造期抛 ValueError）⇒ 这里用 pyIntStrict 同样抛。
 */
export function configFromEnv(env: Env = process.env as Env): UpstreamConfig {
  try {
    return configFromEnvInner(env);
  } catch (e) {
    // Python: Config() 构造期 int() 非法即抛 ValueError ⇒ 归一成一个可判定的错误
    const err = new Error("Config 构造失败: " + String(e));
    (err as { code?: string }).code = "config_error";
    throw err;
  }
}

export function isConfigError(e: unknown): boolean {
  return e instanceof Error && (e as { code?: string }).code === "config_error";
}

function configFromEnvInner(env: Env): UpstreamConfig {
  return {
    cookieFile: envGet(env, "POLYMAS_COOKIE_FILE", defaultCookieFile()),
    sidecarSsh: envGet(env, "POLYMAS_SIDECAR_SSH", DEFAULT_SIDECAR_SSH),
    sidecarContainer: envGet(env, "POLYMAS_SIDECAR_CONTAINER", DEFAULT_SIDECAR_CONTAINER),
    cookie: pyStrip(envGet(env, "POLYMAS_COOKIE", "")),
    token: pyStrip(envGet(env, "POLYMAS_TOKEN", "")),
    zhsuid: pyStrip(envGet(env, "POLYMAS_ZHSUID", "")),
    casToken: pyStrip(envGet(env, "POLYMAS_CAS_TOKEN", "")),
    addr: envGet(env, "POLYMAS_ADDR", "127.0.0.1:8080"),
    modelName: envGet(env, "POLYMAS_MODEL", "polymas"),
    // Python: (os.environ.get(K, "") or "").strip() or None
    apiKey: pyStrip(envGet(env, "POLYMAS_API_KEY", "")) || null,
    timeout: pyIntStrict(envGet(env, "POLYMAS_TIMEOUT", "120")),
    timeoutLong: pyIntStrict(envGet(env, "POLYMAS_TIMEOUT_LONG", "600")),
    timeoutLongChars: pyIntStrict(envGet(env, "POLYMAS_TIMEOUT_LONG_CHARS", "60000")),
    kgTimeout: pyIntStrict(envGet(env, "POLYMAS_KG_TIMEOUT", "600")),
    userNid: pyStrip(envGet(env, "POLYMAS_USER_NID", "")),
    traceDir: pyStrip(envGet(env, "POLYMAS_TRACE_DIR", "")),
    schoolId: pyStrip(envGet(env, "POLYMAS_SCHOOL_ID", "")),
    credSource: "env",
  };
}

/**
 * Python Config.timeout_for(prompt_chars)：
 *   try: n = int(prompt_chars or 0)  except: n = 0
 *   return timeout_long if n >= timeout_long_chars else timeout
 * ⚠️ 边界是 **>=**（60000 字整就走长档）。
 */
export function timeoutFor(cfg: UpstreamConfig, promptChars: unknown): number {
  let n = 0;
  try {
    if (typeof promptChars === "number") {
      if (!Number.isFinite(promptChars)) throw new Error("int() 失败");
      n = Math.trunc(promptChars);
    } else if (typeof promptChars === "string") {
      n = pyIntStrict(promptChars);
    } else if (typeof promptChars === "boolean") {
      n = promptChars ? 1 : 0;
    } else if (promptChars === null || promptChars === undefined) {
      n = 0;
    } else {
      throw new Error("int() 失败");
    }
  } catch {
    n = 0;
  }
  return n >= cfg.timeoutLongChars ? cfg.timeoutLong : cfg.timeout;
}
