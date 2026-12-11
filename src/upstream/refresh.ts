// refresh.ts —— 凭证过期后的**自动续期**（Python refresh_credentials 的移植）
//
// ⭐ 为什么必须有：polymas 会话的**服务端过期**比 JWT 的 exp 早得多
//    （实测 11:46 还能用、19:23 同一串 cookie 一律 401）⇒
//    没有任何「用旧 cookie 重算」的路，**只能让 sidecar 用浏览器重新走 SSO**。
//    不接这段 = 切流后几小时全站 502 且不自愈。
//
// ⚠️⚠️ 与 Python 的唯一结构性差异：**不能同步阻塞**。
//    Python 用 threading.Lock + subprocess.run（阻塞的是单个线程）；
//    Node 若用 spawnSync 跑 300 秒的浏览器换发，会把**整个事件循环**卡死
//    ⇒ 所有正在处理的请求全部停摆。⇒ 这里一律用异步 spawn + Promise，
//    「并发只跑一次」用 in-flight promise 实现（等价 Python 的锁）。
import { spawn } from "node:child_process";
import { chmodSync, mkdirSync, renameSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { PyDict, PyNum, pyDumps, pyLoads, pyStrip, type PyVal } from "../protocol/pyjson.ts";
import { pyStr, pyTruthy } from "../prompt/pystr.ts";
import { CLOUD_API, ORIGIN, SIDECAR_CONTAINER_CANDIDATES, WANTED_COOKIES } from "./consts.ts";
import { joinCookieString } from "./creds.ts";
import { buildPostRequest } from "./http.ts";
import type { HeaderList } from "./headers.ts";
import { pyDecodeUtf8Replace } from "./pytext.ts";
import type { UpstreamConfig } from "./config.ts";
import type { NetPost } from "../gateway/upstreamclient.ts";

// ── 异步跑一条命令（不阻塞事件循环）────────────────────────────────────

export interface CmdResult {
  stdout: string;
  /** 进程正常退出（超时 / 起不来都是 false） */
  exited: boolean;
}

export function runCmd(cmd: string[], timeoutMs: number): Promise<CmdResult> {
  return new Promise((resolve) => {
    let stdout = "";
    let done = false;
    const finish = (exited: boolean): void => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve({ stdout, exited });
    };
    let child;
    try {
      child = spawn(cmd[0] as string, cmd.slice(1), { stdio: ["ignore", "pipe", "pipe"] });
    } catch {
      resolve({ stdout: "", exited: false });
      return;
    }
    const timer = setTimeout(() => {
      try { child.kill("SIGKILL"); } catch { /* pass */ }
      finish(false);
    }, timeoutMs);
    if (typeof timer.unref === "function") timer.unref();
    child.stdout?.on("data", (d: Buffer) => { stdout += String(d); });
    child.on("error", () => finish(false));
    child.on("close", () => finish(true));
  });
}

// ── sidecar ─────────────────────────────────────────────────────────────

/** Python fetch_sidecar_cookies：容器名会变 ⇒ 指定名拿不到就试候选名 */
export async function fetchSidecarCookies(ssh: string, container: string): Promise<PyDict> {
  const keep = JSON.stringify(WANTED_COOKIES.slice().sort());
  const py = 'import json;d=json.load(open("/app/data/cookies.json"));'
    + "keep=" + keep + ";"
    + 'print(json.dumps({c["name"]:c.get("value","") for c in d '
    + 'if c.get("name") in keep}, ensure_ascii=False))';
  const names = [container].concat(
    SIDECAR_CONTAINER_CANDIDATES.filter((c) => c !== container));
  for (const name of names) {
    const cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
      "-o", "StrictHostKeyChecking=no", ssh,
      "docker exec " + name + " python3 -c " + JSON.stringify(py)];
    const r = await runCmd(cmd, 40000);
    const txt = r.stdout.trim();
    if (!txt) continue;
    const lr = pyLoads(txt);
    if (!lr.ok || !(lr.value instanceof PyDict)) continue;
    if (pyTruthy(lr.value.get("ai-poly"))) {
      if (name !== container) {
        process.stderr.write("[polymas] ⚠️ sidecar 容器 " + container
          + " 不存在，已改用 " + name + "\n");
      }
      return lr.value;
    }
  }
  return new PyDict();
}

/** Python trigger_sidecar_session_refresh：让 sidecar 用浏览器走 SSO 换发（30~60s） */
export async function triggerSidecarSessionRefresh(
  ssh: string, container: string,
): Promise<boolean> {
  const inner = "cd /app && timeout 200 xvfb-run -a "
    + "python3 -u /scripts/refresh_polymas_session.py";
  const cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
    "-o", "StrictHostKeyChecking=no", ssh,
    "docker exec " + container + " sh -c " + JSON.stringify(inner)];
  const r = await runCmd(cmd, 300000);
  const ok = r.stdout.includes("[refresh] 已写回");
  process.stderr.write("[polymas] sidecar 会话刷新："
    + (ok ? "✅ 已换发" : "❌ 失败") + "\n");
  return ok;
}

