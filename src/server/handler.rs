//! handler —— OpenAI 兼容层的**响应外壳**（TS `src/server/handler.ts`，452 行）。
//!
//! ⭐ 核心是「请求 → 响应字节」的**纯函数**，不碰 socket ⇒ 判据能逐字节对拍。
//! ⚠️ 本文件只搬响应外壳 / 鉴权 / GET 路由 / POST 早退 / 空答复保护（判定部分）；
//!    流式状态机在 `server/stream`（尚未搬）。

use std::collections::{BTreeMap, BTreeSet};

use crate::config::Env;
use crate::gateway::presets::enrich_model_dict;
use crate::gateway::select::KG_ASSISTANT_MODELS;
use crate::openai::pydump::encode_utf8_strict;
use crate::prompt::switches::{
    broken_retry_mode_of, kimi_native_history_mode_of, proto_repair_mode_of,
};
use crate::protocol::pyjson::{
    PyDict, PyNum, PyVal, py_dumps, py_loads, py_slice, py_sorted, py_str, py_truthy,
};
use crate::protocol::pystr::py_int_strict;
use crate::server::idle::idle_reset_minutes_of;

pub type Headers = Vec<(String, String)>;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Response {
    pub status: i64,
    pub headers: Headers,
    pub body: Vec<u8>,
}

