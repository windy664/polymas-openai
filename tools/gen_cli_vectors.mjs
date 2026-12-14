#!/usr/bin/env node
// tools/gen_cli_vectors.mjs
//
// cli.ts（2,110 行）**第一刀**（纯助手 + 4 个子命令）的期望表。
// ⚠️ cli.ts 的助手是私有函数 ⇒ 这里通过**真跑 CLI**（--batch / --parse /
//    --env-facts / --upstream-batch）产出期望，不是复刻实现。
import { execFileSync } from "node:child_process";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/cli_vectors.json", import.meta.url);
const BASE = "/tmp/opencode/cli-vec";
const text = (o) => JSON.stringify(o);
const load = (o) => pyLoads(text(o)).value;
const dumpsObj = (o) => pyDumps(load(o));

function runCliEnv(args, env) {
  // 显式环境（不继承宿主机 POLYMAS_*）
  return execFileSync("node", ["src/cli.ts", ...args], {
    cwd: new URL("..", import.meta.url).pathname,
    env: { PATH: process.env.PATH ?? "/usr/bin:/bin", ...env },
    encoding: "utf8",
  });
}

function runCliClean(args) {
  // ⚠️ 期望表不许依赖宿主机环境：只留 PATH（node 需要），其它 POLYMAS_* 一律不传
  return execFileSync("node", ["src/cli.ts", ...args], {
    cwd: new URL("..", import.meta.url).pathname,
    env: { PATH: process.env.PATH ?? "/usr/bin:/bin" },
    encoding: "utf8",
  });
}

function runCli(args, env = {}) {
  return execFileSync("node", ["src/cli.ts", ...args], {
    cwd: new URL("..", import.meta.url).pathname,
    env: { ...process.env, ...env },
    encoding: "utf8",
  });
}

rmSync(BASE, { recursive: true, force: true });
mkdirSync(BASE, { recursive: true });

// ── runOne（--batch / --parse）──────────────────────────────────────
const ONE_CASES = [
  { id: "plain", text: "普通回答", allowed: ["read"] },
  { id: "tag", text: '<tool name="read">\nx\n</tool>', allowed: ["read"] },
  { id: "disallowed", text: '<tool name="rm">\nx\n</tool>', allowed: ["read"] },
  { id: "truncated", text: '<tool name="read">\nx', allowed: ["read"] },
  { id: "json_draft", text: '{"action":"tool_call","name":"read"}', allowed: ["read"] },
  { id: "crlf", text: "a\r\nb\rc", allowed: ["read"] },
];
const idx = {
  allowed: ["read"],
  items: [
    ...ONE_CASES.map((c) => ({ id: c.id, file: c.id + ".txt" })),
    { id: "nofile", file: null },
  ],
};
for (const c of ONE_CASES) writeFileSync(join(BASE, c.id + ".txt"), c.text);
writeFileSync(join(BASE, "index.json"), JSON.stringify(idx));
const batchOut = JSON.parse(runCli(["--batch", join(BASE, "index.json")]));
const runOneCases = ONE_CASES.map((c) => ({
  id: c.id, text: c.text, allowed: ["read"],
  expect: dumpsObj(batchOut[c.id]),
}));
// --parse：默认白名单 + 通用换行
writeFileSync(join(BASE, "parse.txt"), "行1\r\n行2\r行3");
const parseExpect = dumpsObj(JSON.parse(runCli(["--parse", join(BASE, "parse.txt")])));

