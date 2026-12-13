#!/usr/bin/env node
// tools/gen_gateway_select_vectors.mjs
//
// gateway/select 层（本刀 464/492 行，catalogAssemble 除外）的期望表（**由 TS 实现产出**）。
import { readFileSync, writeFileSync } from "node:fs";
import { pyDumps, pyLoads } from "../src/protocol/pyjson.ts";
import * as s from "../src/gateway/select.ts";

const doWrite = process.argv.includes("--write");
const doCheck = process.argv.includes("--check");
const OUT = new URL("../tools/fixtures/gateway_select_vectors.json", import.meta.url);

const text = (o) => JSON.stringify(o);
const load = (o) => {
  const r = pyLoads(text(o));
  if (!r.ok) throw new Error("bad json: " + text(o));
  return r.value;
};
const errOf = (e) => (e && e.pyName
  ? { ok: false, expect: null, pyName: e.pyName, message: String(e.message) }
  : { ok: false, expect: null, pyName: "?", message: String(e && e.message ? e.message : e) });

// ── 1) 静态别名表 / kg 模型 ────────────────────────────────────────────
const staticAliases = pyDumps(s.buildStaticAliases());
const kgModels = pyDumps(load(s.kgAssistantModels().map((m) => Object.fromEntries(m.keys.map((k) => [k, m.get(k)])))));

// ── 2) aliasTable ─────────────────────────────────────────────────────
const ALIAS_CASES = [
  { base: {}, cat: null },
  { base: { a: "1" }, cat: null },
  { base: { a: "1" }, cat: { b: "2" } },
  { base: { a: "1" }, cat: { a: "9", b: "2" } },
  { base: {}, cat: "not dict" },
  { base: {}, cat: [1] },
];
const aliasTable = ALIAS_CASES.map((c) => {
  const cat = c.cat === null ? null : load(c.cat);
  return {
    base: text(c.base), cat: c.cat === null ? null : text(c.cat),
    expect: pyDumps(s.aliasTable(load(c.base), cat)),
  };
});

// ── 3) matchModelCode ─────────────────────────────────────────────────
const CODE_SETS = [null, [], ["glm-5.3", "qwen3.8-max"], ["GLM-5.3"], ["a", "b"]];
const MATCH_INPUTS = ["", "glm-5.3", "GLM-5.3", "Glm-5.3", "nope", 5, 1.5, true, null, ["x"], { a: 1 }];
const matchCode = [];
for (const codes of CODE_SETS) {
  for (const v of MATCH_INPUTS) {
    const cs = codes === null ? null : new Set(codes);
    try {
      matchCode.push({ codes, input: text(v), ok: true, expect: s.matchModelCode(load(v), cs) });
    } catch (e) {
      matchCode.push({ codes, input: text(v), ...errOf(e) });
    }
  }
}

// ── 4) splitModel ─────────────────────────────────────────────────────
const STATIC_TBL = pyDumps(s.buildStaticAliases());
const CUSTOM_TBL = { "netsec-glm": "国家安全教育/glm-5.3", bad: 5, "x/y": "程序设计基础/kg-kimi" };
const SPLIT_MODELS = [
  "", "polymas", "polymas/", "/", "polymas/国家安全教育/glm-5.3",
  "polymas-openai/国家安全教育/glm-5.3",
  "国家安全教育/glm-5.3", "glm-5.3", "GLM-5.3", "netsec-glm", "a/b/c",
  "polymas/netsec-glm", 5, null,
];
const splitModel = [];
for (const [tblJson, tblName] of [[STATIC_TBL, "static"], [text(CUSTOM_TBL), "custom"]]) {
  for (const codes of [null, ["glm-5.3", "qwen3.8-max"]]) {
    for (const v of SPLIT_MODELS) {
      const tbl = pyLoads(tblJson).value;
      const cs = codes === null ? null : new Set(codes);
      try {
        splitModel.push({
          tbl: tblName, codes, input: text(v), ok: true,
          expect: s.splitModel(load(v), tbl, cs),
        });
      } catch (e) {
        splitModel.push({ tbl: tblName, codes, input: text(v), ...errOf(e) });
      }
    }
  }
}

