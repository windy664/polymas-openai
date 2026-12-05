// creds.ts —— 凭证三级来源（env → cookie 文件 → sidecar）+ 纯辅助函数
//
// ⚠️ 全程**零网络**：sidecar 拉取与 schoolId 都做成**注入的回调**
//    （Python 侧 _fetch_school_id 会打上游；本阶段不搬，留给阶段 5/运行时）。
// ⚠️ 键序要保（cookie 串是按 m.items() 拼的）⇒ 一律走 pyLoads/PyDict。
import { readFileSync, mkdirSync, writeFileSync, chmodSync } from "node:fs";
import { dirname } from "node:path";
import { PyDict, pyDumps, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pyLen, pySlice, pyStr, pyTruthy } from "../prompt/pystr.ts";
import {
  pyB64UrlDecode,
  pyDecodeUtf8Strict,
  pyUnquote,
} from "./pytext.ts";
import { isNonDictPayloadError, nonDictPayloadError } from "./sse.ts";
import type { UpstreamConfig } from "./config.ts";

function countChar(s: string, ch: string): number {
  let n = 0;
  for (const c of s) if (c === ch) n++;
  return n;
}

/** Python _cookie_value(cookie, name)：按 ; 切、strip、前缀命中 */
export function cookieValue(cookie: string, name: string): string {
  for (const part of (cookie || "").split(";")) {
    const p = pyStrip(part);
    if (p.startsWith(name + "=")) return pySlice(p, pyLen(name) + 1);
  }
  return "";
}

/**
 * Python _jwt_field(token, field)：不验签，只读 payload 字段。
 * ⚠️ .get 在 try **内** ⇒ 载荷不是 dict 时返回 ""（与 _uinfo_field 不同！）
 */
export function jwtField(token: string, field: string): string {
  if (!token || countChar(token, ".") !== 2) return "";
  const p = token.split(".")[1] as string;
  // ⚠️ Python 的 % 对负数返回非负（(-len) % 4）；JS 的 % 保留符号 ⇒ 必须自己规整
  const padded = p + "=".repeat((4 - (pyLen(p) % 4)) % 4);
  const bytes = pyB64UrlDecode(padded);
  if (bytes === null) return "";
  const text = pyDecodeUtf8Strict(bytes);
  if (text === null) return "";
  const lr = pyLoads(text);
  if (!lr.ok) return "";
  const d = lr.value;
  if (!(d instanceof PyDict)) return "";
  const v = d.get(field);
  return pyTruthy(v) ? pyStr(v) : "";
}

/**
 * Python _uinfo_field(uinfo, field)：AI-POLY-UINFO 是 URL-encoded JSON。
 * ⚠️⚠️ Python 的 .get 在 try **外** ⇒ 载荷不是 dict 时 AttributeError **向上抛**
 *    （整个凭证装载会炸）。这里照搬。
 */
export function uinfoField(uinfo: string, field: string): string {
  if (!uinfo) return "";
  const lr = pyLoads(pyUnquote(uinfo));
  if (!lr.ok) return "";
  const d = lr.value;
  if (!(d instanceof PyDict)) throw nonDictPayloadError();
  const v = d.get(field);
  return pyTruthy(v) ? pyStr(v) : "";
}

export { isNonDictPayloadError };

/**
 * Python load_cookie_file(path)：两种格式都吃（{name: value} / Playwright 列表）。
 * ⚠️ UnicodeDecodeError ⊂ ValueError ⇒ 非法 UTF-8 也是返回 {}。
 */
export function loadCookieFile(path: string): PyDict {
  let buf: Uint8Array;
  try {
    buf = new Uint8Array(readFileSync(path));
  } catch {
    return new PyDict();
  }
  const text = pyDecodeUtf8Strict(buf);
  if (text === null) return new PyDict();
  const lr = pyLoads(text);
  if (!lr.ok) return new PyDict();
  const raw = lr.value;
  const out = new PyDict();
  if (raw instanceof PyDict) {
    for (const k of raw.keys) {
      const v = raw.map.get(k) as PyVal;
      if (typeof v === "string") out.set(k, v);
    }
    return out;
  }
  if (Array.isArray(raw)) {
    for (const c of raw) {
      if (!(c instanceof PyDict)) continue;
      if (!c.has("name")) continue;
      const nv = c.get("name");
      if (Array.isArray(nv) || nv instanceof PyDict) {
        throw new Error("TypeError: unhashable type（Python 会抛）");
      }
      // ⚠️ Python 用 c["name"] 当键；非 str 键在后续 f-string 里就是 str(k)
      const vv = c.has("value") ? c.get("value") : "";
      out.set(pyStr(nv as PyVal), vv as PyVal);
    }
    return out;
  }
  return out;
}

/** Python: "; ".join(f"{k}={v}" for k, v in m.items() if k not in ("AI-POLY-UINFO",)) */
export function joinCookieString(m: PyDict): string {
  const parts: string[] = [];
  for (const k of m.keys) {
    if (k === "AI-POLY-UINFO") continue;
    parts.push(k + "=" + pyStr(m.map.get(k) as PyVal));
  }
  return parts.join("; ");
}

function strOf(v: PyVal): string {
  return v === null ? "" : pyStr(v);
}