/// 网关侧能力（真实实现是 `gateway::TsGateway`；判据用桩）。
pub trait HandlerGateway {
    fn api_key(&self) -> String;
    /// Python `gw.upstream_models(course)`；TS 侧异常被 `except: pass` 吞掉。
    fn upstream_models(&mut self, course: &str) -> Result<Vec<PyVal>, String>;
    fn static_aliases(&self) -> Option<PyVal> {
        None
    }
    fn probed_aliases(&self) -> Option<(PyVal, Vec<String>)> {
        None
    }
    fn courses(&self) -> Option<Vec<PyVal>> {
        None
    }
    fn agent_of_course(&self, _cid: &str) -> Result<PyVal, String> {
        Ok(PyVal::None)
    }
    fn map_info(&self, _cid: &str) -> Result<PyVal, String> {
        Err("mapInfo 未实现".to_owned())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Request {
    pub method: String,
    pub path: String,
    pub headers: BTreeMap<String, String>,
    pub body: Vec<u8>,
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Freshness {
    pub fresh: Option<bool>,
    pub started_at_iso: String,
    pub source_newest_iso: String,
    pub stale_files: Vec<String>,
}

pub trait Deps {
    fn freshness(&self) -> Freshness;
    fn env_report(&self) -> Result<PyVal, String>;
    /// TS 的 `Deps.env`（/health 的各模式读数用）
    fn env_map(&self) -> BTreeMap<String, String> {
        BTreeMap::new()
    }
}

struct MapEnv<'a>(&'a BTreeMap<String, String>);

impl Env for MapEnv<'_> {
    fn get(&self, name: &str) -> Option<String> {
        self.0.get(name).cloned()
    }
}

/// HTTP header 查找（大小写不敏感，与 Python 的 HTTPMessage 一致）。
pub fn header_of(h: &BTreeMap<String, String>, name: &str) -> String {
    let want = name.to_lowercase();
    for (k, v) in h {
        if k.to_lowercase() == want {
            return v.clone();
        }
    }
    String::new()
}

/// header 是否存在（**存在但为空**不算缺）。
pub fn header_has(h: &BTreeMap<String, String>, name: &str) -> bool {
    let want = name.to_lowercase();
    h.keys().any(|k| k.to_lowercase() == want)
}

/// Python `_env_int(name, default)`：非法值 ⇒ 退回默认，不炸。
pub fn env_int(env: &BTreeMap<String, String>, name: &str, def: i64) -> i64 {
    let raw = env.get(name).cloned().unwrap_or_default();
    let v = raw.trim();
    if v.is_empty() {
        return def;
    }
    let body_s = v.strip_prefix(['+', '-']).unwrap_or(v);
    if body_s.is_empty() {
        return def;
    }
    let chars: Vec<char> = body_s.chars().collect();
    let mut i = 0usize;
    let mut run = 0usize;
    while i < chars.len() {
        if chars[i].is_ascii_digit() {
            run += 1;
            i += 1;
        } else if chars[i] == '_' && run > 0 && i + 1 < chars.len() && chars[i + 1].is_ascii_digit()
        {
            run = 0;
            i += 1;
        } else {
            return def;
        }
    }
    if run == 0 {
        return def;
    }
    let cleaned: String = v.chars().filter(|c| *c != '_').collect();
    match cleaned.parse::<i64>() {
        Ok(n) if n.unsigned_abs() <= (1u64 << 53) => n,
        _ => def,
    }
}

/// Python `_json(code, obj)`。
pub fn json_response(code: i64, obj: &PyVal) -> Response {
    let text = py_dumps(obj).unwrap_or_default();
    let raw = encode_utf8_strict(&text);
    Response {
        status: code,
        headers: vec![
            (
                "Content-Type".to_owned(),
                "application/json; charset=utf-8".to_owned(),
            ),
            ("Content-Length".to_owned(), raw.len().to_string()),
        ],
        body: raw,
    }
}

pub fn err_obj(message: &str, type_: Option<&str>) -> PyVal {
    let mut inner = PyDict::new();
    inner.set("message", PyVal::Str(message.to_owned()));
    if let Some(t) = type_ {
        inner.set("type", PyVal::Str(t.to_owned()));
    }
    let mut d = PyDict::new();
    d.set("error", PyVal::Dict(inner));
    PyVal::Dict(d)
}

fn not_found() -> PyVal {
    let mut d = PyDict::new();
    d.set("error", PyVal::Str("not found".to_owned()));
    PyVal::Dict(d)
}

/// Python `_check_auth()`：没设 key 就直接放行（向后兼容）。
pub fn check_auth(gw: &dyn HandlerGateway, req: &Request) -> Option<Response> {
    let key = gw.api_key();
    if key.is_empty() {
        return None;
    }
    let got = header_of(&req.headers, "Authorization").trim().to_owned();
    if got == format!("Bearer {key}") {
        return None;
    }
    Some(json_response(
        401,
        &err_obj("无效的 API key", Some("invalid_request_error")),
    ))
}

/// 缺省开；`POLYMAS_STREAM_EMPTY_GUARD=0` 回退。
pub fn stream_empty_guard_on(env: &BTreeMap<String, String>) -> bool {
    env.get("POLYMAS_STREAM_EMPTY_GUARD")
        .cloned()
        .unwrap_or_default()
        .trim()
        != "0"
}

/// Python `_fmt_stream_events(events)`：上游非答复事件压成一句（最多 4 条，截 200 码点）。
pub fn fmt_stream_events(events: &[(String, String)]) -> String {
    if events.is_empty() {
        return String::new();
    }
    let parts: Vec<String> = events
        .iter()
        .take(4)
        .map(|(kind, text)| {
            if text.is_empty() {
                kind.clone()
            } else {
                format!("{kind}={text}")
            }
        })
        .collect();
    py_slice(&parts.join("; "), 0, Some(200))
}

/// Python `_agent_lane_mode()`：off / tool-history。
pub fn agent_lane_mode(env: &BTreeMap<String, String>) -> String {
    let raw = env
        .get("POLYMAS_AGENT_LANE_MODEL")
        .cloned()
        .unwrap_or_else(|| "0".to_owned());
    let s = raw.trim().to_lowercase();
    if matches!(s.as_str(), "1" | "on" | "true" | "yes") {
        "tool-history".to_owned()
    } else {
        "off".to_owned()
    }
}

/// Python `_clean_time_mode()`：off / agent / always（未知值一律 off）。
pub fn clean_time_mode(env: &BTreeMap<String, String>) -> String {
    let s = env
        .get("POLYMAS_CLEAN_TIME")
        .cloned()
        .unwrap_or_default()
        .trim()
        .to_lowercase();
    match s.as_str() {
        "off" | "agent" | "always" | "fingerprint" => s,
        _ => "off".to_owned(),
    }
}

/// 这一轮是否按「新会话」处理（清上游 + 不渲染对话记录）。
///
/// 三个来源取或：空闲判定（已停用，保留兼容）/ `always` / `fingerprint` 的首轮。
pub fn session_reset(idle_reset: bool, ct_mode: &str, fp_new: bool) -> bool {
    idle_reset || ct_mode == "always" || (ct_mode == "fingerprint" && fp_new)
}

fn query_of(path: &str, key: &str) -> String {
    let Some(i) = path.find('?') else {
        return String::new();
    };
    let q = &path[i + 1..];
    for kv in q.split('&') {
        let (k, v) = match kv.find('=') {
            Some(eq) => (&kv[..eq], &kv[eq + 1..]),
            None => (kv, ""),
        };
        if k == key {
            return decode_uri_component(&v.replace('+', " "));
        }
    }
    String::new()
}

fn decode_uri_component(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out: Vec<u8> = Vec::new();
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok();
            if let Some(h) = hex
                && let Ok(b) = u8::from_str_radix(h, 16)
            {
                out.push(b);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

const MAP_INFO_KEYS: &[&str] = &[
    "mapUid",
    "scMapUid",
    "mapName",
    "mapCredit",
    "mapClassHour",
    "mapAttr",
];

/// GET 路由。
pub fn handle_get(gw: &mut dyn HandlerGateway, req: &Request, deps: &dyn Deps) -> Response {
    let path = req.path.split('?').next().unwrap_or("");
    if path == "/health" {
        let f = deps.freshness();
        let env = deps.env_map();
        let mut d = PyDict::new();
        d.set("status", PyVal::Str("ok".to_owned()));
        d.set(
            "code_fresh",
            match f.fresh {
                Some(b) => PyVal::Bool(b),
                None => PyVal::None,
            },
        );
        d.set("started_at", PyVal::Str(f.started_at_iso));
        d.set("source_newest", PyVal::Str(f.source_newest_iso));
        d.set(
            "stale_files",
            PyVal::List(f.stale_files.into_iter().map(PyVal::Str).collect()),
        );
        d.set("agent_lane_mode", PyVal::Str(agent_lane_mode(&env)));
        d.set("clean_time_mode", PyVal::Str(clean_time_mode(&env)));
        let me = MapEnv(&env);
        let env_map: std::collections::HashMap<String, String> =
            env.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
        d.set(
            "idle_reset_minutes",
            PyVal::Num(PyNum::new(format!("{}", idle_reset_minutes_of(&env_map)))),
        );
        d.set(
            "kimi_native_history",
            PyVal::Str(kimi_native_history_mode_of(&me).as_str().to_owned()),
        );
        d.set(
            "broken_retry",
            PyVal::Str(broken_retry_mode_of(&me).as_str().to_owned()),
        );
        d.set(
            "proto_repair",
            PyVal::Str(proto_repair_mode_of(&me).as_str().to_owned()),
        );
        return json_response(200, &PyVal::Dict(d));
    }
    if path == "/v1/models" {
        if let Some(resp) = check_auth(gw, req) {
            return resp;
        }
        let mut data: Vec<PyVal> = Vec::new();
        let mut first = PyDict::new();
        first.set("id", PyVal::Str(crate::openai::DEFAULT_MODEL_ID.to_owned()));
        first.set("object", PyVal::Str("model".to_owned()));
        first.set("owned_by", PyVal::Str("polymas".to_owned()));
        first.set("kind", PyVal::Str("default".to_owned()));
        data.push(PyVal::Dict(first));

        if let Ok(models) = gw.upstream_models("") {
            for m in models {
                let PyVal::Dict(md) = &m else {
                    continue;
                };
                let code = md.get("modelCode").cloned().unwrap_or(PyVal::None);
                if !py_truthy(&code) {
                    continue;
                }
                let mut row = PyDict::new();
                row.set("id", code);
                row.set("object", PyVal::Str("model".to_owned()));
                row.set("owned_by", PyVal::Str("polymas".to_owned()));
                row.set(
                    "display_name",
                    md.get("modelName").cloned().unwrap_or(PyVal::None),
                );
                let kind_v = md.get("kind").cloned().unwrap_or(PyVal::None);
                row.set(
                    "kind",
                    if py_truthy(&kind_v) {
                        kind_v
                    } else {
                        PyVal::Str("upstream".to_owned())
                    },
                );
                let eff = md.get("reasoningEffort").cloned().unwrap_or(PyVal::None);
                if py_truthy(&eff) {
                    let parts: Vec<PyVal> = py_str(&eff)
                        .split(',')
                        .map(|p| PyVal::Str(p.to_owned()))
                        .collect();
                    row.set("reasoning_effort", PyVal::List(parts));
                }
                let enriched = enrich_model_dict(md);
                row.set(
                    "limit",
                    enriched.get("limit").cloned().unwrap_or(PyVal::None),
                );
                row.set(
                    "capabilities",
                    enriched.get("capabilities").cloned().unwrap_or(PyVal::None),
                );
                data.push(PyVal::Dict(row));
            }
        }

        let mut courses: Vec<PyVal> = Vec::new();
        {
            let cs = gw.courses().unwrap_or_default();
            let kg_codes: Vec<String> = py_sorted(
                &KG_ASSISTANT_MODELS
                    .iter()
                    .map(|(c, _)| *c)
                    .collect::<Vec<_>>(),
            );
            for c in cs {
                let PyVal::Dict(cd) = &c else {
                    continue;
                };
                let ctype = py_str(cd.get("courseType").unwrap_or(&PyVal::None));
                let is_kg = ctype == "mapCourse";
                let mut row = PyDict::new();
                row.set("name", cd.get("courseName").cloned().unwrap_or(PyVal::None));
                row.set(
                    "courseType",
                    cd.get("courseType").cloned().unwrap_or(PyVal::None),
                );
                row.set(
                    "model_syntax",
                    PyVal::Str(format!(
                        "polymas/{}",
                        py_str(cd.get("courseName").unwrap_or(&PyVal::None))
                    )),
                );
                row.set("can_switch_model", PyVal::Bool(ctype == "hikeAiCourse"));
                row.set(
                    "kg_models",
                    if is_kg {
                        PyVal::List(kg_codes.iter().map(|s| PyVal::Str(s.clone())).collect())
                    } else {
                        PyVal::None
                    },
                );
                row.set(
                    "switch_note",
                    PyVal::Str(if is_kg {
                        "AI 学伴路可切模型（kg-*），但**不查课程知识库**；不指定模型时走 Dify 路（查课程库、模型固定）".to_owned()
                    } else {
                        String::new()
                    }),
                );
                courses.push(PyVal::Dict(row));
            }
        }

        let mut seen: BTreeSet<String> = BTreeSet::new();
        for d in &data {
            if let PyVal::Dict(dd) = d {
                seen.insert(py_str(dd.get("id").unwrap_or(&PyVal::None)));
            }
        }
        if let Some(PyVal::Dict(st)) = gw.static_aliases() {
            for (alias, target_v) in st.iter() {
                if seen.contains(alias) {
                    continue;
                }
                let target = py_str(target_v);
                let mut row = PyDict::new();
                row.set("id", PyVal::Str(alias.clone()));
                row.set("object", PyVal::Str("model".to_owned()));
                row.set("owned_by", PyVal::Str("polymas".to_owned()));
                row.set("probed", PyVal::Bool(false));
                row.set(
                    "kind",
                    PyVal::Str(
                        if target.contains('/') {
                            "combo"
                        } else {
                            "course"
                        }
                        .to_owned(),
                    ),
                );
                row.set(
                    "display_name",
                    PyVal::Str(format!("{target}（别名 {alias}）")),
                );
                data.push(PyVal::Dict(row));
                seen.insert(alias.clone());
            }
        }
        if let Some((PyVal::Dict(probed), codes)) = gw.probed_aliases() {
            let code_set: BTreeSet<String> = codes.into_iter().collect();
            for (alias, target_v) in probed.iter() {
                if seen.contains(alias) {
                    continue;
                }
                let target = py_str(target_v);
                let kind = if target.contains('/') {
                    "combo"
                } else if code_set.contains(&target) {
                    "model"
                } else {
                    "course"
                };
                let mut row = PyDict::new();
                row.set("id", PyVal::Str(alias.clone()));
                row.set("object", PyVal::Str("model".to_owned()));
                row.set("owned_by", PyVal::Str("polymas".to_owned()));
                row.set("probed", PyVal::Bool(true));
                row.set("kind", PyVal::Str(kind.to_owned()));
                row.set("display_name", PyVal::Str(format!("{target}（自动探测）")));
                data.push(PyVal::Dict(row));
                seen.insert(alias.clone());
            }
        }

        let mut out = PyDict::new();
        out.set("object", PyVal::Str("list".to_owned()));
        out.set("data", PyVal::List(data));
        out.set("polymas_courses", PyVal::List(courses));
        return json_response(200, &PyVal::Dict(out));
    }
    if path == "/polymas/models" {
        let course = query_of(&req.path, "course");
        return match gw.upstream_models(&course) {
            Ok(raw) => {
                let ms: Vec<PyVal> = raw
                    .into_iter()
                    .map(|m| match m {
                        PyVal::Dict(d) => PyVal::Dict(enrich_model_dict(&d)),
                        other => other,
                    })
                    .collect();
                let mut d = PyDict::new();
                d.set("models", PyVal::List(ms));
                json_response(200, &PyVal::Dict(d))
            }
            Err(e) => json_response(500, &err_obj(&e, None)),
        };
    }
    if path == "/polymas/courses" {
        let mut out: Vec<PyVal> = Vec::new();
        for c in gw.courses().unwrap_or_default() {
            let PyVal::Dict(d) = &c else {
                continue;
            };
            let cid = py_str(d.get("courseId").unwrap_or(&PyVal::None));
            let mut row = PyDict::new();
            row.set(
                "courseId",
                d.get("courseId").cloned().unwrap_or(PyVal::None),
            );
            row.set(
                "courseName",
                d.get("courseName").cloned().unwrap_or(PyVal::None),
            );
            row.set(
                "courseType",
                d.get("courseType").cloned().unwrap_or(PyVal::None),
            );
            row.set(
                "termName",
                d.get("termName").cloned().unwrap_or(PyVal::None),
            );
            row.set("classId", d.get("classId").cloned().unwrap_or(PyVal::None));
            let ctype = py_str(d.get("courseType").unwrap_or(&PyVal::None));
            if ctype == "mapCourse" {
                match gw.map_info(&cid) {
                    Ok(PyVal::Dict(m)) => {
                        row.set("kind", PyVal::Str("mapCourse".to_owned()));
                        let mut map = PyDict::new();
                        for k in MAP_INFO_KEYS {
                            map.set(*k, m.get(k).cloned().unwrap_or(PyVal::None));
                        }
                        row.set("map", PyVal::Dict(map));
                    }
                    Ok(_) => {
                        row.set("kind", PyVal::Str("mapCourse".to_owned()));
                        row.set("error", PyVal::Str("map_info 没有返回 dict".to_owned()));
                    }
                    Err(e) => {
                        row.set("kind", PyVal::Str("mapCourse".to_owned()));
                        row.set("error", PyVal::Str(e));
                    }
                }
            } else if ctype == "spocCourse" {
                row.set("kind", PyVal::Str("spocCourse".to_owned()));
                row.set("linkUrl", d.get("linkUrl").cloned().unwrap_or(PyVal::None));
                row.set(
                    "note",
                    PyVal::Str(
                        "翻转课：AI 在上游平台主站那侧，本账号未配置 AI 助教 ⇒ 暂不可用".to_owned(),
                    ),
                );
            } else {
                row.set("kind", PyVal::Str("hikeAiCourse".to_owned()));
                match gw.agent_of_course(&cid) {
                    Ok(a) => row.set("agent", a),
                    Err(e) => row.set("error", PyVal::Str(e)),
                }
            }
            out.push(PyVal::Dict(row));
        }
        let mut o = PyDict::new();
        o.set("courses", PyVal::List(out));
        return json_response(200, &PyVal::Dict(o));
    }
    if path == "/polymas/env" {
        return match deps.env_report() {
            Ok(v) => json_response(200, &v),
            Err(e) => json_response(500, &err_obj(&e, None)),
        };
    }
    json_response(404, &not_found())
}

// ── POST 早退 ───────────────────────────────────────────────────────────

pub struct PostEarly {
    pub resp: Option<Response>,
    /// 解析出来的请求体（早退没触发时）
    pub req: Option<PyDict>,
    /// 早退时要不要记一条 request 日志（tools 非数组那条）
    pub log_fields: Option<PyDict>,
}

pub fn handle_post_early(gw: &dyn HandlerGateway, req: &Request) -> Result<PostEarly, String> {
    if req.path != "/v1/chat/completions" {
        return Ok(PostEarly {
            resp: Some(json_response(404, &not_found())),
            req: None,
            log_fields: None,
        });
    }
    if let Some(resp) = check_auth(gw, req) {
        return Ok(PostEarly {
            resp: Some(resp),
            req: None,
            log_fields: None,
        });
    }
    let n = if header_has(&req.headers, "Content-Length") {
        match py_int_strict(&header_of(&req.headers, "Content-Length")) {
            Ok(v) => v as i64,
            Err(_) => {
                // ⚠️ 与 TS 一致：`pyIntStrict` **抛异常**（不是 400）⇒ main 的 catch 回 500
                //    `网关内部错误：invalid literal for int(): "<值>"`
                let raw = header_of(&req.headers, "Content-Length");
                return Err(format!("invalid literal for int(): {raw:?}"));
            }
        }
    } else {
        0
    };
    let raw = &req.body;
    let slice: &[u8] = if n < 0 {
        raw
    } else {
        &raw[..raw.len().min(n as usize)]
    };
    let text = match std::str::from_utf8(slice) {
        Ok(t) => t.to_owned(),
        Err(_) => {
            return Ok(PostEarly {
                resp: Some(json_response(400, &err_obj("bad json", None))),
                req: None,
                log_fields: None,
            });
        }
    };
    let parsed = match py_loads(if text.is_empty() { "{}" } else { &text }) {
        Ok(v) => v,
        Err(_) => {
            return Ok(PostEarly {
                resp: Some(json_response(400, &err_obj("bad json", None))),
                req: None,
                log_fields: None,
            });
        }
    };
    let PyVal::Dict(parsed) = parsed else {
        return Ok(PostEarly {
            resp: Some(json_response(400, &err_obj("bad json", None))),
            req: None,
            log_fields: None,
        });
    };
    let raw_tools = parsed.get("tools").cloned();
    if let Some(v) = &raw_tools
        && !matches!(v, PyVal::List(_))
    {
        let mut lf = PyDict::new();
        lf.set("status", PyVal::Num(PyNum::new("400")));
        lf.set("ok", PyVal::Num(PyNum::new("0")));
        lf.set("error", PyVal::Str("tools 必须是数组".to_owned()));
        lf.set(
            "stream",
            PyVal::Num(PyNum::new(
                if py_truthy(parsed.get("stream").unwrap_or(&PyVal::None)) {
                    "1"
                } else {
                    "0"
                },
            )),
        );
        return Ok(PostEarly {
            resp: Some(json_response(
                400,
                &err_obj("tools 必须是数组", Some("invalid_request_error")),
            )),
            req: None,
            log_fields: Some(lf),
        });
    }
    Ok(PostEarly {
        resp: None,
        req: Some(parsed),
        log_fields: None,
    })
}
