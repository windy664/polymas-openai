#!/usr/bin/env node
// tools/gen_gateway_runtime_vectors.mjs
//
// gateway/runtime 层（426 行）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as r from "../src/gateway/runtime.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_runtime_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const res = pyLoads(text(o));
  if (!res.ok) throw new Error("bad json: " + text(o));
  return res.value;
};
const errOf = (e) => ({
  ok: false, expect: null,
  pyName: e && e.pyName ? e.pyName : "?",
  message: String(e && e.message ? e.message : e),
});
const dumps = (v) => pyDumps(load(v));

// ── 1) pyTypeName / pyLenOf / pyIntOf / pyGeInt ───────────────────────
const VALUES = [null, true, false, 0, 1, -2, 1.5, "", "x", "😀😀", [], [1], {}, { a: 1 }];
const typeName = VALUES.map((v) => ({ input: text(v), expect: r.pyTypeName(load(v)) }));
const lenOf = VALUES.map((v) => {
  try { return { input: text(v), ok: true, expect: r.pyLenOf(load(v)) }; }
  catch (e) { return { input: text(v), ...errOf(e) }; }
});

const INT_INPUTS = [null, true, false, 0, 7, -3, 1.9, -1.9, "", " 12 ", "+3", "-0",
  "1_2", "_1", "1_", "1__2", "x", "１", "1e2", [], {}];
const intOf = INT_INPUTS.map((v) => {
  try { return { input: text(v), ok: true, expect: r.pyIntOf(load(v)) }; }
  catch (e) { return { input: text(v), ...errOf(e) }; }
});
// PyNum 的 NaN / Infinity（JSON 里没有，直接构造）
{
  const { PyNum } = await import("../src/protocol/pyjson.ts");
  for (const [label, num] of [["NaN", new PyNum("NaN")], ["Infinity", new PyNum("Infinity")],
    ["-Infinity", new PyNum("-Infinity")], ["float_int", new PyNum("3.0")]]) {
    try { intOf.push({ input: label, ok: true, expect: r.pyIntOf(num) }); }
    catch (e) { intOf.push({ input: label, ...errOf(e) }); }
  }
}

const GE_CASES = [[3, 3], [3, 4], [3, true], [0, true], [0, false], [3, 2.5], [3, "3"], [3, null], [3, []]];
const geInt = GE_CASES.map(([n, b]) => {
  try { return { n, input: text(b), ok: true, expect: r.pyGeInt(n, load(b)) }; }
  catch (e) { return { n, input: text(b), ...errOf(e) }; }
});

// ── 2) gatewayTimeoutFor / longCtx / cfgTimeoutFor / traceMaxBytes ────
const TIMEOUT_CASES = [
  { label: "正常 int", ret: 30 },
  { label: "字符串数字", ret: "7" },
  { label: "float 截断", ret: 7.9 },
  { label: "None", ret: null, isNull: true },
  { label: "抛异常", throwIt: true },
  { label: "bool", ret: true },
];
function cfgOf(c) {
  return {
    timeoutFor(_x) {
      if (c.throwIt) throw new Error("boom");
      return load(c.isNull ? null : c.ret);
    },
    timeoutLongChars: load(c.longChars === undefined ? 5 : c.longChars),
  };
}
const gatewayTimeoutFor = TIMEOUT_CASES.map((c) => ({
  label: c.label,
  expect: pyDumps(r.gatewayTimeoutFor(cfgOf(c), load("abc"))),
}));
const LONG_CASES = [
  { longChars: 5, q: "abc" }, { longChars: 5, q: "abcde" }, { longChars: 5, q: "abcdef" },
  { longChars: 5, q: "" }, { longChars: 5, q: "😀😀😀😀😀" }, { longChars: 5, q: 5 },
  { longChars: "5", q: "abcdef" }, { longChars: "x", q: "abcdef" },
];
const longCtx = LONG_CASES.map((c) => ({
  longChars: c.longChars, q: text(c.q),
  expect: r.longCtx(cfgOf({ longChars: c.longChars }), load(c.q)),
}));

const CFG_CASES = [
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: "abcd" },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: "abcde" },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: "5", q: "abcdef" },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: "x", q: "abcdef" },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: null, isNull: true },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: "abc", isNull: true },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: "abc" },
  { timeout: 30, timeoutLong: 60, timeoutLongChars: 5, q: 5 },
];
const cfgTimeoutFor = CFG_CASES.map((c) => {
  const cfg = { timeout: load(c.timeout), timeoutLong: load(c.timeoutLong),
    timeoutLongChars: load(c.timeoutLongChars) };
  try {
    return { cfg: { timeout: c.timeout, timeoutLong: c.timeoutLong, timeoutLongChars: c.timeoutLongChars },
      q: c.isNull ? "null" : text(c.q), ok: true,
      expect: pyDumps(r.cfgTimeoutFor(cfg, load(c.isNull ? null : c.q))) };
  } catch (e) {
    return { cfg: c, q: text(c.q), ...errOf(e) };
  }
});
const traceMaxBytes = [null, "", "1024", "0", "x", " 2048 "].map((s) => {
  try { return { input: s, ok: true, expect: r.traceMaxBytes(s) }; }
  catch (e) { return { input: s, ...errOf(e) }; }
});

