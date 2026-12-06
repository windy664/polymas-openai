// tools/ts_discover_probe.mjs —— 真上游冒烟的「凭证验活 + 选课 + 选模型」探针
//
// ⭐ 2026-12-06：顶替原 tools/ci_smoke.py 的 discover()（它 import polymas_openai 拿凭证与课程）。
//   Python 网关已删除 ⇒ 这里直接用 TS 侧同一套实现（configFromEnv / loadCredentials /
//   credentialsValid / TsGateway.warmup），保证冒烟测的**就是生产在跑的那份代码**。
//
// ⭐ 只读上游目录接口（课程 / 学伴 / 模型清单）⇒ **不建会话**（课代表侧无删除 API）。
// ⭐ stdout 只有一行 JSON；诊断全部走 stderr。
//
// 退出码：0 = 正常；3 = 凭证作废（上游 401）；4 = 拿不到凭证；1 = 其它异常。
import { configFromEnv } from "../src/upstream/config.ts";
import { loadCredentials, isCredentialsError } from "../src/upstream/creds.ts";
import { credentialsValid } from "../src/upstream/refresh.ts";
import { nodePost } from "../src/gateway/upstreamclient.ts";
import { TsGateway } from "../src/gateway/gateway.ts";
import { PyDict } from "../src/protocol/pyjson.ts";
import { pyStr } from "../src/prompt/pystr.ts";

const env = process.env;
const out = {
  ok: false,
  cred_source: "",
  cred_valid: false,
  courses: [],
  codes_by_course: {},
  errors: [],
};

function emit(code) {
  process.stdout.write(JSON.stringify(out) + "\n");
  process.exit(code);
}

try {
  const cfg = configFromEnv(env);
  try {
    loadCredentials(cfg, {});
  } catch (e) {
    if (isCredentialsError(e)) {
      out.error = "credentials_missing";
      out.message = String(e && e.message ? e.message : e);
      emit(4);
    }
    throw e;
  }
  out.cred_source = cfg.credSource;

  const valid = await credentialsValid(cfg, nodePost);
  out.cred_valid = valid;
  if (!valid) {
    out.error = "auth_expired";
    emit(3);
  }

  // ⚠️ 不开 enableRefresh：CI 里没有 sidecar，凭证作废就该响亮失败（不是偷偷换发）
  const gw = new TsGateway(cfg, { env });
  await gw.warmup();

  for (const c of gw.courses()) {
    if (!(c instanceof PyDict)) continue;
    const name = pyStr(c.get("courseName"));
    const type = pyStr(c.get("courseType"));
    out.courses.push({ name, type });
    // ⚠️ 图谱课（mapCourse）取模型码要走 io.mapInfo ⇒ TS 侧**尚未移植**（抛
    //    NotImplementedUpstreamError）⇒ 这里**跳过**，否则一门图谱课就把整个
    //    选课流程带崩（2026-12-06 CI 实测踩到）。
    if (type === "mapCourse") {
      out.codes_by_course[name] = [];
      continue;
    }
    const codes = [];
    try {
      for (const m of gw.upstreamModels(name)) {
        if (!(m instanceof PyDict)) continue;
        const code = pyStr(m.get("modelCode"));
        if (code) codes.push(code);
      }
    } catch (e) {
      // 纪律③：不静默 —— 记进 errors，但不让单门课把整个选课流程带崩
      out.errors.push({ course: name, error: String(e && e.message ? e.message : e) });
    }
    out.codes_by_course[name] = codes;
  }
  out.ok = true;
  emit(0);
} catch (e) {
  out.error = "exception";
  out.message = String(e && e.message ? e.message : e);
  emit(1);
}