// ── requestShape（--upstream-batch）─────────────────────────────────
const ENV = {
  POLYMAS_COOKIE: "ck", POLYMAS_TOKEN: "tk", POLYMAS_USER_NID: "u1",
  POLYMAS_TIMEOUT: "30", POLYMAS_TIMEOUT_LONG: "60", POLYMAS_TIMEOUT_LONG_CHARS: "60000",
  POLYMAS_ZHSUID: "z", POLYMAS_MODEL: "polymas",
  UPSTREAM_SYNTH_APP_CODE: "app", UPSTREAM_SYNTH_MODEL: "m",
  UPSTREAM_SYNTH_CLEAN_TIME: "", UPSTREAM_SYNTH_NOW: "1700000000",
  UPSTREAM_SYNTH_RAND_FULL: "0001234567890123456789012",
};
const WANTS = [["你好"], ["换行\n与\"引号\""], ["x".repeat(50)], [123]];
const upIdx = { items: WANTS.map((_, i) => ({ id: "w" + i, file: "w" + i + ".json" })) };
for (let i = 0; i < WANTS.length; i++) {
  writeFileSync(join(BASE, "w" + i + ".json"), JSON.stringify({ want: WANTS[i][0] }));
}
writeFileSync(join(BASE, "up.json"), JSON.stringify(upIdx));
const upOut = JSON.parse(runCli(["--upstream-batch", join(BASE, "up.json")], ENV));
const upstreamCases = WANTS.map((w, i) => ({
  id: "w" + i, want: w[0], expect: dumpsObj(upOut["w" + i]),
}));

// ── env-facts（--env-facts）────────────────────────────────────────
const FACT_CASES = [
  { id: "empty", facts: {}, extra: "" },
  { id: "basic", facts: { "Working directory": "/w", Platform: "linux" }, extra: "" },
  { id: "extra", facts: { "Working directory": "/w" }, extra: "额外" },
  { id: "tmp", facts: { "Prefer /tmp": "1", Model: "x" }, extra: "" },
  { id: "order", facts: { "Prefer /tmp": "1", "Prefer /a": "2" }, extra: "" },
  { id: "primary", facts: { "Primary working directory": "/p" }, extra: "" },
];
writeFileSync(join(BASE, "facts.json"), pyDumps(load({ cases: FACT_CASES })));
const factsOut = JSON.parse(runCli(["--env-facts", join(BASE, "facts.json")]));
const envFactsCases = FACT_CASES.map((c) => ({
  id: c.id, facts: c.facts, extra: c.extra, expect: dumpsObj(factsOut[c.id]),
}));

// ── tokens（--tokens-cases）───────────────────────────────────────
const TOKEN_CASES = [
  { id: "null", kind: "estimate", text: null },
  { id: "empty", kind: "estimate", text: "" },
  { id: "abcd", kind: "estimate", text: "abcd" },
  { id: "emoji3", kind: "estimate", text: "😀😀😀" },
  { id: "six", kind: "estimate", text: "abcdef" },
  { id: "two", kind: "estimate", text: "ab" },
  { id: "of", kind: "estimate_of", parts: [null, "", "abcd", "abcdef"] },
  { id: "of_missing", kind: "estimate_of" },
  { id: "usage", kind: "usage_for", prompt: "abcdef", completion: "ab" },
  { id: "usage_null", kind: "usage_for", prompt: null, completion: null },
  { id: "bad", kind: "nope" },
];
writeFileSync(join(BASE, "tokens.json"), JSON.stringify({ cases: TOKEN_CASES }));
const tokensOut = JSON.parse(runCli(["--tokens-cases", join(BASE, "tokens.json")]));
const tokenCases = TOKEN_CASES.map((c) => ({
  id: c.id, case: c, expect: dumpsObj(tokensOut[c.id]),
}));

