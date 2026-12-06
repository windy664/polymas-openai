// tools/ts_courses_probe.mjs —— /polymas/courses 端点的离线探针（判据 tools/test_courses_endpoint.py 驱动）
//
// ⭐ 零网络、零副作用：网关是**内存桩**（courses / agentOfCourse / mapInfo 全部注入）。
// ⭐ 返回**响应体原文**，由判据用 json.loads 解析后与硬编码期望比对。
import { PyDict, PyNum } from "../src/protocol/pyjson.ts";
import { handleGet } from "../src/server/handler.ts";

function dict(entries) {
  const d = new PyDict();
  for (const [k, v] of Object.entries(entries)) d.set(k, v);
  return d;
}
const num = (n) => new PyNum(String(n));

const deps = {
  env: {},
  freshness: () => ({ fresh: null, started_at_iso: "", source_newest_iso: "", stale_files: [] }),
  envReport: () => new PyDict(),
};

function call(name, gw, path, headers) {
  try {
    const r = handleGet(gw, { method: "GET", path, headers: headers || {}, body: new Uint8Array(0) }, deps);
    return { scenario: name, threw: false, status: r.status, body: Buffer.from(r.body).toString("utf8") };
  } catch (e) {
    return { scenario: name, threw: true, status: 0, body: "", err: String(e && e.message ? e.message : e) };
  }
}

const AGENT = dict({ appCode: "APP1", appName: "学伴", appType: "x", isV5: true, friendNid: "N1" });
const C_HIKE = dict({ courseId: num(101), courseName: "测试课", courseType: "hikeAiCourse", termName: "2026秋", classId: "C1" });
const C_MAP = dict({ courseId: "202", courseName: "图谱课", courseType: "mapCourse", termName: "2026秋", classId: "C2" });
const C_SPOC = dict({ courseId: num(303), courseName: "翻转课", courseType: "spocCourse", termName: "2026秋", classId: "C3", linkUrl: "https://x" });

const base = {
  apiKey: () => "",
  upstreamModels: () => [],
};

const out = [];

// A 三种课型：学伴有 / 图谱课 mapInfo 抛（TS 未搬）/ 翻转课
out.push(call("three_kinds", Object.assign({}, base, {
  courses: () => [C_HIKE, C_MAP, C_SPOC],
  agentOfCourse: (cid) => (cid === "101" ? AGENT : null),
  mapInfo: () => { throw new Error("图谱课 MapCourse 客户端"); },
}), "/polymas/courses"));

// B agentOfCourse 抛 ⇒ kind 已在、error 有、**没有 agent 键**
out.push(call("agent_throws", Object.assign({}, base, {
  courses: () => [C_HIKE],
  agentOfCourse: () => { throw new Error("上游 500"); },
}), "/polymas/courses"));

// C mapInfo 成功（只给部分键）⇒ map 里缺的键是 null，且**没有 error**
out.push(call("map_ok", Object.assign({}, base, {
  courses: () => [C_MAP],
  mapInfo: () => dict({ mapUid: "M1", scMapUid: "S1", mapName: "图谱" }),
}), "/polymas/courses"));

// D 诊断端点**不校验 auth**（Python 现状）；对照：/v1/models 要校验
const keyed = Object.assign({}, base, {
  apiKey: () => "KEY",
  courses: () => [C_HIKE],
  agentOfCourse: () => AGENT,
});
out.push(call("diag_no_auth", keyed, "/polymas/courses", {}));
out.push(call("v1models_needs_auth", keyed, "/v1/models", {}));

// E courses() 抛 ⇒ 整个请求抛（**不许静默返回空清单**）
out.push(call("courses_throws", Object.assign({}, base, {
  courses: () => { throw new Error("上游课程接口挂了"); },
}), "/polymas/courses"));

// F 回归：未知路径仍 404
out.push(call("unknown_path", Object.assign({}, base, { courses: () => [] }), "/polymas/nope"));

process.stdout.write(JSON.stringify(out) + "\n");
