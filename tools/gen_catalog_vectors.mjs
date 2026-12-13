#!/usr/bin/env node
// tools/gen_catalog_vectors.mjs
//
// catalog 层（757 行）的期望表（**由 TS 实现产出**）。
// 除 course/model 别名外，还覆盖 tier 选路的纯逻辑（虚拟文件系统，不碰真盘）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as c from "../src/catalog/catalog.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/catalog_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const errOf = (e) => ({
  ok: false,
  expect: null,
  pyName: e && e.pyName ? e.pyName : "?",
  message: String(e && e.message ? e.message : e),
});
const listOf = (v) => pyDumps(load(v));

// ── 1) truthy / strOf / strOr ──────────────────────────────────────────
const VALUES = [null, true, false, 0, -0, 1, 1.5, "", "0", "x", [], [1], {}, { a: 1 }, "1e400"];
const truthy = VALUES.map((v) => ({ input: text(v), expect: c.truthy(load(v)) }));
const strOf = VALUES.map((v) => ({ input: text(v), expect: c.strOf(load(v)) }));
const strOr = VALUES.map((v) => ({ input: text(v), expect: c.strOr(load(v)) }));

// ── 2) pyIter / pyIterStrict ──────────────────────────────────────────
const ITER_INPUTS = [null, [], [1, 2], {}, { a: 1, b: 2 }, "", "ab", " ", 0, 1.5, true, false];
const iterOf = (fn) => ITER_INPUTS.map((v) => {
  try {
    return { input: text(v), ok: true, expect: pyDumps(fn(load(v))) };
  } catch (e) {
    return { input: text(v), ...errOf(e) };
  }
});
const iter = iterOf(c.pyIter);
const iterStrict = iterOf(c.pyIterStrict);

// ── 3) pyIsDigit ──────────────────────────────────────────────────────
const DIGITS = ["", "1", "12", "a", "１２", "²", "①", "1a", " 1", "Ⅷ", "𝟙"];
const isDigit = DIGITS.map((s) => ({ input: s, expect: c.pyIsDigit(s) }));

// ── 4) 拼音 ───────────────────────────────────────────────────────────
const CHARS = ["阿", "八", "间", "啊", "中", "文", "a", "Z", "1", "!", "！", "é", "🙂", " "];
const pinyinInitial = CHARS.map((s) => ({ input: s, expect: c.pinyinInitial(s) }));
const PINYIN_STR = ["", "abc", "网络空间安全导论", "高等数学I(理)", "程序设计基础2026年秋冬学期", "啊芭擦", "A中1"];
const pinyinInitials = PINYIN_STR.map((s) => ({ input: s, expect: c.pinyinInitials(s) }));

// ── 5) stripTerm / courseStableKey ───────────────────────────────────
const NAMES = [
  "", "  ", "网络空间安全导论", "网络空间安全导论2026年秋冬学期",
  "程序设计基础 2026年秋冬学期", "高等数学I(理)2026年秋冬学期",
  "26-27-1思想道德与法治", "26-27（1）思想道德与法治", "26-27 思想道德与法治",
  "思想道德与法治2026-2027-1", "思想道德与法治2026/2027",
  "2026年秋冬学期", "!!!", "网络空间安全导论\n", "  - 网络 安全 - ", "abc课",
];
const stripTerm = NAMES.map((s) => ({ input: s, expect: c.stripTerm(s) }));
const stableKey = NAMES.map((s) => ({ input: s, expect: c.courseStableKey(s) }));

// ── 6) 课程别名 ───────────────────────────────────────────────────────
const COURSES = [
  { courseId: "c1", courseName: "网络空间安全导论", courseType: "hikeAiCourse" },
  { courseId: "c2", courseName: "网络空间安全导论2026年秋冬学期", courseType: "hikeAiCourse" },
  { courseId: "c3", courseName: "高等数学I(理)", courseType: "mapCourse" },
  { courseId: "c4", courseName: "程序设计基础", courseType: "spocCourse" },
  { courseId: "c5", courseType: "hikeAiCourse" },
  { courseName: "无 id 课", courseType: "hikeAiCourse", appCode: "app5" },
  { courseId: "c7", name: "name 字段课", courseType: "hikeAiCourse" },
  { courseId: "c8", courseName: "!!!", courseType: "hikeAiCourse" },
  "不是 dict",
  { courseId: "c9", courseName: "未知类型", courseType: "x" },
];
const courseItems = (() => {
  try {
    return { ok: true, expect: pyDumps(load(c.courseItems(load(COURSES)).map((it) => ({
      key: it.key, name: it.name, cid: it.cid,
    })))) };
  } catch (e) { return errOf(e); }
})();
const courseAliases = (() => {
  try { return { ok: true, expect: pyDumps(c.buildCourseAliases(load(COURSES))) }; }
  catch (e) { return errOf(e); }
})();
const courseIndex = (() => {
  try { return { ok: true, expect: pyDumps(c.buildCourseIndex(load(COURSES))) }; }
  catch (e) { return errOf(e); }
})();