// ── frames（--frames-cases）───────────────────────────────────────
const FRAME_CASES = [
  { id: "chunk", kind: "chunk", piece: "你好" },
  { id: "chunk_r", kind: "chunk", piece: "think", reasoning: true },
  { id: "done", kind: "done" },
  { id: "finish_stop", kind: "finish", reason: "stop" },
  { id: "finish_len", kind: "finish", reason: "length" },
  {
    id: "usage",
    kind: "usage",
    value_json: '{"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}',
  },
  { id: "usage_bad", kind: "usage", value_json: "nope" },
  { id: "tool_full", kind: "tool_call", index: 0, call_id: "c1", name: "read", arguments: '{"path": "a"}' },
  { id: "tool_bare", kind: "tool_call", index: 2 },
  { id: "stream_short", kind: "stream", answer: "abc" },
  { id: "stream_long", kind: "stream", answer: "x".repeat(90) },
  { id: "stream_empty", kind: "stream", answer: "" },
  { id: "stream_gen", kind: "stream", gen: { kind: "repeat", unit: "ab", count: 25 } },
  { id: "stream_gen_lines", kind: "stream", gen: { kind: "lines", line: "行", newline: "\n", count: 3 } },
  { id: "gen_bad", kind: "stream", gen: { kind: "nope" } },
  { id: "dump", kind: "dump", value_json: '{"b": [1, 2.5, "中"], "a": null}' },
  { id: "encode", kind: "encode", text: "中\n😀" },
  { id: "hb_direct", kind: "heartbeat", items: ["a", "b"], interval: 0 },
  { id: "hb_hb", kind: "heartbeat", items: ["a", "b"], interval: 2, empties_before: [4, 4], poll: 0.5, t0: 1000 },
  { id: "hb_raise", kind: "heartbeat", items: ["a", "b"], interval: 2, raise_at: 1, raise_msg: "炸了" },
  { id: "hb_off", kind: "heartbeat", items: ["a"], interval: 5, empties_before: [10], on_heartbeat: false },
  { id: "hb_direct_raise", kind: "heartbeat", items: ["a", "b"], interval: 0, raise_at: 0 },
  { id: "bad_kind", kind: "nope" },
];
writeFileSync(join(BASE, "frames.json"), JSON.stringify({ now: 1700000000, cases: FRAME_CASES }));
const framesOut = JSON.parse(runCli(["--frames-cases", join(BASE, "frames.json")]));
const frameCases = FRAME_CASES.map((c) => ({
  id: c.id, case: c, expect: dumpsObj(framesOut[c.id]),
}));

// ── http（--http-cases）───────────────────────────────────────────
const HTTP_FX = {
  api_key: "k1",
  models: [{ id: "glm-5.3" }, { id: "qwen3.7-max" }],
  freshness: { fresh: true, started_at_iso: "S", source_newest_iso: "N", stale_files: ["a.rs", "b.rs"] },
  env_report: { runtime: "stub", port: 8403 },
  cases: [
    {
      id: "health",
      method: "GET",
      path: "/health",
      env: {
        POLYMAS_AGENT_LANE_MODEL: "1",
        POLYMAS_CLEAN_TIME: "agent",
        POLYMAS_IDLE_RESET_MINUTES: "7",
        POLYMAS_KIMI_NATIVE_HISTORY: "1",
        POLYMAS_BROKEN_RETRY: "1",
        POLYMAS_PROTO_REPAIR: "1",
      },
    },
    { id: "models_ok", method: "GET", path: "/v1/models", headers: { Authorization: "Bearer k1" } },
    { id: "models_unauth", method: "GET", path: "/v1/models" },
    {
      id: "models_throw",
      method: "GET",
      path: "/v1/models",
      headers: { Authorization: "Bearer k1" },
      throw_models: true,
      throw_models_msg: "boom-models",
    },
    { id: "get_404", method: "GET", path: "/nope?x=1" },
    { id: "env_report", method: "GET", path: "/polymas/env" },
    { id: "env_throw", method: "GET", path: "/polymas/env", throw_env: true, throw_env_msg: "env boom" },
    { id: "post_wrong_path", method: "POST", path: "/x", body: "{}" },
    { id: "post_unauth", method: "POST", path: "/v1/chat/completions", body: "{}" },
    {
      id: "post_bad_cl",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": "abc" },
      body: "{}",
    },
    {
      id: "post_tools_bad",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": String(Buffer.byteLength('{"tools": 1, "stream": true}')) },
      body: '{"tools": 1, "stream": true}',
    },
    {
      id: "post_bad_json",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": "1" },
      body: "{",
    },
    {
      id: "post_ok",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": String(Buffer.byteLength('{"model": "m", "stream": 1}')) },
      body: '{"model": "m", "stream": 1}',
    },
    {
      id: "post_body_hex",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1" },
      body_hex: Buffer.from('{"model": "m"}').toString("hex"),
    },
    {
      id: "post_hex_bad",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": "1" },
      body_hex: Buffer.from("{").toString("hex"),
    },
    {
      id: "post_cl_short",
      method: "POST",
      path: "/v1/chat/completions",
      headers: { Authorization: "Bearer k1", "Content-Length": "2" },
      body: '{"model": "m"}',
    },
  ],
};
writeFileSync(join(BASE, "http.json"), JSON.stringify(HTTP_FX));
const httpOut = JSON.parse(runCli(["--http-cases", join(BASE, "http.json")]));
const httpCases = HTTP_FX.cases.map((c) => ({ id: c.id, expect: dumpsObj(httpOut[c.id]) }));

