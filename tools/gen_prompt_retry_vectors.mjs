#!/usr/bin/env node
// tools/gen_prompt_retry_vectors.mjs
//
// prompt/retry 层的期望表（**由 TS 实现产出**）。
//
// 这一层全是「上游答复不可用 ⇒ 要不要原样重发一次」的判定，边界多（truthiness、
// 空串 vs 缺键、required 缺键 vs 值为空、臂/耗时门槛）。读代码推出来的期望和真跑
// 经常不是一回事 ⇒ 直接 import 生产在跑的 src/prompt/retry.ts 产表。
import { readFileSync, writeFileSync } from "node:fs";
import * as rt from "../src/prompt/retry.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_retry_vectors.json", import.meta.url);

// 工具规格（与 tags.ts 的 ToolSpecs 同形；props 只用于序列化，本层只读 required）
function spec(required, props = {}) {
  return { props: new Map(Object.entries(props)), required: required };
}
const SPECS = new Map([
  ["write", spec(["path", "content"], { path: "string", content: "string" })],
  ["edit", spec(["old", "new"], { old: "string", new: "string" })],
  ["read", spec(["path"])],
  ["nocontent", spec([], { q: "string" })],
  ["multi", spec(["a", "b", "c"])],
]);

function serializeSpecs() {
  const out = {};
  for (const [name, s] of SPECS) {
    const props = {};
    for (const [k, v] of s.props) props[k] = v;
    out[name] = { props: props, required: s.required };
  }
  return out;
}

function call(name, args) {
  return [name, args];
}

// ── 1) retryTriggerOf ──────────────────────────────────────────────────
const trigger = [];
function T(diag, calls, upstreamEmpty, label) {
  trigger.push({
    label: label,
    diag: diag,
    calls: calls,
    upstreamEmpty: upstreamEmpty,
    expect: rt.retryTriggerOf(diag, calls, SPECS, upstreamEmpty),
  });
}
T(null, [], false, "空调用 + 无 diag ⇒ 不重发");
T(null, [], true, "空调用 + 上游零内容 ⇒ 重发");
T({ proto_broken: true, proto_shape: "no_call" }, [], false, "协议拒派 + 有名形状");
T({ proto_broken: true }, [], false, "协议拒派 + 缺形状 ⇒ unknown");
T({ proto_broken: true, proto_shape: "" }, [], false, "空串形状原样保留（不是 unknown）");
T({ proto_broken: true, proto_shape: 0 }, [], false, "数字形状走 String()");
T({ proto_broken: true, proto_shape: false }, [], false, "布尔形状走 String()");
T({ proto_broken: true, proto_shape: "truncated_json" }, [], true, "拒派优先于空内容");
T({ proto_broken: false, proto_shape: "no_call" }, [], true, "拒派为假 ⇒ 看空内容");
T({ proto_broken: "yes" }, [], false, "非布尔真值也算拒派（JS truthiness）");
T({ proto_broken: 0 }, [], false, "0 是假 ⇒ 不重发");
T({ proto_broken: true }, [call("write", '{"path":"x","content":"y"}')], false, "有调用时忽略 diag");
T({}, [call("write", '{"path":""}')], false, "空串参数 ⇒ 缺省值");
T({}, [call("write", '{}')], false, "缺键");
T({}, [call("write", '{"path":"x"}')], false, "content 缺键");
T({}, [call("write", '{"path":"x","content":"y"}')], false, "全部齐 ⇒ 不重发");
T({}, [call("write", '{"path":null,"content":"y"}')], false, "null 值 ⇒ 为空");
T({}, [call("write", '{"path":"   ","content":"y"}')], false, "纯空白 ⇒ 为空");
T({}, [call("write", '{"path":5,"content":false}')], false, "非字符串非 null ⇒ 可用");
T({}, [call("write", 'not json')], false, "参数不是 JSON ⇒ 不判");
T({}, [call("write", '[]')], false, "参数是数组 ⇒ 不判");
T({}, [call("read", '{}')], false, "无 required ⇒ 可用（spec 缺省）");
T({}, [call("read", '{"path":""}')], false, "read 有 required 时空串 ⇒ 为空");
T({}, [call("nocontent", '{}')], false, "required 为空 ⇒ 可用");
T({}, [call("unknown", '{}')], false, "未声明工具 ⇒ 跳过");
T({}, [call("write", '{"path":""}'), call("edit", '{"old":"a"}')], false, "多条坏调用 ⇒ reason 用逗号连");
T({}, [call("multi", '{"a":"","b":null}')], false, "同一条同时缺键与为空");
T({}, [call("read", '{"path":"ok"}')], false, "单 required 满足");

// ── 2) maxRetriesFor ───────────────────────────────────────────────────
const REASONS = [
  null,
  "",
  "refused:native_truncated",
  "refused:native_no_name",
  "refused:native_",
  "refused:",
  "refused:native",
  "xrefused:native_x",
  "missing_required:write",
  "upstream_empty",
];
const maxRetries = REASONS.map((r) => ({ reason: r, expect: rt.maxRetriesFor(r) }));

// ── 3) retryAllowed ────────────────────────────────────────────────────
const allowed = [];
for (const arm of ["off", "on", "a", "b", "", "ON", "A", "ab"]) {
  for (const [firstMs, capMs] of [
    [0, 0],
    [1, 0],
    [5000, 5000],
    [5001, 5000],
    [4999, 5000],
    [0, -1],
    [999999, -1],
  ]) {
    allowed.push({
      arm: arm,
      firstMs: firstMs,
      capMs: capMs,
      expect: rt.retryAllowed(arm, firstMs, capMs),
    });
  }
}

// ── 4) retryOkFor ──────────────────────────────────────────────────────
const retryOk = [];
function O(kind, calls, textNonEmpty, protoBroken, label) {
  retryOk.push({
    label: label,
    kind: kind,
    calls: calls,
    textNonEmpty: textNonEmpty,
    protoBroken: protoBroken,
    expect: rt.retryOkFor(kind, calls, SPECS, textNonEmpty, protoBroken),
  });
}
O("calls", [call("write", '{"path":"x","content":"y"}')], false, false, "calls 全可用 ⇒ 1");
O("calls", [call("write", '{"path":"x"}')], false, false, "calls 缺参 ⇒ 0");
O("calls", [], false, false, "calls 空数组 ⇒ 1（没有不可用的）");
O("calls", [call("write", 'not json')], false, true, "calls 参数坏 ⇒ 0");
O("text", [], true, false, "text 非空 ⇒ 1");
O("text", [], false, false, "text 空 ⇒ 0");
O("text", [], true, true, "text 非空但协议坏 ⇒ 0");
O("text", [], false, true, "text 空且协议坏 ⇒ 0");
O("other", [], true, false, "非 calls 一律按 text 判");

const doc = {
  trigger: trigger,
  maxRetries: maxRetries,
  allowed: allowed,
  retryOk: retryOk,
  specs: serializeSpecs(),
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
    console.error("prompt_retry 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: trigger=" + trigger.length + " maxRetries=" + maxRetries.length +
  " allowed=" + allowed.length + " retryOk=" + retryOk.length,
);
