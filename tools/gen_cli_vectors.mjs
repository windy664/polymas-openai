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

const doc = {
  runOne: runOneCases,
  parse: { text: "行1\r\n行2\r行3", expect: parseExpect },
  upstream: { env: ENV, cases: upstreamCases },
  envFacts: envFactsCases,
  tokens: tokenCases,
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
  " envFacts=" + envFactsCases.length + " tokens=" + tokenCases.length);