// ── reasoning（--reasoning-cases）──────────────────────────────────
const REASONING_CASES = [
  { id: "strip_plain", kind: "strip", text: "abc" },
  { id: "strip_draft", kind: "strip", text: 'alpha <tool name="read">\n{"path": "a"}\n</tool> omega' },
  { id: "strip_unclosed", kind: "strip", text: 'alpha <tool name="read"> 半截' },
  { id: "sanitize_plain", kind: "sanitize", text: "abc" },
  { id: "sanitize_info", kind: "sanitize", text: "abcdefgh", cap: 3, want_info: true },
  { id: "sanitize_null_cap", kind: "sanitize", text: "abcdefgh", cap: null },
  { id: "gate_basic", kind: "gate", chunks: ["ab", "cd"] },
  { id: "gate_draft", kind: "gate", chunks: ['a<tool na', 'me="read">x</tool>b'] },
  { id: "gate_cut", kind: "gate", cap: 2, chunks: ["abcdefgh"] },
  { id: "gate_total", kind: "gate", chunks: ["ab", "cd"], total: 100 },
  {
    id: "tool_calls",
    kind: "tool_calls",
    calls: [
      ["read", '{"path": "a"}'],
      ["shell", "ls"],
    ],
    stamp: "S",
  },
];
writeFileSync(join(BASE, "reasoning.json"), JSON.stringify({ cases: REASONING_CASES }));
const reasoningOut = JSON.parse(runCli(["--reasoning-cases", join(BASE, "reasoning.json")]));
const reasoningCases = REASONING_CASES.map((c) => ({
  id: c.id, case: c, expect: dumpsObj(reasoningOut[c.id]),
}));

// ── prompt-batch ────────────────────────────────────────────────────
mkdirSync(join(BASE, "prompts"), { recursive: true });
const PROMPT_RECS = [
  { id: "simple", rec: { messages: [{ role: "user", content: "你好" }] } },
  {
    id: "plain_compact",
    rec: {
      compact_lite: true,
      messages: [{ role: "user", content: "你好" }],
      tools: [{ type: "function", function: { name: "read", description: "读取", parameters: { type: "object" } } }],
    },
  },
  {
    id: "forward_sys",
    rec: {
      forward_system: true,
      messages: [
        { role: "system", content: "SYS" },
        { role: "user", content: "问" },
      ],
    },
  },
  {
    id: "with_tools",
    rec: {
      messages: [{ role: "user", content: "读文件" }],
      tools: [
        {
          type: "function",
          function: {
            name: "read",
            description: "读取",
            parameters: {
              type: "object",
              properties: { path: { type: "string" } },
              required: ["path"],
            },
          },
        },
      ],
    },
  },
  {
    id: "multi_user",
    rec: {
      messages: [
        { role: "user", content: "第一个" },
        { role: "assistant", content: "答" },
        { role: "user", content: "最新问题" },
      ],
    },
  },
  {
    id: "tool_trace",
    rec: {
      messages: [
        { role: "user", content: "q" },
        {
          role: "assistant",
          content: "",
          tool_calls: [
            { id: "c1", type: "function", function: { name: "read", arguments: '{"path": "a"}' } },
          ],
        },
        { role: "tool", tool_call_id: "c1", content: "结果" },
        { role: "user", content: "继续" },
      ],
    },
  },
];
const promptItems = PROMPT_RECS.map(({ id }) => ({ id, file: id + ".json" }));
for (const { id, rec } of PROMPT_RECS) {
  writeFileSync(join(BASE, "prompts", id + ".json"), JSON.stringify(rec));
}
const promptIndex = JSON.stringify({ items: promptItems });
writeFileSync(join(BASE, "prompts", "index.json"), promptIndex);
// ⚠️ 用干净环境跑：期望值不能跟着开发机的 POLYMAS_* 漂
const promptOut = JSON.parse(runCliClean(["--prompt-batch", join(BASE, "prompts", "index.json")]));
const promptCases = PROMPT_RECS.map(({ id, rec }) => ({
  id, rec_json: JSON.stringify(rec), expect: dumpsObj(promptOut[id]),
}));