// ── 3) 熔断 ──────────────────────────────────────────────────────────
const BSTEP = [
  { op: "open", now: 0 },
  { op: "fail", now: 1, timeout: false, soft: false },
  { op: "fail", now: 2, timeout: true, soft: true },
  { op: "ok" },
  { op: "open", now: 100 },
  { op: "fail", now: 200, timeout: true, soft: false },
  { op: "fail", now: 201, timeout: true, soft: true },
  { op: "open", now: 230 },
  { op: "open", now: 290 },
  { op: "fail", now: 300, timeout: false, soft: false },
  { op: "fail", now: 301, timeout: false, soft: false },
  { op: "open", now: 302 },
  { op: "open", now: 400 },
  { op: "ok" },
  { op: "open", now: 302 },
  { op: "fail", now: 310, timeout: true, soft: true },
  { op: "fail", now: 311, timeout: true, soft: true },
  { op: "fail", now: 312, timeout: true, soft: true },
  { op: "fail", now: 313, timeout: true, soft: true },
  { op: "fail", now: 314, timeout: true, soft: true },
  { op: "fail", now: 315, timeout: true, soft: true },
  { op: "open", now: 316 },
  { op: "open", now: 400 },
  { op: "ok" },
  { op: "open", now: 317 },
  { op: "fail", now: 330, timeout: false, soft: false },
  { op: "fail", now: 331, timeout: false, soft: false },
  { op: "fail", now: 332, timeout: false, soft: false },
  { op: "open", now: 333 },
  { op: "open", now: 392 },
];
const breaker = (() => {
  const s = r.newBreaker();
  const trace = [];
  for (const st of BSTEP) {
    if (st.op === "open") trace.push({ op: "open", now: st.now, expect: r.breakerOpen(s, st.now) });
    else if (st.op === "ok") { r.breakerOk(s); trace.push({ op: "ok" }); }
    else {
      r.breakerFail(s, st.now, load(st.timeout), load(st.soft));
      trace.push({ op: "fail", timeout: st.timeout, soft: st.soft, now: st.now });
    }
    // ⚠️ 必须**快照**：TS 的 BreakerState 是原地改的对象，直接塞引用 ⇒ 每条都等于终态
    trace.push({ state: { ...s } });
  }
  return { initial: r.newBreaker(), steps: trace, errMsg: r.breakerErrorMsg({ upFails: 3, upTimeouts: 6, upFailAt: 0 }) };
})();

// ── 4) cleanTime / 流事件 ────────────────────────────────────────────
function ctSteps(ops) {
  const box = r.newTlsBox();
  const out = [];
  for (const op of ops) {
    if (op[0] === "set") { r.setCleanTime(box, load(op[1])); out.push({ op: "set" }); }
    else out.push({ op: "take", expect: pyDumps(r.takeCleanTime(box)) });
    out.push({ tls: box.tls === null ? null : {
      hasClean: box.tls.cleanTime !== undefined,
      hasEvents: box.tls.streamEvents !== undefined,
    } });
  }
  return { ops, out };
}
const cleanTime = [
  ctSteps([["take"]]),
  ctSteps([["set", "a"], ["take"], ["take"]]),
  ctSteps([["set", ""], ["take"]]),
  ctSteps([["set", 5], ["take"]]),
  ctSteps([["set", "a"], ["set", "b"], ["take"]]),
];

function evSteps(ops) {
  const box = r.newTlsBox();
  const out = [];
  for (const op of ops) {
    if (op[0] === "reset") { r.resetStreamEvents(box); out.push({ op: "reset" }); }
    else if (op[0] === "note") {
      try { r.noteStreamEvent(box, load(op[1]), load(op[2])); out.push({ op: "note", ok: true }); }
      catch (e) { out.push({ op: "note", ...errOf(e) }); }
    } else if (op[0] === "take") {
      out.push({ op: "take", expect: pyDumps(load((r.takeStreamEvents(box)).map((p) => p))) });
    } else if (op[0] === "inject") {
      if (box.tls === null) box.tls = {};
      box.tls.streamEvents = load(op[1]);
      out.push({ op: "inject" });
    }
  }
  return { ops, out };
}
const streamEvents = [
  evSteps([["note", "ERROR", "  a   b  c "], ["take"], ["take"]]),
  evSteps([["reset"], ["note", "ERROR", "x"], ["note", "OUT", ""], ["take"]]),
  evSteps([["note", "ERROR", 5]]),
  evSteps([["inject", "x"], ["note", "ERROR", "y"]]),
  evSteps([["inject", ["已存在"]], ["note", "ERROR", "y"], ["take"]]),
  evSteps([["inject", "x"], ["take"]]),
  evSteps([["note", "OUT", "a".repeat(100)], ["take"]]),
];

