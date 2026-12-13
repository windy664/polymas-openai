#!/usr/bin/env node
// tools/gen_prompt_family_vectors.mjs
//
// prompt/family 层的期望表（**由 TS 实现产出**）。
//
// 这一层决定「按模型家族教哪种原生信封」，骨架字符串会**逐字发给上游**
// ⇒ 一个空格、一个换行、单竖线 vs 双竖线都不能靠手抄。直接 import
// 生产在跑的 src/prompt/family.ts 产表（kimi 的 XTML 教学把 env 拨到 on/off 各跑一遍）。
import { readFileSync, writeFileSync } from "node:fs";
import * as fam from "../src/prompt/family.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/prompt_family_vectors.json", import.meta.url);

const FAMILIES = ["", "deepseek", "kimi", "glm", "qwen"];

// ── 1) familyOf：大小写、前后缀、包含 vs 前缀、空串 ──────────────────────
const MODELS = [
  "",
  "deepseek-v4.1-flash",
  "DeepSeek-V4.1-Flash",
  "xdeepseekx",
  "kimi-k3.1-pro",
  "KIMI-K3.1-Pro",
  "kimi-k2",
  "kimi-k3",
  "glm-5.3",
  "GLM-5.3-Flash",
  "glm-4",
  "qwen3.8-flash",
  "Qwen3.8-27B",
  "qwen3.7-max",
  "doubao-seed-2.0-mini",
  " glm-5.3",
];
const familyOf = MODELS.map((m) => ({ model: m, expect: fam.familyOf(m) }));

// ── 2) histCallFormat / hasNativeHistory ────────────────────────────────
const hist = FAMILIES.map((f) => ({ family: f, expect: fam.histCallFormat(f) }));
const native = FAMILIES.map((f) => ({ family: f, expect: fam.hasNativeHistory(f) }));

// ── 3) familySkeleton：五种家族 × 教学开关 × 两组示例名/方向词 ───────────
const SKELETON_INPUTS = [
  ["write", "上面"],
  ["read", "下面"],
];
const skeletons = [];
for (const family of FAMILIES) {
  for (const teach of [false, true]) {
    process.env.POLYMAS_KIMI_XTML_TEACH = teach ? "on" : "off";
    for (const [exName, where] of SKELETON_INPUTS) {
      skeletons.push({
        family: family,
        xtmlTeach: teach,
        exName: exName,
        where: where,
        expect: fam.familySkeleton(family, exName, where),
      });
    }
  }
}
delete process.env.POLYMAS_KIMI_XTML_TEACH;

const doc = {
  familyOf: familyOf,
  hist: hist,
  native: native,
  skeletons: skeletons,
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
    console.error("prompt_family 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}

console.error(
  "groups: familyOf=" + familyOf.length + " hist=" + hist.length +
  " native=" + native.length + " skeletons=" + skeletons.length,
);