// ── 7) splitModelCode / buildModelAliases ────────────────────────────
const CODES = [
  "", "glm-5.3", "GLM-5.3-flash", "qwen3.8-max", "Doubao-Seed-2.1-pro",
  "doubao-seed-evolving", "deepseek-v4.1-flash", "kimi-k3.1-pro", "kg-kimi",
  "x_y", "a_b-c", "v2", "3.5", "seed-x", "abc\n", "a\nb",
];
const splitModelCode = CODES.map((s) => ({ input: s, expect: c.splitModelCode(s) }));

const MODEL_LISTS = [
  [], ["glm-5.3"], ["glm-5.3", "qwen3.8-max", "doubao-seed-2.1-pro"],
  ["glm-5.3", "glm-5.3-flash"], ["glm-5.2", "glm-5.3", "glm-5.3-flash"],
  ["qwen3.8-max", "qwen3.8-flash", "qwen3.7-max"],
  ["a", "b", "c"], ["kg-kimi", "kg-doubao"], ["x\n"],
];
const buildModelAliases = MODEL_LISTS.map((l) => {
  try { return { input: text(l), ok: true, expect: pyDumps(c.buildModelAliases(load(l))) }; }
  catch (e) { return { input: text(l), ...errOf(e) }; }
});

// ── 8) buildCombinedAliases ──────────────────────────────────────────
const combined = [];
for (const l of [["glm-5.3", "qwen3.8-max"], [], ["glm-5.3", "glm-5.3-flash"]]) {
  try {
    combined.push({
      courses: text(COURSES), codes: text(l), ok: true,
      expect: pyDumps(c.buildCombinedAliases(load(COURSES), load(l))),
    });
  } catch (e) {
    combined.push({ courses: text(COURSES), codes: text(l), ...errOf(e) });
  }
}
for (const cs of [null, "x", 5]) {
  for (const codes of [null, 5, ["glm-5.3"]]) {
    try {
      combined.push({
        courses: text(cs), codes: text(codes), ok: true,
        expect: pyDumps(c.buildCombinedAliases(load(cs), load(codes))),
      });
    } catch (e) {
      combined.push({ courses: text(cs), codes: text(codes), ...errOf(e) });
    }
  }
}

// ── 9) tier 选路（虚拟文件系统）──────────────────────────────────────
const newTierCache = c.newTierCache();

const TIER_FILE = "/t.json";
const TIER_ENVS = [
  { POLYMAS_TIER_FILE: TIER_FILE, HOME: "/h" },
  { POLYMAS_TIER_FILE: "  " + TIER_FILE + "  ", HOME: "/h" },
  { HOME: "/home/x" },
  // ⚠️ 不能放 `{}`：TS 与 Rust 都会退到**宿主机 HOME** ⇒ 期望表会随开发机/CI 变
  //    （2026-12-13 CI 抓到的真问题）。默认路径的形状由 `{HOME:"/home/x"}` 覆盖。
];
const tierFilePath = TIER_ENVS.map((env) => ({ env, expect: c.tierFilePath(env) }));

function makeIo(fs, mtimes) {
  const counts = { get: 0, read: 0 };
  return {
    counts,
    io: {
      getmtime(p) {
        counts.get++;
        if (!(p in mtimes)) throw new Error("ENOENT");
        return mtimes[p];
      },
      readText(p) {
        counts.read++;
        if (!(p in fs)) throw new Error("ENOENT");
        return fs[p];
      },
    },
  };
}

