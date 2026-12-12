// tools/gen_refresh_vectors.mjs —— refresh 的可注入部分期望表（TS 实现产出）
//
// ⚠️ 命令构造（ssh argv）TS 侧没有导出（内联在 async 函数里），所以那部分由 Rust 单测
//    用**硬编码 argv** 钉住（期望值来自 TS 源码逐字抄写，不搞「实现自己比自己」）。
import { readFileSync, writeFileSync } from "node:fs";
import {
  applyCookies,
  credentialsValid,
  refreshCredentials,
  _resetRefreshInflight,
} from "../src/upstream/refresh.ts";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const val = (json) => pyLoads(JSON.stringify(json)).value;

function baseCfg(over = {}) {
  return {
    cookieFile: "/tmp/polymas-fixture/cookies.json",
    sidecarSsh: "sidecar@host",
    sidecarContainer: "ct",
    cookie: "",
    token: "",
    zhsuid: "",
    casToken: "",
    addr: "127.0.0.1:8080",
    modelName: "polymas",
    apiKey: null,
    timeout: 120,
    timeoutLong: 600,
    timeoutLongChars: 60000,
    kgTimeout: 600,
    userNid: "",
    traceDir: "",
    schoolId: "",
    credSource: "env",
    ...over,
  };
}
const cfgDump = (c) =>
  JSON.stringify({ cookie: c.cookie, token: c.token, zhsuid: c.zhsuid, casToken: c.casToken, credSource: c.credSource });

// ── applyCookies ────────────────────────────────────────────────────────
const APPLY = [
  { id: "full", cookie: { "ai-poly": "tok", "aic-zhs-u": "z1", "zhs-jt-cas": "c1", x: "1" } },
  { id: "jt-cas-fallback", cookie: { "ai-poly": "tok", "jt-cas": "c2" } },
].map((c) => {
  const cfg = baseCfg();
  applyCookies(cfg, val(c.cookie));
  // ⚠️ 字典存 pyDumps 字符串：走 JSON 对象会丢插入序（cookie 串就是按序拼的）
  return { id: c.id, cookie_json: pyDumps(val(c.cookie)), expect: cfgDump(cfg) };
});

// ── credentialsValid ────────────────────────────────────────────────────
const VALID = [];
for (const [id, body] of [
  ["code-200", '{"code": 200, "data": 1}'],
  ["code-200-string", '{"code": "200"}'],
  ["code-201", '{"code": 201}'],
  ["garbage", "not json"],
]) {
  const ok = await credentialsValid(baseCfg(), async () => ({ status: 200, headers: [], body: new Uint8Array(Buffer.from(body, "utf8")) }));
  VALID.push({ id, body, ok });
}

// ── refreshCredentials ─────────────────────────────────────────────────
const REFRESH = [];
async function runRefresh(id, plan) {
  _resetRefreshInflight();
  const cfg = baseCfg();
  let fetches = 0;
  let triggers = 0;
  let posts = 0;
  // ⚠️ 每次验活要能返回不同结果（第一轮失败、第二轮成功才是「换发」路径）
  const bodies = plan.validBodies ?? ['{"code": 200}'];
  const ok = await refreshCredentials(cfg, {
    post: async () => {
      const body = bodies[Math.min(posts, bodies.length - 1)];
      posts += 1;
      return { status: 200, headers: [], body: new Uint8Array(Buffer.from(body, "utf8")) };
    },
    fetchSidecar: async () => {
      const m = plan.jars[Math.min(fetches, plan.jars.length - 1)];
      fetches += 1;
      return m === null ? new PyDict() : val(m);
    },
    triggerRefresh: async () => {
      triggers += 1;
      return plan.trigger;
    },
  });
  REFRESH.push({
    id,
    // jars 同样存 pyDumps 字符串（保插入序 ⇒ cookie 串逐字一致）
    plan: {
      jars_json: plan.jars.map((j) => (j === null ? null : pyDumps(val(j)))),
      trigger: plan.trigger,
      validBodies: bodies,
    },
    ok,
    fetches,
    triggers,
    posts,
    expect: cfgDump(cfg),
  });
}

await runRefresh("jar-ok", {
  jars: [{ "ai-poly": "t1", "aic-zhs-u": "z1" }],
  trigger: false,
  why: "jar 里的会话直接验活通过",
});
await runRefresh("jar-then-refresh", {
  jars: [{ "ai-poly": "old", "aic-zhs-u": "z0" }, { "ai-poly": "new", "aic-zhs-u": "z2" }],
  trigger: true,
  validBodies: ['{"code": 401}', '{"code": 200}'],
  why: "jar 验活失败 ⇒ 触发浏览器换发 ⇒ 再读一次",
});
await runRefresh("trigger-fail", {
  jars: [{ "ai-poly": "old" }],
  trigger: false,
  validBodies: ['{"code": 401}'],
  why: "jar 不行且换发失败 ⇒ false",
});
await runRefresh("jar-empty-after", {
  jars: [null, null],
  trigger: true,
  why: "换发成功但 jar 里没有 ai-poly ⇒ false",
});
await runRefresh("valid-fail-after", {
  jars: [{ "ai-poly": "a" }, { "ai-poly": "b" }],
  trigger: true,
  validBodies: ['{"code": 401}'],
  why: "两轮验活都失败 ⇒ false",
});

const out = {
  meta: {
    generated_by: "tools/gen_refresh_vectors.mjs",
    apply: APPLY.length,
    valid: VALID.length,
    refresh: REFRESH.length,
    note: "命令构造（ssh argv）不在本表：TS 未导出，改由 Rust 单测用硬编码 argv 钉住",
  },
  apply: APPLY,
  valid: VALID,
  refresh: REFRESH,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/refresh_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_refresh_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log("写出 tools/fixtures/refresh_vectors.json（apply " + APPLY.length + " / valid " + VALID.length + " / refresh " + REFRESH.length + "）");
  for (const r of REFRESH) console.log("  " + r.id + " → ok=" + r.ok + " fetches=" + r.fetches + " triggers=" + r.triggers);
} else {
  console.log(JSON.stringify(out.refresh.slice(0, 2), null, 1));
}
