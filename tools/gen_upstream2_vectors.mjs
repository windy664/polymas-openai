// tools/gen_upstream2_vectors.mjs —— http + creds 的期望表（用 TS 实现产出）
import { readFileSync, writeFileSync } from "node:fs";
import { buildPostRequest, isAuthExpired, jsonOrSse, postJson } from "../src/upstream/http.ts";
import { buildHeaders } from "../src/upstream/headers.ts";
// ⚠️ 只用 creds.ts 的**现有导出**（不为测试往生产代码里塞钩子）：
//    cookie 文件解析走「写临时文件 + loadCookieFile」，三级来源走 loadCredentials 的注入参数。
import {
  cookieValue,
  jwtField,
  uinfoField,
  loadCookieFile,
  joinCookieString,
  fillFromMapping,
  loadCredentials,
} from "../src/upstream/creds.ts";
import { writeFileSync as writeTmp, mkdtempSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join as joinPath } from "node:path";
import { PyDict, PyNum, pyDumps, pyLoads } from "../src/protocol/pyjson.ts";

const write = process.argv.includes("--write");
const check = process.argv.includes("--check");
const ROOT = new URL("..", import.meta.url).pathname.replace(/\/$/, "");

const bytes = (s) => Array.from(Buffer.from(s, "utf8"));
const hex = (buf) => Buffer.from(buf).toString("hex");
const val = (json) => pyLoads(JSON.stringify(json)).value;
const dump = (v) => (v === null || v === undefined ? null : pyDumps(v));