// ── upstream（--upstream-cases）────────────────────────────────────
const UP_TMP = BASE;
const hexUtf8 = (s) => Buffer.from(s, "utf8").toString("hex");
// ⚠️ 不提交 JWT 形状的串（Content check 隐私闸门会拦）：成功路径只在本地验，
//    提交的 fixture 只保留「非 JWT / 坏 b64」这些失败形态（与 upstream_synth_cases 的
//    <REDACTED> 约定一致）。
const UINFO = encodeURIComponent(JSON.stringify({ userId: "u77", nickName: "小明" }));

const UP_BASE_ENV = {
  POLYMAS_COOKIE: "ck=1; aic-zhs-u=U",
  POLYMAS_TOKEN: "tk",
  POLYMAS_USER_NID: "u1",
  POLYMAS_ZHSUID: "z",
  POLYMAS_CAS_TOKEN: "cas",
  POLYMAS_SCHOOL_ID: "s1",
  POLYMAS_TIMEOUT: "30",
  POLYMAS_TIMEOUT_LONG: "60",
  POLYMAS_TIMEOUT_LONG_CHARS: "100",
  POLYMAS_COOKIE_FILE: join(UP_TMP, "up-file", "cookies.json"),
  POLYMAS_SIDECAR_SSH: "ssh-x",
  POLYMAS_SIDECAR_CONTAINER: "ctr-x",
};
const UP_UNSET_ENV = { ...UP_BASE_ENV };
delete UP_UNSET_ENV.POLYMAS_COOKIE;
delete UP_UNSET_ENV.POLYMAS_TOKEN;
delete UP_UNSET_ENV.POLYMAS_ZHSUID;
delete UP_UNSET_ENV.POLYMAS_USER_NID;
delete UP_UNSET_ENV.POLYMAS_CAS_TOKEN;
delete UP_UNSET_ENV.POLYMAS_SCHOOL_ID;

