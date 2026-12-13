#!/usr/bin/env node
// tools/gen_server_vectors.mjs —— server 层的期望表（**由 TS 实现 + node:crypto 产出**）
//
// ⭐ 为什么期望值必须来自 TS：搬迁契约是「与生产在跑的那份逐字节一致」。
//   这里直接 import `src/server/idle.ts`，算出来的就是生产行为，不是我读代码的理解。
//
// ⭐ SHA-1 向量独立于我的 Rocket 实现：用 node:crypto 算，Rust 侧手写的
//   FIPS 180-4 只要错一个常数就会红。
//
// ⭐ 判据不共表（纪律①）：Rust 测试文件不引用 idle.rs 里的任何常量，
//   PRUNE_AT / 阈值 / 开关名全从这张表读。
import { writeFileSync, readFileSync } from "node:fs";
import { createHash } from "node:crypto";
import {
  idleResetMinutesOf,
  sessionKeyOf,
  newIdleStore,
  decideIdleReset,
} from "../src/server/idle.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/server_vectors.json", import.meta.url);

const hex = (s) => Buffer.from(s, "utf8").toString("hex");

// ── SHA-1：边界长度是 padding 的照妖镜 ──────────────────────────────────
const SHA1_INPUTS = [
  { id: "empty", text: "" },
  { id: "abc", text: "abc" },
  { id: "quick-brown", text: "The quick brown fox jumps over the lazy dog" },
  { id: "chinese", text: "智慧树网 · 网络空间安全导论" },
  { id: "nul-sep", text: "a\u0000b\u0000c" },
  // 55/56/64 是消息填充的边界：55 刚好塞满「55 + 0x80 + 8 字节长度」
  { id: "len-55", text: "a".repeat(55) },
  { id: "len-56", text: "a".repeat(56) },
  { id: "len-64", text: "a".repeat(64) },
  { id: "len-1000", text: "a".repeat(1000) },
];

const sha1 = SHA1_INPUTS.map(({ id, text }) => ({
  id,
  inputHex: hex(text),
  expectHex: createHash("sha1").update(Buffer.from(text, "utf8")).digest("hex"),
}));

// ── 会话指纹 ────────────────────────────────────────────────────────────
// ⚠️ collide-ab / collide-abc 是一对：三段之间不插 \u0000 时它们会撞同一个键。
//    这正是 TS 里 `h.update("\u0000")` 存在的理由，必须有判据钉住。
const SESSIONS = [
  { id: "all-empty", course: null, model: null, firstUser: null },
  { id: "typical", course: "C1", model: "gpt-4o", firstUser: "你好" },
  { id: "collide-ab", course: "ab", model: "c", firstUser: "d" },
  { id: "collide-abc", course: "a", model: "bc", firstUser: "d" },
  { id: "nul-in-text", course: "a\u0000b", model: "c", firstUser: "d" },
  { id: "emoji", course: "课程🎓", model: "claude", firstUser: "第一个问题" },
];

const sessions = SESSIONS.map(({ id, course, model, firstUser }) => ({
  id,
  course,
  model,
  firstUser,
  expect: sessionKeyOf(course, model, firstUser),
}));

// ── 开关解析 ────────────────────────────────────────────────────────────
const MINUTES = [
  { id: "absent", envVars: {} },
  { id: "empty", envVars: { POLYMAS_IDLE_RESET_MINUTES: "" } },
  { id: "abc", envVars: { POLYMAS_IDLE_RESET_MINUTES: "abc" } },
  { id: "zero", envVars: { POLYMAS_IDLE_RESET_MINUTES: "0" } },
  { id: "plain", envVars: { POLYMAS_IDLE_RESET_MINUTES: "15" } },
  { id: "padded", envVars: { POLYMAS_IDLE_RESET_MINUTES: "  15\t" } },
  // BOM：JS trim 会去，Rust 的 char::is_whitespace 不去 ⇒ 会从 15 掉成 0
  { id: "bom", envVars: { POLYMAS_IDLE_RESET_MINUTES: "\ufeff15" } },
  // NEL(U+0085)：JS trim 不去，Rust 的 char::is_whitespace 会去 ⇒ 会从 0 涨成 15
  { id: "nel", envVars: { POLYMAS_IDLE_RESET_MINUTES: "\u008515" } },
  { id: "nbsp", envVars: { POLYMAS_IDLE_RESET_MINUTES: "\u00a015" } },
  { id: "ideographic-space", envVars: { POLYMAS_IDLE_RESET_MINUTES: "\u300015" } },
  // 阿拉伯-印度数字：JS 的 \d 不匹配（非 ASCII）⇒ 0
  { id: "arabic-indic", envVars: { POLYMAS_IDLE_RESET_MINUTES: "١٥" } },
  { id: "negative", envVars: { POLYMAS_IDLE_RESET_MINUTES: "-5" } },
  { id: "float", envVars: { POLYMAS_IDLE_RESET_MINUTES: "15.9" } },
  { id: "exp", envVars: { POLYMAS_IDLE_RESET_MINUTES: "1e3" } },
  { id: "underscore", envVars: { POLYMAS_IDLE_RESET_MINUTES: "1_5" } },
  // 超出 u64 也照样是「合法数字」⇒ 保留 f64 语义（靠这条钉住别改成整数解析）
  { id: "huge", envVars: { POLYMAS_IDLE_RESET_MINUTES: "999999999999999999999" } },
];