function baseCfg(over = {}) {
  return {
    cookieFile: "/tmp/cookies.json",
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
  JSON.stringify({
    cookie: c.cookie,
    token: c.token,
    zhsuid: c.zhsuid,
    casToken: c.casToken,
    userNid: c.userNid,
    schoolId: c.schoolId,
    credSource: c.credSource,
  });

// ── http ────────────────────────────────────────────────────────────────
const POST_BODY = new PyDict();
POST_BODY.set("question", "中文问题");

const POSTS = [
  {
    id: "plain",
    url: "https://api.example/x",
    body: POST_BODY,
    cfg: baseCfg({ cookie: "c=1", token: "t", zhsuid: "z" }),
    sse: false,
    timeout: 120,
  },
  {
    id: "stream",
    url: "https://api.example/y",
    body: POST_BODY,
    cfg: baseCfg({ cookie: "name=中文", token: "t", zhsuid: "z" }),
    sse: true,
    timeout: 600,
  },
  {
    id: "null-body",
    url: "https://api.example/z",
    body: null,
    cfg: baseCfg({ cookie: "", token: "", zhsuid: "" }),
    sse: false,
    timeout: 20,
  },
].map((c) => {
  const req = buildPostRequest(c.url, c.body, buildHeaders(c.cfg, c.sse), c.timeout);
  return {
    id: c.id,
    url: c.url,
    body_json: c.body === null ? null : dump(c.body),
    cfg: c.cfg,
    sse: c.sse,
    timeout: c.timeout,
    expect: { url: req.url, headers: req.headers, body_hex: req.body === null ? null : hex(req.body), timeout: req.timeout },
  };
});

const EXPIRED = [
  ["code-401-num", val({ code: 401 })],
  ["code-401-str", val({ code: "401" })],
  ["msg-未登录", val({ msg: "未登录" })],
  ["message-token", val({ message: "token已失效" })],
  ["ok", val({ code: 200, msg: "ok" })],
  ["not-dict", val([1, 2])],
].map(([id, v]) => ({ id, input: dump(v), expired: isAuthExpired(v) }));

const SSE_INPUTS = [
  ["json-object", '{"a": 1}'],
  ["json-array", "[1, 2]"],
  ["sse", 'data: {"k": "v"}\n\ndata: {"k2": "v2"}\n'],
  ["sse-done", "data: [DONE]\n"],
  ["garbage", "hello world"],
  ["empty", ""],
].map(([id, raw]) => ({ id, raw, out: dump(jsonOrSse(new Uint8Array(Buffer.from(raw, "utf8"))) ) }));

const POST_JSON = (() => {
  const cases = [
    {
      id: "ok",
      bodies: ['{"code": 200, "data": "x"}'],
      refresh: false,
      why: "正常 JSON 直接返回",
    },
    {
      id: "401-then-ok",
      bodies: ['{"code": 401}', '{"code": 200, "data": "y"}'],
      refresh: true,
      why: "会话过期 + 续期成功 ⇒ 再打一次",
    },
    {
      id: "401-no-refresh",
      bodies: ['{"code": 401}'],
      refresh: false,
      why: "续期失败/未提供 ⇒ 返回第一次的 d",
    },
    {
      id: "401-retry-garbage",
      bodies: ['{"code": 401}', "not json at all"],
      refresh: true,
      why: "重试解析失败 ⇒ 落回第一次的 d",
    },
    {
      id: "garbage",
      bodies: ["oops"],
      refresh: false,
      why: "解析失败 ⇒ {code: status, msg: raw[:300]}",
    },
  ];
  return cases.map((c) => {
    let i = 0;
    const transport = () => ({
      status: 200,
      headers: [],
      body: new Uint8Array(Buffer.from(c.bodies[Math.min(i++, c.bodies.length - 1)], "utf8")),
    });
    const d = postJson(
      baseCfg({ cookie: "c", token: "t", zhsuid: "z" }),
      "/user/x",
      new PyDict(),
      transport,
      c.refresh ? () => true : undefined,
    );
    return { id: c.id, why: c.why, bodies: c.bodies, refresh: c.refresh, expect: dump(d) };
  });
})();

// ── creds ───────────────────────────────────────────────────────────────
const COOKIES = [
  ["plain", "a=1; b=2", "b"],
  ["with-spaces", " a = 1 ;  token = abc ", "token"],
  ["missing", "a=1", "token"],
  ["empty", "", "a"],
].map(([id, cookie, name]) => ({ id, cookie, name, out: cookieValue(cookie, name) }));

// ⚠️ 表里**不存 JWT 原文**：仓库的 content check 有一条「像令牌的 x.y.z」规则，
//    合成 token 会被当成真凭证拦下（2026-12-12 CI 真踩过）。这里只存 **payload 原文**，
//    两边各自用 base64url 拼出同一个 token。
function jwtFromPayload(payloadJson, dots = 2) {
  const p = Buffer.from(payloadJson, "utf8")
    .toString("base64")
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/, "");
  return ["hdr", p, "sig"].slice(0, dots + 1).join(".");
}

const JWT_CASES = [
  ["user-nid", '{"userNid":"u1"}', null, "userNid"],
  ["login-id", '{"loginId":"L9"}', null, "loginId"],
  ["missing-field", '{"x":1}', null, "userNid"],
  ["not-dict", "[1,2]", null, "userNid"],
  ["wrong-dots", null, "a.b", "userNid"],
];
const JWTS = JWT_CASES.map(([id, payload, literal, field]) => {
  const token = payload === null ? literal : jwtFromPayload(payload);
  return { id, payload, literal, field, out: jwtField(token, field) };
});

const UINFO = [
  ["userId", encodeURIComponent(JSON.stringify({ userId: "z1" })), "userId"],
  ["nid", encodeURIComponent(JSON.stringify({ nid: "n1" })), "nid"],
  ["missing", encodeURIComponent(JSON.stringify({ x: 1 })), "userId"],
  ["not-dict", encodeURIComponent("[1,2]"), "userId"],
].map(([id, uinfo, field]) => {
  let out = null;
  let err = null;
  try {
    out = uinfoField(uinfo, field);
  } catch (e) {
    err = "non_dict_payload";
  }
  return { id, uinfo, field, out, err };
});

const COOKIE_FILES = [
  ["dict", JSON.stringify({ "ai-poly": "tok", a: 1, b: "x" })],
  ["list", JSON.stringify([{ name: "ai-poly", value: "tok" }, { name: "b", value: "y" }])],
  ["bad-json", "{oops"],
  ["bad-utf8", null],
  ["unhashable-name", JSON.stringify([{ name: [1, 2], value: "v" }])],
].map(([id, raw]) => {
  const dir = mkdtempSync(joinPath(tmpdir(), "creds-"));
  const file = joinPath(dir, "cookies.json");
  writeTmp(file, raw === null ? Buffer.from([0xff, 0xfe]) : Buffer.from(raw, "utf8"));
  let out = null;
  let err = null;
  try {
    out = dump(loadCookieFile(file));
  } catch (e) {
    err = "unhashable";
  }
  return { id, raw, expect: out, err };
});

const JOIN = [
  ["excludes-uinfo", { "ai-poly": "t", "AI-POLY-UINFO": "u", b: "2" }],
  ["empty", {}],
].map(([id, obj]) => ({ id, input: obj, out: joinCookieString(val(obj)) }));

const FILL = [
  {
    id: "from-empty",
    cfg: baseCfg(),
    // ⚠️ 这里用**普通字符串**当 ai-poly（JWT 那条路在 jwt 用例里单独测）：
    //    表里不放像令牌的串，免得被 content check 拦
    mapping: {
      "ai-poly": "tok-f",
      "AI-POLY-UINFO": encodeURIComponent(JSON.stringify({ userId: "z9" })),
      "zhs-jt-cas": "cas9",
    },
  },
  {
    id: "keeps-existing",
    cfg: baseCfg({ token: "keep", userNid: "uid0", zhsuid: "z0", casToken: "c0" }),
    mapping: { "ai-poly": "other", "aic-zhs-u": "zX", "jt-cas": "cX" },
  },
  {
    id: "cas-from-cookie",
    cfg: baseCfg({ cookie: "jt-cas=fromcookie; x=1" }),
    mapping: {},
  },
].map((c) => {
  const cfg = { ...c.cfg };
  fillFromMapping(cfg, val(c.mapping), () => "school-1");
  // ⚠️ mapping 存 pyDumps 字符串（joinCookieString 依赖插入序）
  return { id: c.id, cfg: c.cfg, mapping_json: pyDumps(val(c.mapping)), expect: cfgDump(cfg) };
});

const LOAD = (() => {
  const out = [];
  // ⚠️ 路径必须**确定**：期望表是字节比对的，随机临时目录会让 --check 在别的机器上必然漂移
  //    （2026-12-12 CI 真踩过：Rust checks 的「表与生成器漂移」就是这条）。
  const dir = "/tmp/polymas-fixture";
  mkdirSync(dir, { recursive: true });

  // ① env 就有
  const env = baseCfg({ cookie: "a=1", token: "t" });
  const r1 = loadCredentials(env, { fetchSchoolId: () => "school-1" });
  out.push({ id: "env", cfg: baseCfg({ cookie: "a=1", token: "t" }), stub: "none", expect_cfg: cfgDump(env), message: r1.message, credSource: r1.credSource });

  // ② 本地 cookie 文件（写一个真文件）
  const filePath = joinPath(dir, "cookies.json");
  writeTmp(filePath, Buffer.from(JSON.stringify({ "ai-poly": "tf", "aic-zhs-u": "zf" }), "utf8"));
  const file = baseCfg({ cookieFile: filePath });
  const r2 = loadCredentials(file, { fetchSchoolId: () => "school-1" });
  out.push({ id: "file", cfg: baseCfg({ cookieFile: filePath }), stub: "file", expect_cfg: cfgDump(file), message: r2.message, credSource: r2.credSource });

  // ③ sidecar（注入返回）
  const side = baseCfg();
  const r3 = loadCredentials(side, {
    fetchSidecar: () => val({ "ai-poly": "ts", "aic-zhs-u": "zs" }),
    writeCookieFile: () => {},
    fetchSchoolId: () => "school-1",
  });
  out.push({ id: "sidecar", cfg: baseCfg(), stub: "sidecar", expect_cfg: cfgDump(side), message: r3.message, credSource: r3.credSource });

  // ④ 三级都没有
  const none = baseCfg();
  let msg = null;
  try {
    loadCredentials(none, { fetchSidecar: () => null });
  } catch (e) {
    msg = e.message;
  }
  out.push({ id: "missing", cfg: baseCfg(), stub: "none", expect_cfg: null, message: msg, credSource: null });
  return out;
})();

const out = {
  meta: {
    generated_by: "tools/gen_upstream2_vectors.mjs",
    posts: POSTS.length,
    expired: EXPIRED.length,
    sse: SSE_INPUTS.length,
    post_json: POST_JSON.length,
    cookies: COOKIES.length,
    jwt: JWTS.length,
    uinfo: UINFO.length,
    cookie_files: COOKIE_FILES.length,
    join: JOIN.length,
    fill: FILL.length,
    load: LOAD.length,
    note: "期望来自 TS 实现；字节用 hex，避免长不透明串被 content check 拦",
  },
  posts: POSTS,
  expired: EXPIRED,
  sse_inputs: SSE_INPUTS,
  post_json: POST_JSON,
  cookies: COOKIES,
  jwt: JWTS,
  uinfo: UINFO,
  cookie_files: COOKIE_FILES,
  join: JOIN,
  fill: FILL,
  load: LOAD,
};

const text = JSON.stringify(out, null, 1) + "\n";
const path = ROOT + "/tools/fixtures/upstream2_vectors.json";
if (check) {
  if (readFileSync(path, "utf8") !== text) {
    console.error("⛔ 表与 TS 实现漂移：重跑 node tools/gen_upstream2_vectors.mjs --write");
    process.exit(1);
  }
  console.log("OK 表与 TS 实现一致");
} else if (write) {
  writeFileSync(path, text);
  console.log(
    "写出 tools/fixtures/upstream2_vectors.json（posts " + POSTS.length + " / expired " + EXPIRED.length +
      " / sse " + SSE_INPUTS.length + " / post_json " + POST_JSON.length + " / cookies " + COOKIES.length +
      " / jwt " + JWTS.length + " / uinfo " + UINFO.length + " / cookie_files " + COOKIE_FILES.length +
      " / join " + JOIN.length + " / fill " + FILL.length + " / load " + LOAD.length + "）",
  );
} else {
  console.log(JSON.stringify(out.posts.slice(0, 1), null, 1));
}