const UP_ENV_CASES = [
  { id: "body", kind: "body", app_code: "app", question: "你好", now: 1700000000, rand_full: "0001234567890123456789012" },
  { id: "body_timeout", kind: "body", app_code: "app", question: "q", now: 1700000000, rand_full: "1", timeout: 0 },
  {
    id: "sse_ok",
    kind: "sse",
    chunks_hex: ["6576656e743a414e535745520a646174613a7b2274657874223a226869227d0a0a"],
  },
  {
    id: "sse_reasoning",
    kind: "sse",
    chunks_hex: [
      "6576656e743a524541534f4e494e470a646174613a7b2274657874223a227468696e6b227d0a0a",
      "6576656e743a4f55545f434f4d504c4554450a646174613a7b2274657874223a2266756c6c227d0a0a",
    ],
  },
  {
    id: "sse_bad",
    kind: "sse",
    chunks_hex: ["6576656e743a414e535745520a646174613a5b312c325d0a0a"],
  },
  {
    id: "chat_once",
    kind: "chat_once",
    chunks_hex: [
      "6576656e743a414e535745520a646174613a7b2274657874223a2261227d0a0a",
      "6576656e743a524541534f4e494e470a646174613a7b2274657874223a227468696e6b227d0a0a",
      "6576656e743a414e535745520a646174613a7b2274657874223a2262227d0a0a",
      "6576656e743a4f55545f434f4d504c4554450a646174613a7b2274657874223a2266756c6c227d0a0a",
    ],
  },
  {
    id: "chat_once_bad",
    kind: "chat_once",
    chunks_hex: [
      "6576656e743a414e535745520a646174613a7b2274657874223a2261227d0a0a",
      "6576656e743a414e535745520a646174613a5b315d0a0a",
    ],
  },
  { id: "decode", kind: "decode", bytes_hex: "ff41e4b8ad" },
  { id: "splitlines", kind: "splitlines", text: "a\nb\r\nc\rd" },
  { id: "unquote", kind: "unquote", text: "%E4%B8%AD%20a+b%ZZ" },
  { id: "sysprompt", kind: "sysprompt" },
  { id: "timeout", kind: "timeout", prompt_chars: [0, 99, 100, 1000] },
  { id: "cookie_file_dict", kind: "cookie_file", cookie_file: "cf_dict.json" },
  { id: "cookie_file_missing", kind: "cookie_file", cookie_file: "cf_missing.json" },
  { id: "cookie_value", kind: "cookie_value", cookie: "a=1; b=2", name: "b" },
  { id: "jwt_field", kind: "jwt_field", token: "nope", field: "userNid" },
  { id: "jwt_bad", kind: "jwt_field", token: "h.!!!.s", field: "userNid" },
  { id: "jwt_three", kind: "jwt_field", token: "a.b.c.d", field: "userNid" },
  { id: "uinfo_ok", kind: "uinfo_field", uinfo: UINFO, field: "nickName" },
  { id: "uinfo_non_dict", kind: "uinfo_field", uinfo: encodeURIComponent("[1]"), field: "x" },
  { id: "auth_yes", kind: "auth_expired", obj_json: '{"code": 401}' },
  { id: "auth_no", kind: "auth_expired", obj_json: '{"code": 200, "msg": "ok"}' },
  { id: "auth_msg", kind: "auth_expired", obj_json: '{"code": 200, "msg": "token已失效"}' },
  { id: "auth_bad", kind: "auth_expired", obj_json: "not json" },
  { id: "jos_json", kind: "json_or_sse", raw: '{"a": 1}' },
  { id: "jos_sse", kind: "json_or_sse", raw: 'data: {"b": 2}\n\n' },
  { id: "jos_none", kind: "json_or_sse", raw: null },
  {
    id: "post_ok",
    kind: "post_json",
    body_json: '{"x": 1}',
    path: "/p",
    responses: [{ status: 200, raw_hex: hexUtf8('{"ok": true}') }],
  },
  {
    id: "post_retry",
    kind: "post_json",
    body_json: '{"x": 1}',
    path: "/p",
    refresh: true,
    responses: [
      { status: 401, raw_hex: hexUtf8('{"code": 401, "msg": "未登录"}') },
      { status: 200, raw_hex: hexUtf8('{"ok": 2}') },
    ],
  },
  { id: "post_bad_body", kind: "post_json", body_json: "[]", path: "/p" },
  { id: "creds_env", kind: "creds" },
];

const UP_FILE_CASES = [{ id: "creds_file", kind: "creds", cookie_file: "up-file/cookies.json" }];
const UP_SIDE_CASES = [
  {
    id: "creds_sidecar",
    kind: "creds",
    cookie_file: "up-side/cookies.json",
    sidecar: { "ai-poly": "h.p.s", "AI-POLY-UINFO": UINFO, zhsuid: "ZS" },
  },
  { id: "creds_fail", kind: "creds", cookie_file: "up-side/cookies.json" },
];

mkdirSync(join(UP_TMP, "up-file"), { recursive: true });
mkdirSync(join(UP_TMP, "up-side"), { recursive: true });
const UP_ENV_FILES = { "cf_dict.json": '{"ai-poly": "x", "n": 1, "ok": "y"}' };
const UP_FILE_FILES = { "up-file/cookies.json": '{"ai-poly": "file-token", "zhsuid": "Z1", "_jwt": "tk1"}' };

function upGroup(name, env, cases, files) {
  for (const [rel, text] of Object.entries(files ?? {})) {
    mkdirSync(join(UP_TMP, dirnameName(rel)), { recursive: true });
    writeFileSync(join(UP_TMP, rel), text);
  }
  const path = join(UP_TMP, `${name}.json`);
  writeFileSync(path, JSON.stringify({ cases }));
  const out = JSON.parse(
    runCliEnv(["--upstream-cases", path], { ...env, UPSTREAM_SYNTH_TMP: UP_TMP }),
  );
  return {
    name,
    env,
    tmp: UP_TMP,
    files: files ?? {},
    cases: cases.map((c) => ({ id: c.id, case: c, expect: dumpsObj(out[c.id]) })),
  };
}