// ── Ru41（局域网常驻）取凭证 ──────────────────────────────────────────────
// ⭐ 2026-12-11 用户定调：凭证登录交给局域网常驻主机
//    （它 7×24 在线、自带 CAS 验证码求解），网关只管来取现成会话。
//    命令：docker exec <容器> ru41 jwxt zhs-cookies → JSON {ok, cookies:{...}}
//    ⚠️ 主机地址一律走 env（仓库里不写内网 IP / 平台名）。

export const RU41_SSH_ENV = "POLYMAS_RU41_SSH";
export const RU41_CONTAINER_ENV = "POLYMAS_RU41_CONTAINER";
export const DEFAULT_RU41_SSH = "ru41-prod"; // ssh 别名，真实地址在 ssh config 里
export const DEFAULT_RU41_CONTAINER = "ru41-zhihuishu";
/** 关掉 Ru41 取凭证（回到 sidecar jar / 浏览器换发） */
export const RU41_OFF_ENV = "POLYMAS_RU41_OFF";

/** Python: 从 stdout 里截最后一个 JSON 对象（插件可能先打日志行） */
function lastJsonObject(text: string): PyDict | null {
  // 命令会先打 "[plugins] …" 之类的日志、后面也可能跟日志 ⇒ 逐个 "{" 起点
  // 配每个 "}" 终点试解析，取最外层那个能解的（先试跨度最大的）。
  const starts: number[] = [];
  const ends: number[] = [];
  for (let i = 0; i < text.length; i++) {
    if (text[i] === "{") starts.push(i);
    else if (text[i] === "}") ends.push(i);
  }
  for (let s = 0; s < starts.length; s++) {
    for (let e = ends.length - 1; e >= 0; e--) {
      const a = starts[s] as number;
      const b = ends[e] as number;
      if (b <= a) continue;
      const lr = pyLoads(text.slice(a, b + 1));
      if (lr.ok && lr.value instanceof PyDict) return lr.value;
    }
  }
  return null;
}

/** 向局域网常驻主机要一份上游会话；拿不到返回空 dict（不抛）。 */
export async function fetchRu41Cookies(
  ssh: string, container: string,
): Promise<PyDict> {
  const cmd = [
    "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
    "-o", "StrictHostKeyChecking=no", ssh,
    "docker exec " + container + " ru41 jwxt zhs-cookies",
  ];
  const r = await runCmd(cmd, 300_000);
  if (!r.exited) {
    process.stderr.write("[polymas] Ru41 取凭证：ssh 失败或超时\n");
    return new PyDict();
  }
  const d = lastJsonObject(r.stdout.trim());
  if (d === null) {
    process.stderr.write("[polymas] Ru41 取凭证：输出不是 JSON\n");
    return new PyDict();
  }
  if (!pyTruthy(d.get("ok"))) {
    process.stderr.write("[polymas] Ru41 取凭证失败：status=" + pyStr(d.get("status"))
      + " final=" + pyStr(d.get("final_url")).slice(0, 60) + "\n");
    return new PyDict();
  }
  const raw = d.get("cookies");
  if (!(raw instanceof PyDict)) return new PyDict();
  const out = new PyDict();
  for (const k of raw.keys) {
    const v = raw.map.get(k);
    if (pyTruthy(v)) out.set(k, v as PyVal);
  }
  return out;
}

// ── 验活 / 应用 ─────────────────────────────────────────────────────────

/** Python credentials_valid：打最轻的接口，code == 200 才算活 */
export async function credentialsValid(
  cfg: UpstreamConfig, post: NetPost,
): Promise<boolean> {
  try {
    const headers: HeaderList = [
      ["Cookie", cfg.cookie],
      ["Authorization", cfg.token],
      ["Zhsuid", cfg.zhsuid],
      ["Content-Type", "application/json;charset=UTF-8"],
      ["Origin", ORIGIN],
    ];
    const req = buildPostRequest(
      CLOUD_API + "/user/user/v2/get-current-user-detail", new PyDict(), headers, 20);
    const resp = await post(req);
    const lr = pyLoads(pyDecodeUtf8Replace(resp.body));
    if (!lr.ok || !(lr.value instanceof PyDict)) return false;
    const code = lr.value.get("code");
    // ⚠️ Python `d.get("code") == 200`：字符串 "200" **不等于** 200
    return code instanceof PyNum && Number(code.raw) === 200;
  } catch {
    return false;
  }
}

function strOrEmpty(d: PyDict, k: string): string {
  return d.has(k) ? pyStr(d.get(k)) : "";
}

/**
 * Python _apply_cookies：**无条件覆盖** cfg + 原子写落盘。
 * ⚠️ 不能复用 creds.ts 的 fillFromMapping（它只在字段为空时填）。
 */