// ── 5) resolveMatch ───────────────────────────────────────────────────
const COURSES = [
  { courseId: "c1", courseName: "网络空间安全导论", courseType: "hikeAiCourse" },
  { courseId: "c2", courseName: "高等数学I(理)", courseType: "mapCourse" },
  { courseId: "c3", courseName: "程序设计基础", courseType: "spocCourse" },
  { courseId: "c4", courseName: "思想道德与法治", courseType: "hikeAiCourse" },
  { courseId: "c5", courseName: "完全不同的课" },
  { courseId: "c6", courseName: "非 dict 课程", courseType: "hikeAiCourse" },
];
const RESOLVE_COURSES = ["", "c2", "网络空间安全导论", "安全", "网络导论", "思想道德",
  "完全不同的", "zzz", "网络安全xy", "网络xy", "我想学网络空间安全导论呀",
  "完全不同的课0123456789abcdef", 5, ["x"]];
const resolveMatch = [];
for (const course of RESOLVE_COURSES) {
  for (const cs of [COURSES, []]) {
    try {
      const r = s.resolveMatch(load(course), load(cs));
      resolveMatch.push({
        course: text(course), cs: text(cs), ok: true,
        expect: { hit: r.hit === null ? null : pyDumps(r.hit), cid: r.cid },
      });
    } catch (e) {
      resolveMatch.push({ course: text(course), cs: text(cs), ...errOf(e) });
    }
  }
}

// ── 6) resolveTarget / 7) upstreamModelCodes / 8) upstreamModels ──────
function makeIo(cfg) {
  const calls = { agent: 0, map: 0, models: 0 };
  return {
    calls,
    io: {
      agentOfCourse(cid) {
        calls.agent++;
        return load(cfg.agents && Object.prototype.hasOwnProperty.call(cfg.agents, cid)
          ? cfg.agents[cid] : null);
      },
      mapInfo(cid) {
        calls.map++;
        return load(cfg.mapInfo && Object.prototype.hasOwnProperty.call(cfg.mapInfo, cid)
          ? cfg.mapInfo[cid] : null);
      },
      models(appCode) {
        calls.models++;
        return load(cfg.models && Object.prototype.hasOwnProperty.call(cfg.models, String(appCode))
          ? cfg.models[String(appCode)] : null);
      },
    },
  };
}

const AGENTS = {
  c1: { courseId: "c1", courseName: "网络空间安全导论", appCode: "app1", kind: "old" },
  c2: { courseId: "c2", courseName: "高等数学I(理)", appCode: "app2" },
  c4: { courseId: "c4", courseName: "思想道德与法治", appCode: "app4" },
  // ⚠️ 非 dict 的 agent（Python 侧会抛 TypeError）
  c6: "x",
};
const MAPINFO = {
  c2: { mapUid: "u2", scMapUid: "s2", mapName: "高数", mapCredit: 4,
    mapClassHour: 72, mapDesc: "描述" },
};
const MODELS = {
  app1: [{ modelCode: "glm-5.3" }, { modelCode: "qwen3.8-max" }],
  app2: [{ modelCode: "doubao-seed-2.1-pro" }],
  app4: [{ modelCode: "glm-5.3" }, { modelCode: "" }, { modelCode: "kg-kimi" }],
};
const IO_CFG = { agents: AGENTS, mapInfo: MAPINFO, models: MODELS };
// ⚠️ upstreamModels / upstreamModelCodes 会遍历**全部**课程 ⇒ 把「故意非 dict」的 c6
//    去掉，否则整条路径在 c6 处就抛错，后面的去重/聚合根本跑不到。
const SAFE_CFG = { ...IO_CFG, agents: { ...AGENTS, c6: null } };