/**
 * Python Config._fill_from_mapping(m)（**顺序逐条对齐**，顺序错 cas_token 就取错）。
 * ⚠️ schoolId：Python 在为空时会调 _fetch_school_id()（**打上游**）⇒ 这里必须注入。
 */
export function fillFromMapping(
  cfg: UpstreamConfig,
  m: PyDict,
  fetchSchoolId?: () => string,
): void {
  if (!cfg.cookie && pyTruthy(m)) {
    cfg.cookie = joinCookieString(m);
  }
  if (!cfg.token) cfg.token = strOf(m.get("ai-poly"));
  if (!cfg.userNid) {
    const t = strOf(m.get("ai-poly"));
    cfg.userNid = jwtField(t, "userNid") || jwtField(t, "loginId");
  }
  if (!cfg.zhsuid) {
    const uinfo = strOf(m.get("AI-POLY-UINFO"));
    cfg.zhsuid = uinfoField(uinfo, "userId") || strOf(m.get("aic-zhs-u"));
  }
  if (!cfg.userNid) {
    cfg.userNid = uinfoField(strOf(m.get("AI-POLY-UINFO")), "nid");
  }
  if (!cfg.casToken) {
    cfg.casToken = strOf(m.get("zhs-jt-cas")) || strOf(m.get("jt-cas"));
  }
  // ⚠️ 用的是**当前** cfg.cookie（可能刚从 m 重建）
  if (!cfg.casToken && cfg.cookie) {
    cfg.casToken = cookieValue(cfg.cookie, "zhs-jt-cas") || cookieValue(cfg.cookie, "jt-cas");
  }
  if (!cfg.schoolId) cfg.schoolId = fetchSchoolId ? fetchSchoolId() : "";
}

/** Python sidecar 落盘：makedirs + json.dump(ensure_ascii=False) + chmod 0600 */
export function defaultWriteCookieFile(path: string, m: PyDict): void {
  try {
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, pyDumps(m), { mode: 0o600 });
    chmodSync(path, 0o600);
  } catch {
    // Python: except OSError: pass
  }
}

/** Python load_credentials 的失败文案（逐字，含 f-string 插值） */
export function credentialsErrorMessage(cfg: UpstreamConfig): string {
  return (
    "拿不到 polymas 凭证。三条路任选其一：\n" +
    "  1) 设环境变量 POLYMAS_COOKIE / POLYMAS_TOKEN / POLYMAS_ZHSUID\n" +
    "  2) 把 cookie 放到 " + cfg.cookieFile + "\n" +
    "  3) 让上游平台 sidecar 在跑（" + cfg.sidecarSsh + ":" + cfg.sidecarContainer + "）\n" +
    "     —— 它每天自动登录上游平台，cookie 一直新鲜"
  );
}

export interface LoadCredentialsOptions {
  /** 注入的 sidecar 拉取（Python: fetch_sidecar_cookies，**会 ssh**） */
  fetchSidecar?: (ssh: string, container: string) => PyDict | null;
  writeCookieFile?: (path: string, m: PyDict) => void;
  fetchSchoolId?: () => string;
}

export interface LoadCredentialsResult {
  message: string;
  credSource: string;
}

/** 拿不到凭证（Python: raise SystemExit(msg)） */
export function credentialsError(cfg: UpstreamConfig): Error {
  const e = new Error(credentialsErrorMessage(cfg));
  (e as { code?: string }).code = "credentials_missing";
  return e;
}

export function isCredentialsError(e: unknown): boolean {
  return e instanceof Error && (e as { code?: string }).code === "credentials_missing";
}

/**
 * Python Config.load_credentials()：**env → cookie 文件 → sidecar** 三级，
 * 只有前一级拿不到 ai-poly 才落下一级。
 */
export function loadCredentials(
  cfg: UpstreamConfig,
  opts: LoadCredentialsOptions = {},
): LoadCredentialsResult {
  // ① env：只要 cookie **和** token 都有就算（**不要求 zhsuid**）
  if (cfg.cookie && cfg.token) {
    cfg.credSource = "env";
    fillFromMapping(cfg, new PyDict(), opts.fetchSchoolId);
    return { message: "环境变量", credSource: cfg.credSource };
  }
  // ② 本地 cookie 文件
  const m1 = loadCookieFile(cfg.cookieFile);
  if (pyTruthy(m1.get("ai-poly"))) {
    fillFromMapping(cfg, m1, opts.fetchSchoolId);
    cfg.credSource = "file:" + cfg.cookieFile;
    return { message: "cookie 文件 " + cfg.cookieFile, credSource: cfg.credSource };
  }
  // ③ sidecar（顺带把 cookie 落盘）
  const m2 = opts.fetchSidecar ? opts.fetchSidecar(cfg.sidecarSsh, cfg.sidecarContainer) : null;
  if (m2 !== null && pyTruthy(m2.get("ai-poly"))) {
    if (opts.writeCookieFile) opts.writeCookieFile(cfg.cookieFile, m2);
    fillFromMapping(cfg, m2, opts.fetchSchoolId);
    cfg.credSource = "sidecar:" + cfg.sidecarSsh;
    return {
      message: "sidecar " + cfg.sidecarSsh + "（已缓存到 " + cfg.cookieFile + "）",
      credSource: cfg.credSource,
    };
  }
  throw credentialsError(cfg);
}
