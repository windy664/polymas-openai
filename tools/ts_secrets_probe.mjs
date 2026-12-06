// tools/ts_secrets_probe.mjs —— 把本机凭证**值**写到 stdout（给 `gh secret set` 用）
//
// ⭐ 2026-12-06：顶替原 tools/ci_secrets.py（它 import polymas_openai 拿凭证）。
//
// ⚠️ 只在**管道**里用：
//     node tools/ts_secrets_probe.mjs POLYMAS_COOKIE | gh secret set POLYMAS_COOKIE
//   **绝不**把值打印到终端 / 日志。
//
// 用法：
//   --check    验活（作废就让 sidecar 用浏览器换发一次再验）；打印 OK / EXPIRED
//   --refresh  无条件让 sidecar 换发一次再验活（顶替旧 `polymas_openai.py --refresh-cred`）
//   <KEY>      打印 POLYMAS_COOKIE / POLYMAS_TOKEN / POLYMAS_ZHSUID 之一的值
import { configFromEnv } from "../src/upstream/config.ts";
import { loadCredentials, isCredentialsError, defaultWriteCookieFile } from "../src/upstream/creds.ts";
import {
  credentialsValid, refreshCredentials, fetchSidecarCookies,
} from "../src/upstream/refresh.ts";
import { nodePost } from "../src/gateway/upstreamclient.ts";

const KEYS = {
  POLYMAS_COOKIE: "cookie",
  POLYMAS_TOKEN: "token",
  POLYMAS_ZHSUID: "zhsuid",
};

function usage() {
  process.stderr.write(
    "用法：node tools/ts_secrets_probe.mjs {--check | --refresh | "
    + Object.keys(KEYS).join(" | ") + "}\n",
  );
}

const arg = process.argv[2] || "";
if (!arg) { usage(); process.exit(2); }

const cfg = configFromEnv(process.env);
try {
  // ⭐ 与网关同款三级来源（env → cookie 文件 → sidecar）；sidecar 命中时顺手落盘
  loadCredentials(cfg, {
    fetchSidecar: (ssh, container) => fetchSidecarCookies(ssh, container),
    writeCookieFile: (path, m) => defaultWriteCookieFile(path, m),
  });
} catch (e) {
  if (isCredentialsError(e)) {
    process.stderr.write(String(e.message || e) + "\n");
    process.exit(1);
  }
  throw e;
}

if (arg === "--check" || arg === "--refresh") {
  let ok = await credentialsValid(cfg, nodePost);
  if (!ok || arg === "--refresh") {
    process.stderr.write(
      "凭证" + (ok ? "按要求刷新" : "作废")
      + " ⇒ 让 sidecar 用浏览器换发一次（30~60 秒）\n",
    );
    try {
      ok = await refreshCredentials(cfg, { post: nodePost });
    } catch (e) {
      process.stderr.write("换发失败：" + String(e && e.message ? e.message : e) + "\n");
      ok = false;
    }
  }
  process.stdout.write(ok ? "OK" : "EXPIRED");
  process.exit(ok ? 0 : 1);
}

if (!(arg in KEYS)) {
  process.stderr.write("未知 key：" + arg + "\n");
  usage();
  process.exit(2);
}

const val = cfg[KEYS[arg]];
if (!val) {
  process.stderr.write("值是空的：" + arg + "\n");
  process.exit(1);
}
process.stdout.write(String(val));