const TIER_CASES = [
  { label: "拿不到 mtime", fs: {}, mtimes: {} },
  { label: "合法档位", fs: { [TIER_FILE]: '{"smart":["glm-5.3","x"],"fast":["y"]}' },
    mtimes: { [TIER_FILE]: 1 } },
  { label: "非法 JSON", fs: { [TIER_FILE]: "{oops" }, mtimes: { [TIER_FILE]: 1 } },
  { label: "BOM", fs: { [TIER_FILE]: "\ufeff{\"smart\":[]}" }, mtimes: { [TIER_FILE]: 1 } },
  { label: "非 dict", fs: { [TIER_FILE]: "[1,2]" }, mtimes: { [TIER_FILE]: 1 } },
  { label: "CRLF", fs: { [TIER_FILE]: '{\r\n"smart":["a"]\r\n}' }, mtimes: { [TIER_FILE]: 1 } },
  { label: "字段不是数组", fs: { [TIER_FILE]: '{"smart":"x","fast":[1,null,true]}' },
    mtimes: { [TIER_FILE]: 1 } },
  { label: "读盘失败", fs: {}, mtimes: { [TIER_FILE]: 1 } },
];
const loadTiers = [];
for (const cse of TIER_CASES) {
  for (const steps of [1, 2, 3]) {
    const env = { POLYMAS_TIER_FILE: TIER_FILE, HOME: "/h" };
    const { io, counts } = makeIo(cse.fs, cse.mtimes);
    const cache = c.newTierCache();
    let res = null;
    for (let i = 0; i < steps; i++) res = c.loadTiers(cache, env, io);
    loadTiers.push({
      label: cse.label, env, fs: cse.fs, mtimes: cse.mtimes, steps,
      expect: { res, cache, counts },
    });
  }
}
// mtime 变化 ⇒ 重读
{
  const env = { POLYMAS_TIER_FILE: TIER_FILE, HOME: "/h" };
  const fs = { [TIER_FILE]: '{"smart":["a"]}' };
  const mtimes = { [TIER_FILE]: 1 };
  const { io, counts } = makeIo(fs, mtimes);
  const cache = c.newTierCache();
  const r1 = c.loadTiers(cache, env, io);
  mtimes[TIER_FILE] = 2;
  fs[TIER_FILE] = '{"smart":["b"]}';
  const r2 = c.loadTiers(cache, env, io);
  loadTiers.push({
    label: "mtime 变化", env, fs: { [TIER_FILE]: '{"smart":["b"]}' },
    mtimes: { [TIER_FILE]: 2 }, steps: 2,
    fs0: { [TIER_FILE]: '{"smart":["a"]}' }, mtimes0: { [TIER_FILE]: 1 },
    expect: { res: r2, first: r1, cache, counts },
  });
}

const tierEnv = { POLYMAS_TIER_FILE: TIER_FILE, HOME: "/h" };
const tierFs = { [TIER_FILE]: '{"smart":["glm-5.3"],"fast":["fast-m"]}' };
const tierMtimes = { [TIER_FILE]: 1 };
const modelTier = ["glm-5.3", "fast-m", "unknown", "", "  GLM-5.3  ", 5, null].map((code) => {
  const { io } = makeIo(tierFs, tierMtimes);
  const cache = c.newTierCache();
  return { input: text(code), expect: c.modelTier(load(code), cache, tierEnv, io), cache };
});
const splitByTier = [["glm-5.3", "fast-m", "u"], [], 5].map((codes) => {
  const { io } = makeIo(tierFs, tierMtimes);
  const cache = c.newTierCache();
  try {
    const [s, f] = c.splitByTier(load(codes), cache, tierEnv, io);
    return { input: text(codes), ok: true, expect: [listOf(s), listOf(f)], cache };
  } catch (e) {
    return { input: text(codes), ...errOf(e), cache };
  }
});

const PRIORITY_LISTS = [
  ["glm-5.3", "deepseek-v4.1-flash"],
  ["x", "GLM-5.3"],
  ["qwen3.8-flash"],
  ["doubao-seed-2.1-pro", "deepseek-v4.1-flash"],
  [],
];
const pickModel = [];
for (const codes of PRIORITY_LISTS) {
  for (const pri of [null, ["x"], ["doubao-seed-2.1-pro"]]) {
    try {
      pickModel.push({
        codes: text(codes), pri: pri === null ? null : text(pri), ok: true,
        expect: pyDumps(c.pickModel(load(codes), pri === null ? undefined : load(pri))),
      });
    } catch (e) {
      pickModel.push({ codes: text(codes), pri: pri === null ? null : text(pri), ...errOf(e) });
    }
  }
}
const pickFlagship = PRIORITY_LISTS.map((codes) => {
  try { return { codes: text(codes), ok: true, expect: pyDumps(c.pickFlagship(load(codes))) }; }
  catch (e) { return { codes: text(codes), ...errOf(e) }; }
});

const doc = {
  truthy, strOf, strOr, iter, iterStrict, isDigit,
  pinyinInitial, pinyinInitials, stripTerm, stableKey,
  courses: text(COURSES),
  courseItems, courseAliases, courseIndex,
  splitModelCode, buildModelAliases, combined,
  newTierCache, tierFilePath, loadTiers, modelTier, splitByTier, pickModel, pickFlagship,
  tierEnv, tierFs, tierMtimes,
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
    console.error("catalog 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: truthy=" + truthy.length + " strOf=" + strOf.length +
  " iter=" + iter.length + " iterStrict=" + iterStrict.length +
  " isDigit=" + isDigit.length + " pinyinInitial=" + pinyinInitial.length +
  " stripTerm=" + stripTerm.length + " stableKey=" + stableKey.length +
  " courseItems=" + (courseItems.ok ? 1 : 0) + " splitModelCode=" + splitModelCode.length +
  " buildModelAliases=" + buildModelAliases.length + " combined=" + combined.length +
  " tierFilePath=" + tierFilePath.length + " loadTiers=" + loadTiers.length +
  " modelTier=" + modelTier.length + " splitByTier=" + splitByTier.length +
  " pickModel=" + pickModel.length + " pickFlagship=" + pickFlagship.length,
);