export function applyCookies(cfg: UpstreamConfig, m: PyDict): void {
  try {
    mkdirSync(dirname(cfg.cookieFile), { recursive: true });
    // ⭐ 原子写：先写临时文件再 rename ⇒ 读方不会看到半截文件
    const tmp = cfg.cookieFile + ".tmp";
    writeFileSync(tmp, pyDumps(m), { encoding: "utf8" });
    chmodSync(tmp, 0o600);
    renameSync(tmp, cfg.cookieFile);
  } catch {
    // Python: except OSError: pass
  }
  cfg.cookie = joinCookieString(m);
  cfg.token = strOrEmpty(m, "ai-poly");
  const aic = m.get("aic-zhs-u");
  if (pyTruthy(aic)) cfg.zhsuid = pyStr(aic);
  const cas = m.get("zhs-jt-cas");
  const cas2 = m.get("jt-cas");
  if (pyTruthy(cas) || pyTruthy(cas2)) {
    cfg.casToken = pyTruthy(cas) ? pyStr(cas) : pyStr(cas2);
  }
  cfg.credSource = "sidecar:" + cfg.sidecarSsh;
}

// ── 续期（并发只跑一次）────────────────────────────────────────────────

export interface RefreshDeps {
  post: NetPost;
  fetchSidecar?: (ssh: string, container: string) => Promise<PyDict>;
  triggerRefresh?: (ssh: string, container: string) => Promise<boolean>;
}

let inflight: Promise<boolean> | null = null;

/**
 * Python refresh_credentials：拉 sidecar → 应用 → 验活；
 * 还不行就**让 sidecar 用浏览器换发**再拉一次。
 *
 * ⚠️ 并发只跑一次（等价 Python 的 _REFRESH_LOCK）：多个请求同时 401
 *    ⇒ 只触发一次浏览器换发。
 */
export function refreshCredentials(
  cfg: UpstreamConfig, deps: RefreshDeps,
): Promise<boolean> {
  if (inflight !== null) return inflight;
  const fetchSidecar = deps.fetchSidecar ?? fetchSidecarCookies;
  const trigger = deps.triggerRefresh ?? triggerSidecarSessionRefresh;
  const p = (async (): Promise<boolean> => {
    try {
      // ① 先读 sidecar 的 cookie jar：一次 ssh 读文件，最快；jar 由保活定时器维持新鲜
      let m0 = await fetchSidecar(cfg.sidecarSsh, cfg.sidecarContainer);
      if (pyTruthy(m0.get("ai-poly"))) {
        applyCookies(cfg, m0);
        if (await credentialsValid(cfg, deps.post)) {
          process.stderr.write("[polymas] 续期：已用 sidecar jar 的会话\n");
          return true;
        }
        process.stderr.write("[polymas] 续期：sidecar jar 的会话验活失败\n");
      }
      // ② 再向局域网常驻主机要（它负责 CAS 单点登录，验活失败时是第二手）
      const ru41Off = pyStrip((process.env[RU41_OFF_ENV] ?? "")).toLowerCase();
      if (!(ru41Off === "1" || ru41Off === "on" || ru41Off === "true" || ru41Off === "yes")) {
        const ssh = pyStrip(process.env[RU41_SSH_ENV] ?? "") || DEFAULT_RU41_SSH;
        const ct = pyStrip(process.env[RU41_CONTAINER_ENV] ?? "") || DEFAULT_RU41_CONTAINER;
        const fromRu41 = await fetchRu41Cookies(ssh, ct);
        if (pyTruthy(fromRu41.get("ai-poly"))) {
          applyCookies(cfg, fromRu41);
          if (await credentialsValid(cfg, deps.post)) {
            process.stderr.write("[polymas] 续期：已用 Ru41 的会话（" + ct + "）\n");
            return true;
          }
          process.stderr.write("[polymas] 续期：Ru41 给的会话验活失败\n");
        }
      }
      let m = await fetchSidecar(cfg.sidecarSsh, cfg.sidecarContainer);
      if (!pyTruthy(m.get("ai-poly"))) return false;
      applyCookies(cfg, m);
      if (await credentialsValid(cfg, deps.post)) return true;
      // ⚠️ cookie jar 里的值已作废 ⇒ 必须让浏览器重新走 SSO
      if (!await trigger(cfg.sidecarSsh, cfg.sidecarContainer)) return false;
      m = await fetchSidecar(cfg.sidecarSsh, cfg.sidecarContainer);
      if (!pyTruthy(m.get("ai-poly"))) return false;
      applyCookies(cfg, m);
      return await credentialsValid(cfg, deps.post);
    } finally {
      if (inflight === p) inflight = null;
    }
  })();
  inflight = p;
  return p;
}

/** 判据用：清掉 in-flight 状态（每个用例之间隔离） */
export function _resetRefreshInflight(): void {
  inflight = null;
}