function dirnameName(rel) {
  const i = rel.lastIndexOf("/");
  return i < 0 ? "." : rel.slice(0, i);
}

const withCookieFile = (env, rel) => ({ ...env, POLYMAS_COOKIE_FILE: join(UP_TMP, rel) });

const upstreamGroups = [
  upGroup("up-env", withCookieFile(UP_BASE_ENV, "up-env/cookies.json"), UP_ENV_CASES, UP_ENV_FILES),
  upGroup("up-file", withCookieFile(UP_UNSET_ENV, "up-file/cookies.json"), UP_FILE_CASES, UP_FILE_FILES),
  upGroup("up-side", withCookieFile(UP_UNSET_ENV, "up-side/cookies.json"), UP_SIDE_CASES, {}),
];

// ── chat（--chat-cases，复用既有 chat_cases.json）────────────────────
// ⚠️ TZ=UTC：nowStamp 用本地时区 ⇒ 判据侧固定 stamp_with_offset(now, 0)
const chatOut = JSON.parse(
  runCliEnv(["--chat-cases", "tools/fixtures/chat_cases.json"], { TZ: "UTC" }),
);
const chatExpect = Object.fromEntries(
  Object.entries(chatOut).map(([k, v]) => [k, dumpsObj(v)]),
);

// ── stream（--stream-cases，复用既有 stream_cases.json）──────────────
// ⚠️ Rust 同步传输没有「sink 写异常」与「中途抛」这两条路径；心跳包装也只留直通
//    ⇒ 这三类用例显式跳过（判据里断言跳过数量，不许静默）。
const streamFixture = JSON.parse(
  readFileSync(new URL("../tools/fixtures/stream_cases.json", import.meta.url), "utf8"),
);
const streamOut = JSON.parse(
  runCliEnv(["--stream-cases", "tools/fixtures/stream_cases.json"], { TZ: "UTC" }),
);
const hbInt = (c) => {
  const raw = (c.env || {}).POLYMAS_HEARTBEAT ?? "";
  const n = parseInt(String(raw).trim(), 10);
  return Number.isFinite(n) ? n : 0;
};
const streamSkip = streamFixture.cases
  .filter(
    (c) =>
      c.break_at_write ||
      (c.ask_stream_raise_at !== undefined &&
        c.ask_stream_raise_at !== null &&
        c.ask_stream_raise_at > 0) ||
      (hbInt(c) > 0 && (c.heartbeats_after || []).length > 0),
  )
  .map((c) => c.id);
const streamExpect = Object.fromEntries(
  Object.entries(streamOut).map(([k, v]) => [k, dumpsObj(v)]),
);

// ── select（--select-cases，输出是 dumpAscii 文本）────────────────────
const selectText = runCliEnv(
  ["--select-cases", "tools/fixtures/select_cases.json"],
  {},
).trimEnd();

// ── speed（--speed-cases，输出是 pyDump 文本：含 NaN/Infinity）────────
const SPEED_TMP = `${BASE}/speed`;
const speedText = runCliEnv(
  ["--speed-cases", "tools/fixtures/speed_cases.json"],
  { SPEED_DIFF_TMP: SPEED_TMP },
).trimEnd();

// ── log（--log-cases，真文件系统 + TZ=UTC）────────────────────────────
const LOG_TMP = `${BASE}/log`;
const logOut = JSON.parse(
  runCliEnv(["--log-cases", "tools/fixtures/log_cases.json"], {
    TZ: "UTC",
    LOG_DIFF_TMP: LOG_TMP,
  }),
);
const logExpect = Object.fromEntries(
  Object.entries(logOut).map(([k, v]) => [k, dumpsObj(v)]),
);

