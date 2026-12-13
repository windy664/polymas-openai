#!/usr/bin/env node
// tools/gen_gateway_presets_vectors.mjs
//
// gateway/presets 层（223 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import {
  CLIENT_PRESETS, DEFAULT_MODEL_INFO, MODEL_INFO, detectClient, effortListOf,
  enrichModelDict, modelInfoOf, presetOf,
} from "../src/gateway/presets.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_presets_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};

// ── 1) 模型能力表 ──────────────────────────────────────────────────────
const CODES = [
  "", "glm-5.3", "GLM-5.3", "Glm-5.3-Flash", "kg-kimi", "KG-KIMI",
  "deepseek-v4.1-flash", "qwen3.8-max", "kimi-k3.1-pro", "kg-bot",
  "unknown-model", " glm-5.3 ", "kg-kimi ",
];
const modelInfo = CODES.map((code) => ({ code, expect: modelInfoOf(code) }));
const modelTable = MODEL_INFO;
const defaultInfo = DEFAULT_MODEL_INFO;

// ── 2) 客户端预设 ──────────────────────────────────────────────────────
const presets = CLIENT_PRESETS;
const presetOfCases = ["opencode", "kimi-code", "mcode", "anthropic-sdk"].map((id) => ({
  id, expect: presetOf(id),
}));

// ── 3) detectClient ────────────────────────────────────────────────────
const DETECT = [
  { path: "/v1/chat/completions", headers: {} },
  { path: "/v1/chat/completions", headers: { "user-agent": "OpenCode/1.0" } },
  { path: "/v1/chat/completions", headers: { "user-agent": "opencode" } },
  { path: "/v1/chat/completions", headers: { "user-agent": "claude-code/2" } },
  { path: "/v1/chat/completions", headers: { "user-agent": "Anthropic-SDK" } },
  { path: "/v1/messages", headers: {} },
  { path: "/x/v1/messages", headers: {} },
  { path: "/v1/messages/foo", headers: {} },
  { path: "/v1/chat", headers: { "x-stainless-lang": "ts" } },
  { path: "/v1/chat", headers: { "x-stainless-lang": "PYTHON" } },
  { path: "/v1/chat", headers: { "x-stainless-lang": "rust" } },
  { path: "/v1/chat", headers: { "user-agent": "opencode claude-code" } },
  { path: "/v1/chat", headers: { "User-Agent": "opencode" } },
];
const detect = DETECT.map((c) => ({
  path: c.path, headers: text(c.headers), expect: detectClient(c.path, c.headers),
}));

// ── 4) effortListOf ────────────────────────────────────────────────────
const EFFORTS = [
  "", "low", "minimal,low,medium,high,max", " a , b ", "a,,b", "a, ,b",
  "a, b, c", ",", " , ", "  ", 5, null, ["a"], true,
];
const effort = EFFORTS.map((v) => ({ input: text(v), expect: effortListOf(load(v)) }));

// ── 5) enrichModelDict ────────────────────────────────────────────────
const MODELS = [
  {},
  { modelCode: "glm-5.3" },
  { modelCode: "GLM-5.3", reasoningEffort: "low,high" },
  { modelCode: "kg-kimi", reasoningEffort: "" },
  { modelCode: "unknown", reasoningEffort: " , " },
  { modelCode: 5, other: 1 },
  { modelCode: null, reasoningEffort: 7 },
  { a: 1, modelCode: "qwen3.8-max", z: [1, 2], nested: { x: 1 } },
];
const enrich = MODELS.map((m) => ({
  input: text(m),
  expect: pyDumps(enrichModelDict(load(m))),
}));

const doc = {
  codes: modelInfo,
  modelTable,
  defaultInfo,
  presets,
  presetOf: presetOfCases,
  detect,
  effort,
  enrich,
};
const body = JSON.stringify(doc, null, 2) + "\n";
if (doWrite) {
  writeFileSync(OUT, body, "utf8");
  console.log("wrote " + OUT.pathname);
} else if (doCheck) {
  let disk = "";
  try {
    disk = readFileSync(OUT, "utf8");
  } catch (e) {
    console.error("missing " + OUT.pathname);
    process.exit(1);
  }
  if (disk !== body) {
    console.error("gateway_presets 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: codes=" + modelInfo.length + " modelTable=" + Object.keys(modelTable).length +
  " presets=" + presets.length + " presetOf=" + presetOfCases.length +
  " detect=" + detect.length + " effort=" + effort.length + " enrich=" + enrich.length,
);