// ── 5) traceWrite ───────────────────────────────────────────────────
function makeTraceIo(cfg) {
  const state = { dirs: [], files: { ...(cfg.files || {}) }, log: [] };
  const io = {
    makedirs(d) { state.log.push(["makedirs", d]); if (cfg.mkErr) throw new Error("mk"); state.dirs.push(d); },
    exists(p) { state.log.push(["exists", p]); if (cfg.existsErr) throw new Error("ex"); return p in state.files; },
    getsize(p) { state.log.push(["getsize", p]); if (cfg.sizeErr) throw new Error("sz"); return (state.files[p] || "").length; },
    replace(a, b) { state.log.push(["replace", a, b]); if (cfg.replaceErr) throw new Error("rp"); state.files[b] = state.files[a]; delete state.files[a]; },
    appendUtf8(p, t) { state.log.push(["append", p, t]); if (cfg.appendErr) throw new Error("ap"); state.files[p] = (state.files[p] || "") + t; },
  };
  return { io, state };
}
const TRACE_CASES = [
  { label: "关闭", opts: { traceDir: "", now: 1, kind: "answer", text: "x", extra: null, maxBytes: 1000 } },
  { label: "普通", opts: { traceDir: "/d", now: 1234.5, kind: "answer", text: "好", extra: null, maxBytes: 1000 } },
  { label: "带 extra", opts: { traceDir: "/d", now: 1, kind: "answer", text: "x", extra: { reasoning: "r", course: "c" }, maxBytes: 1000 } },
  { label: "extra 非 dict 真值", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: "oops", maxBytes: 1000 } },
  { label: "轮转", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: null, maxBytes: 1 },
    files: { "/d/upstream.jsonl": "0123456789" } },
  { label: "不轮转", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: null, maxBytes: 100 },
    files: { "/d/upstream.jsonl": "0123" } },
  { label: "makedirs 抛", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: null, maxBytes: 100 }, mkErr: true },
  { label: "getsize 抛", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: null, maxBytes: 1 },
    files: { "/d/upstream.jsonl": "0123" }, sizeErr: true },
  { label: "append 抛", opts: { traceDir: "/d", now: 1, kind: "k", text: "x", extra: null, maxBytes: 100 }, appendErr: true },
  { label: "traceDir 为 None", opts: { traceDir: null, now: 1, kind: "k", text: "x", extra: null, maxBytes: 100 } },
];
const traceWrite = TRACE_CASES.map((c) => {
  const { io, state } = makeTraceIo(c);
  const opts = {
    traceDir: load(c.opts.traceDir), now: c.opts.now, kind: load(c.opts.kind),
    text: load(c.opts.text), extra: load(c.opts.extra), maxBytes: c.opts.maxBytes,
  };
  r.traceWrite(io, opts);
  return {
    label: c.label,
    opts: { ...c.opts, extra: c.opts.extra === null ? null : pyDumps(load(c.opts.extra)) },
    files: c.files || {},
    mkErr: !!c.mkErr, sizeErr: !!c.sizeErr, appendErr: !!c.appendErr,
    expect: { files: state.files, dirs: state.dirs },
  };
});

const doc = {
  typeName, lenOf, intOf, geInt,
  gatewayTimeoutFor, longCtx, cfgTimeoutFor, traceMaxBytes,
  breaker, cleanTime, streamEvents, traceWrite,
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
    console.error("gateway_runtime 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: typeName=" + typeName.length + " lenOf=" + lenOf.length +
  " intOf=" + intOf.length + " geInt=" + geInt.length +
  " gatewayTimeoutFor=" + gatewayTimeoutFor.length + " longCtx=" + longCtx.length +
  " cfgTimeoutFor=" + cfgTimeoutFor.length + " traceMaxBytes=" + traceMaxBytes.length +
  " breaker=" + breaker.steps.length + " cleanTime=" + cleanTime.length +
  " streamEvents=" + streamEvents.length + " traceWrite=" + traceWrite.length,
);