const minutes = MINUTES.map(({ id, envVars }) => ({
  id,
  envVars,
  expect: idleResetMinutesOf(envVars),
}));

// ── 判定序列 ────────────────────────────────────────────────────────────
// step 两种形态：
//   { key, now, minutes }            —— 一次普通请求
//   { bulk: N, prefix, now, minutes } —— 连续插 N 个键（把表顶过 PRUNE_AT）
const DECISIONS = [
  {
    id: "first-seen",
    steps: [{ key: "k", now: 1000, minutes: 15 }],
  },
  {
    id: "below-threshold",
    steps: [
      { key: "k", now: 1000, minutes: 15 },
      { key: "k", now: 1899, minutes: 15 },
    ],
  },
  {
    // 正好等于阈值必须清（>= 而不是 >）
    id: "exact-threshold",
    steps: [
      { key: "k", now: 1000, minutes: 15 },
      { key: "k", now: 1900, minutes: 15 },
    ],
  },
  {
    id: "above-threshold",
    steps: [
      { key: "k", now: 1000, minutes: 15 },
      { key: "k", now: 1900.5, minutes: 15 },
    ],
  },
  {
    // 关着的时候不许碰表：否则重新打开会立刻清一次历史
    id: "minutes-zero-no-touch",
    steps: [
      { key: "k", now: 1000, minutes: 0 },
      { key: "k", now: 2000, minutes: 15 },
    ],
  },
  {
    id: "minutes-negative-no-touch",
    steps: [
      { key: "k", now: 1000, minutes: -5 },
      { key: "k", now: 5000, minutes: 15 },
    ],
  },
  {
    id: "two-keys-independent",
    steps: [
      { key: "a", now: 0, minutes: 15 },
      { key: "b", now: 10, minutes: 15 },
      { key: "a", now: 901, minutes: 15 },
      { key: "b", now: 901, minutes: 15 },
    ],
  },
  {
    // 先插 513 个键（越过 PRUNE_AT 但都「刚见过」⇒ 一个都不该删），
    // 再在 86401 秒后访问 k0 ⇒ 其余 512 个全过期被删，表里只剩 k0
    id: "prune-expired",
    steps: [
      { bulk: 513, prefix: "k", now: 1000, minutes: 15 },
      { key: "k0", now: 87401, minutes: 15 },
    ],
  },
];

const decisions = DECISIONS.map(({ id, steps }) => {
  const store = newIdleStore();
  const expect = [];
  for (const step of steps) {
    if (step.bulk !== undefined) {
      for (let i = 0; i < step.bulk; i += 1) {
        decideIdleReset(store, `${step.prefix}${i}`, step.now, step.minutes);
      }
      expect.push({ storeSize: store.lastSeen.size });
    } else {
      const d = decideIdleReset(store, step.key, step.now, step.minutes);
      expect.push({
        reset: d.reset,
        gapSec: d.gapSec,
        firstSeen: d.firstSeen,
        storeSize: store.lastSeen.size,
      });
    }
  }
  return { id, steps, expect };
});

const obj = {
  meta: {
    generatedBy: "tools/gen_server_vectors.mjs",
    note: "期望值由 TS 实现（src/server/idle.ts，生产在跑的那份）+ node:crypto 产出；Rust 侧不引用本表以外的任何常量。",
    sha1Source: "node:crypto createHash('sha1')",
  },
  sha1,
  sessions,
  minutes,
  decisions,
};

const text = JSON.stringify(obj, null, 1) + "\n";

if (doCheck) {
  let cur = "";
  try {
    cur = readFileSync(OUT, "utf8");
  } catch {
    console.error("✗ 读不到期望表（先跑 --write）");
    process.exit(1);
  }
  if (cur !== text) {
    console.error("✗ 期望表与 TS 实现不一致（表漂移了：要么 TS 改了，要么手改了表）");
    process.exit(1);
  }
  console.log("✓ server 期望表与 TS 实现一致");
} else if (doWrite) {
  writeFileSync(OUT, text);
  console.log(`✓ 写入 ${OUT.pathname}（sha1 ${sha1.length} · sessions ${sessions.length} · minutes ${minutes.length} · decisions ${decisions.length}）`);
} else {
  process.stdout.write(text);
}
