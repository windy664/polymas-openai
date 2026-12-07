// tools/ts_retry_probe.mjs —— tools/test_broken_retry.py 的探针
//
// 把一组**固定输入**喂给 usable / retry / switches 三个纯函数模块，把结果吐成 JSON。
// ⚠️ 期望值全部硬编码在 py 判据里（纪律①），这里只负责跑。
// ⚠️ 本文件是 .mjs ⇒ 不许写 TS 语法（node 不做类型剥离）。
import { unusableCalls } from "../src/protocol/usable.ts";
import { retryTriggerOf, retryAllowed, retryOkFor } from "../src/prompt/retry.ts";
import * as retryMod from "../src/prompt/retry.ts";
import { brokenRetryModeOf, brokenRetryArm, retryMaxFirstMs } from "../src/prompt/switches.ts";
import { parseAgentReplySafe } from "../src/protocol/index.ts";

const specs = new Map([
  ["read", { props: new Map([["filePath", "string"]]), required: ["filePath"] }],
  ["write", { props: new Map([["path", "string"], ["content", "string"]]), required: ["path", "content"] }],
  ["anytool", { props: new Map(), required: [] }],
]);
const allowed = ["read", "write", "anytool"];

const out = {};

// ── A. unusableCalls ──
out.unusable = [
  ["read 全可用", [["read", '{"filePath":"a.txt"}']]],
  ["write 全可用", [["write", '{"path":"a","content":"b"}']]],
  ["write 缺 content", [["write", '{"path":"a"}']]],
  ["write path 空串", [["write", '{"path":"","content":"b"}']]],
  ["write path 全空格", [["write", '{"path":"   ","content":"b"}']]],
  ["write path null", [["write", '{"path":null,"content":"b"}']]],
  ["参数 JSON 坏", [["write", "not json"]]],
  ["工具没声明", [["unknown_tool", "{}"]]],
  ["工具无 required", [["anytool", "{}"]]],
  ["混合：第 2 个坏", [["read", '{"filePath":"a"}'], ["write", '{"path":"a"}']]],
  ["参数是数组", [["read", '["x"]']]],
].map(([label, calls]) => ({ label: label, got: unusableCalls(calls, specs) }));

// ── B. retryTriggerOf ──
out.trigger = [
  ["拒派 truncated_tag", { proto_broken: true, proto_shape: "truncated_tag" }, []],
  ["拒派 arg_ambiguous", { proto_broken: true, proto_shape: "arg_ambiguous" }, []],
  ["拒派但没 shape", { proto_broken: true }, []],
  ["正常正文", { proto_broken: false }, []],
  ["diag 为 null", null, []],
  ["调用全可用", { proto_broken: false }, [["read", '{"filePath":"a.txt"}']]],
  ["调用缺必填", { proto_broken: false }, [["write", '{"path":"a"}']]],
  ["坏 diag + 缺必填调用", { proto_broken: true, proto_shape: "truncated_tag" }, [["write", '{"path":"a"}']]],
  ["上游零内容", {}, [], true],
  ["零内容 + 缺 diag", null, [], true],
  ["零内容 + 坏 diag 拒派优先", { proto_broken: true, proto_shape: "truncated_tag" }, [], true],
  ["非空正文不误触发", {}, [], false],
].map(([label, diag, calls, empty]) => ({ label: label, got: retryTriggerOf(diag, calls, specs, empty === true) }));

// ── C. ⛔ 不许再有「往 question 追加纠正提示」的东西（2026-12-07 用户明确纠正）──
out.no_append = {
  has_build_retry_question: typeof retryMod.buildRetryQuestion === "function",
};

// ── D. retryAllowed ──
out.allowed = [
  ["on 快", "on", 1000, 300000],
  ["a 快", "a", 1000, 300000],
  ["b 快", "b", 1000, 300000],
  ["off 快", "off", 1000, 300000],
  ["on 超时", "on", 400000, 300000],
  ["on 超时但不限", "on", 400000, 0],
  ["on 恰好等于上限", "on", 300000, 300000],
].map(([label, arm, firstMs, capMs]) => ({ label: label, got: retryAllowed(arm, firstMs, capMs) }));

// ── E. 开关 ──
out.mode = [
  ["缺省", {}],
  ["on", { POLYMAS_BROKEN_RETRY: "on" }],
  ["1", { POLYMAS_BROKEN_RETRY: "1" }],
  ["true", { POLYMAS_BROKEN_RETRY: "true" }],
  ["yes", { POLYMAS_BROKEN_RETRY: "yes" }],
  ["ON 大写", { POLYMAS_BROKEN_RETRY: "ON" }],
  ["ab", { POLYMAS_BROKEN_RETRY: "ab" }],
  ["off", { POLYMAS_BROKEN_RETRY: "off" }],
  ["空串", { POLYMAS_BROKEN_RETRY: "" }],
  ["乱写", { POLYMAS_BROKEN_RETRY: "随便" }],
].map(([label, env]) => ({ label: label, got: brokenRetryModeOf(env) }));

out.cap = [
  ["缺省", {}],
  ["0", { POLYMAS_RETRY_MAX_FIRST_MS: "0" }],
  ["60000", { POLYMAS_RETRY_MAX_FIRST_MS: "60000" }],
  ["非法值", { POLYMAS_RETRY_MAX_FIRST_MS: "abc" }],
].map(([label, env]) => ({ label: label, got: retryMaxFirstMs(env) }));

const envAb = { POLYMAS_BROKEN_RETRY: "ab" };
out.arms = [brokenRetryArm(envAb), brokenRetryArm(envAb), brokenRetryArm(envAb), brokenRetryArm(envAb)];
out.armOn = brokenRetryArm({ POLYMAS_BROKEN_RETRY: "on" });
out.armOff = brokenRetryArm({});

// ── F. 真解析器 → 触发判定（不打上游，纯函数）──
const answers = [
  ["参数没收尾", '<tool name="read">\n<arg name="filePath">a.txt\n</tool>'],
  ["块没收尾", '<tool name="read">\n<arg name="filePath">a.txt</arg>'],
  ["缺必填参数", '<tool name="write">\n<arg name="path">a.txt</arg>\n</tool>'],
  ["正常调用", '<tool name="read">\n<arg name="filePath">a.txt</arg>\n</tool>'],
  ["正常正文", "好的，我读完了。"],
  ["上游零字节", ""],
];
out.parsed = answers.map(([label, text]) => {
  const d = {};
  const [kind, val] = parseAgentReplySafe(text, allowed, d, specs);
  const calls = kind === "calls" ? val : [];
  return {
    label: label,
    kind: kind,
    n_calls: calls.length,
    diag_broken: d.proto_broken === true,
    diag_shape: d.proto_shape === undefined ? null : d.proto_shape,
    trigger: retryTriggerOf(d, calls, specs, String(text).trim() === ""),
  };
});

// ── G. retryOkFor（重发后可用，2026-12-07 语义修正）──
out.retry_ok = [
  ["重发拿到非空正文", "text", [], true, false],
  ["重发仍空正文", "text", [], false, false],
  ["重发拿到可用调用", "calls", [["read", '{"filePath":"a.txt"}']], false, false],
  ["重发调用缺必填", "calls", [["write", '{"path":"a"}']], true, false],
  ["重发拿到正文但协议仍坏", "text", [], true, true],
  ["重发协议坏且正文空", "text", [], false, true],
].map(([label, kind, calls, textNonEmpty, protoBroken]) => ({
  label: label,
  got: retryOkFor(kind, calls, specs, textNonEmpty === true, protoBroken === true),
}));

process.stdout.write(JSON.stringify(out) + "\n");