// ── runtime（--runtime-cases，输出 dumpAscii 文本；真 tmp）───────────
const RT_TMP = `${BASE}/runtime`;
const runtimeText = runCliEnv(
  ["--runtime-cases", "tools/fixtures/runtime_cases.json"],
  { RUNTIME_DIFF_TMP: RT_TMP },
).trimEnd();
// ⚠️ 输出里有裸 NaN ⇒ 不能 JSON.parse；判据按整段文本比，跳过用例在两边各删掉该成员。
//    孤立代理项：TS 的 encodeUtf8Strict 抛 ⇒ 什么都不写；Rust String 装不下 \ud800
//    （pyLoads 已替换成 U+FFFD）⇒ 这条路径在 Rust 侧不可表达，显式跳过。
const runtimeSkip = ["tr_lone_surrogate"];

// ── catalog（--catalog-cases，输出 dumpAscii 文本；VFS + $TMP）────────
const CAT_TMP = `${BASE}/catalog`;
const catalogText = runCliEnv(
  ["--catalog-cases", "tools/fixtures/catalog_cases.json"],
  { CATALOG_DIFF_TMP: CAT_TMP },
).trimEnd();
// ⚠️ 3 个用例用 $uN 拼孤立代理项：Rust String 装不下 ⇒ 显式跳过（两边各删该成员）。
const catalogSkip = ["gb_code_multi", "strip_units", "csk_units"];

const doc = {
  runOne: runOneCases,
  parse: { text: "行1\r\n行2\r行3", expect: parseExpect },
  upstream: { env: ENV, cases: upstreamCases },
  envFacts: envFactsCases,
  tokens: tokenCases,
  frames: { now: 1700000000, cases: frameCases },
  http: { fixture_json: JSON.stringify(HTTP_FX), cases: httpCases },
  reasoning: reasoningCases,
  prompt: { index_json: promptIndex, cases: promptCases },
  upstreamGroups: upstreamGroups,
  chat: { fixture: "tools/fixtures/chat_cases.json", expect: chatExpect },
  stream: {
    fixture: "tools/fixtures/stream_cases.json",
    expect: streamExpect,
    skip: streamSkip,
  },
  select: { fixture: "tools/fixtures/select_cases.json", text: selectText },
  speed: {
    fixture: "tools/fixtures/speed_cases.json",
    tmp: SPEED_TMP,
    text: speedText,
  },
  log: { fixture: "tools/fixtures/log_cases.json", tmp: LOG_TMP, expect: logExpect },
  runtime: {
    fixture: "tools/fixtures/runtime_cases.json",
    tmp: RT_TMP,
    text: runtimeText,
    skip: runtimeSkip,
  },
  catalog: {
    fixture: "tools/fixtures/catalog_cases.json",
    tmp: CAT_TMP,
    text: catalogText,
    skip: catalogSkip,
  },
};
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) { writeFileSync(OUT, body, "utf8"); console.log("wrote " + OUT.pathname); }
else if (doCheck) {
  let disk = "";
  try { disk = readFileSync(OUT, "utf8"); } catch { console.error("missing " + OUT.pathname); process.exit(1); }
  if (disk !== body) { console.error("cli 期望表与 TS 实现不一致（改实现或重跑 --write）"); process.exit(1); }
  console.log("ok " + OUT.pathname);
} else console.log(body);
console.error("runOne=" + runOneCases.length + " upstream=" + upstreamCases.length +
  " envFacts=" + envFactsCases.length + " tokens=" + tokenCases.length +
  " frames=" + frameCases.length + " http=" + httpCases.length +
  " reasoning=" + reasoningCases.length + " prompt=" + promptCases.length +
  " upstream=" + upstreamGroups.reduce((a, g) => a + g.cases.length, 0) +
  " chat=" + Object.keys(chatExpect).length +
  " stream=" + Object.keys(streamExpect).length + "(skip " + streamSkip.length + ")" +
  " select=" + selectText.length + "B" +
  " speed=" + speedText.length + "B" +
  " log=" + Object.keys(logExpect).length +
  " runtime=" + runtimeText.length + "B(skip " + runtimeSkip.length + ")" +
  " catalog=" + catalogText.length + "B(skip " + catalogSkip.length + ")");