function outcome(fn, cfg = IO_CFG) {
  const { io, calls } = makeIo(cfg);
  const agents = new Map();
  try {
    const v = fn(io, agents);
    return {
      ok: true, expect: pyDumps(v), calls,
      cache: Array.from(agents.entries()).map(([k, v]) => [k, pyDumps(v)]),
    };
  } catch (e) {
    return {
      ...errOf(e), calls,
      cache: Array.from(agents.entries()).map(([k, v]) => [k, pyDumps(v)]),
    };
  }
}

const SELECT_COURSES = ["", "c1", "c2", "c3", "c6", "网络空间安全导论", "nope"];
const resolveTarget = [];
const upstreamModels = [];
for (const c of SELECT_COURSES) {
  resolveTarget.push({
    course: text(c), ...outcome((io, agents) => s.resolveTarget(load(c), load(COURSES), agents, io)),
  });
  upstreamModels.push({
    course: text(c),
    ...outcome((io, agents) => s.upstreamModels(load(c), load(COURSES), agents, io), SAFE_CFG),
  });
}

const upstreamModelCodes = [];
for (const cs of [COURSES, [COURSES[1]], [COURSES[2]], [], [COURSES[0], COURSES[2]]]) {
  try {
    const { io } = makeIo(SAFE_CFG);
    const r = s.upstreamModelCodes(load(cs), io);
    upstreamModelCodes.push({
      cs: text(cs), ok: true,
      expect: { out: Array.from(r.out), per: Array.from(r.per.entries()) },
    });
  } catch (e) {
    upstreamModelCodes.push({ cs: text(cs), ...errOf(e) });
  }
}

// ── 9) catalogAssemble ────────────────────────────────────────────────
const catalogAssemble = [];
for (const cs of [COURSES, [], null, 5]) {
  for (const codes of [["glm-5.3", "qwen3.8-max"], ["z", "a"], [], null]) {
    try {
      catalogAssemble.push({
        courses: text(cs), codes, ok: true,
        expect: pyDumps(s.catalogAssemble(load(cs), codes, 12345)),
      });
    } catch (e) {
      catalogAssemble.push({ courses: text(cs), codes, ...errOf(e) });
    }
  }
}

const doc = {
  staticAliases, kgModels, aliasTable, matchCode, splitModel,
  resolveMatch, resolveTarget, upstreamModelCodes, upstreamModels, catalogAssemble,
  // ⚠️ 存 JSON **文本**：serde_json 默认 BTreeMap 会把键排序，
  //    PyDict 的插入序是契约（kind 的 set 位置）⇒ 必须由 py_loads 还原。
  io: {
    agents: Object.fromEntries(Object.entries(AGENTS).map(([k, v]) => [k, text(v)])),
    mapInfo: Object.fromEntries(Object.entries(MAPINFO).map(([k, v]) => [k, text(v)])),
    models: Object.fromEntries(Object.entries(MODELS).map(([k, v]) => [k, text(v)])),
  },
  ioSafe: {
    agents: Object.fromEntries(Object.entries(SAFE_CFG.agents).map(([k, v]) => [k, text(v)])),
    mapInfo: Object.fromEntries(Object.entries(SAFE_CFG.mapInfo).map(([k, v]) => [k, text(v)])),
    models: Object.fromEntries(Object.entries(SAFE_CFG.models).map(([k, v]) => [k, text(v)])),
  },
  courses: COURSES,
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
    console.error("gateway_select 期望表与 TS 实现不一致（改实现或重跑 --write）");
    process.exit(1);
  }
  console.log("ok " + OUT.pathname);
} else {
  console.log(body);
}
console.error(
  "groups: aliasTable=" + aliasTable.length + " matchCode=" + matchCode.length +
  " splitModel=" + splitModel.length + " resolveMatch=" + resolveMatch.length +
  " resolveTarget=" + resolveTarget.length + " upstreamModelCodes=" + upstreamModelCodes.length +
  " upstreamModels=" + upstreamModels.length + " catalogAssemble=" + catalogAssemble.length,
);
