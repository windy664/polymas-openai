//! 判据：Rust 的 `server/handler` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_server_handler_vectors.mjs` 直接 import
//! `src/server/handler.ts` 产出；网关与 deps 全部脚本化。

use std::collections::BTreeMap;

use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use polymas::server::handler::{
    Deps, Freshness, HandlerGateway, Request, Response, agent_lane_mode, check_auth,
    clean_time_mode, env_int, fmt_stream_events, handle_get, handle_post_early, header_has,
    header_of, json_response, stream_empty_guard_on,
};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/server_handler_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_server_handler_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn load(text: &str) -> PyVal {
    py_loads(text).unwrap_or_else(|e| panic!("判据输入应能解析：{text:?}：{e:?}"))
}

fn dumps(v: &PyVal) -> String {
    py_dumps(v).expect("dumps 不该失败")
}

fn headers_of(v: &Value) -> BTreeMap<String, String> {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, x)| (k.clone(), x.as_str().unwrap().to_owned()))
        .collect()
}

fn body_of(v: &Value) -> Vec<u8> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_u64().unwrap() as u8)
        .collect()
}

#[derive(Default)]
struct StubGw {
    api_key: String,
    models: Vec<PyVal>,
    upstream_err: bool,
    static_aliases: Option<PyVal>,
    probed: Option<(PyVal, Vec<String>)>,
    courses: Option<Vec<PyVal>>,
    agents: BTreeMap<String, PyVal>,
    agent_err: bool,
    map_info_data: BTreeMap<String, PyVal>,
    map_err: bool,
}

impl HandlerGateway for StubGw {
    fn api_key(&self) -> String {
        self.api_key.clone()
    }
    fn upstream_models(&mut self, _course: &str) -> Result<Vec<PyVal>, String> {
        if self.upstream_err {
            return Err("upstream boom".into());
        }
        Ok(self.models.clone())
    }
    fn static_aliases(&self) -> Option<PyVal> {
        self.static_aliases.clone()
    }
    fn probed_aliases(&self) -> Option<(PyVal, Vec<String>)> {
        self.probed.clone()
    }
    fn courses(&self) -> Option<Vec<PyVal>> {
        self.courses.clone()
    }
    fn agent_of_course(&self, cid: &str) -> Result<PyVal, String> {
        if self.agent_err {
            return Err("agent boom".into());
        }
        Ok(self.agents.get(cid).cloned().unwrap_or(PyVal::None))
    }
    fn map_info(&self, cid: &str) -> Result<PyVal, String> {
        if self.map_err {
            return Err("map boom".into());
        }
        Ok(self.map_info_data.get(cid).cloned().unwrap_or(PyVal::None))
    }
}

struct StubDeps {
    fresh: Freshness,
    env: BTreeMap<String, String>,
    env_report: Result<PyVal, String>,
}

impl Deps for StubDeps {
    fn freshness(&self) -> Freshness {
        self.fresh.clone()
    }
    fn env_report(&self) -> Result<PyVal, String> {
        self.env_report.clone()
    }
    fn env_map(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

fn gw_of(cfg: &Value) -> StubGw {
    let mut gw = StubGw {
        api_key: cfg["apiKey"].as_str().unwrap_or("").to_owned(),
        upstream_err: cfg["upstreamErr"].as_bool().unwrap_or(false),
        ..Default::default()
    };
    if let Some(models) = cfg["models"].as_array() {
        gw.models = models.iter().map(|m| load(m.as_str().unwrap())).collect();
    }
    if cfg["hasStatic"].as_bool().unwrap_or(false) {
        gw.static_aliases = Some(load(cfg["staticAliases"].as_str().unwrap()));
    }
    if cfg["hasProbed"].as_bool().unwrap_or(false) {
        let p = &cfg["probed"];
        gw.probed = Some((
            load(p["aliases"].as_str().unwrap()),
            p["codes"]
                .as_array()
                .unwrap()
                .iter()
                .map(|x| x.as_str().unwrap().to_owned())
                .collect(),
        ));
    }
    if cfg["hasCourses"].as_bool().unwrap_or(false) {
        // ⚠️ 存的是 pyDumps 文本 ⇒ 只解一次（to_string 会二次编码成字符串）
        let v = load(cfg["courses"].as_str().unwrap());
        gw.courses = match v {
            PyVal::List(l) => Some(l),
            _ => Some(Vec::new()),
        };
    }
    if cfg["hasAgents"].as_bool().unwrap_or(false) {
        gw.agent_err = cfg["agentErr"].as_bool().unwrap_or(false);
        if let Some(map) = cfg["agents"].as_object() {
            for (k, v) in map {
                gw.agents.insert(k.clone(), load(&v.to_string()));
            }
        }
    }
    if cfg["hasMap"].as_bool().unwrap_or(false) {
        gw.map_err = cfg["mapErr"].as_bool().unwrap_or(false);
        if let Some(map) = cfg["mapInfoData"].as_object() {
            for (k, v) in map {
                gw.map_info_data.insert(k.clone(), load(&v.to_string()));
            }
        }
    }
    gw
}

fn deps_of(cfg: &Value) -> StubDeps {
    let fresh = if let Some(f) = cfg.get("fresh").filter(|v| v.is_object()) {
        Freshness {
            fresh: f["fresh"].as_bool(),
            started_at_iso: f["started_at_iso"].as_str().unwrap().to_owned(),
            source_newest_iso: f["source_newest_iso"].as_str().unwrap().to_owned(),
            stale_files: f["stale_files"]
                .as_array()
                .unwrap()
                .iter()
                .map(|x| x.as_str().unwrap().to_owned())
                .collect(),
        }
    } else {
        Freshness {
            fresh: None,
            started_at_iso: "s".into(),
            source_newest_iso: "n".into(),
            stale_files: Vec::new(),
        }
    };
    let env = cfg["env"]
        .as_object()
        .map(|o| {
            o.iter()
                .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
                .collect()
        })
        .unwrap_or_default();
    let env_report = if cfg["envErr"].as_bool().unwrap_or(false) {
        Err("env boom".to_owned())
    } else {
        Ok(load(&cfg["envReport"].to_string()))
    };
    StubDeps {
        fresh,
        env,
        env_report,
    }
}

fn resp_eq(got: &Response, want: &Value, ctx: &str) {
    assert_eq!(
        got.status,
        want["status"].as_i64().unwrap(),
        "{ctx}（status）"
    );
    let want_headers: Vec<(String, String)> = want["headers"]
        .as_array()
        .unwrap()
        .iter()
        .map(|p| {
            let a = p.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
            )
        })
        .collect();
    assert_eq!(got.headers, want_headers, "{ctx}（headers）");
    assert_eq!(
        String::from_utf8_lossy(&got.body),
        want["body"].as_str().unwrap(),
        "{ctx}（body）"
    );
}

fn req_of(r: &Value) -> Request {
    Request {
        method: r["method"].as_str().unwrap_or("GET").to_owned(),
        path: r["path"].as_str().unwrap().to_owned(),
        headers: r.get("headers").map(headers_of).unwrap_or_default(),
        body: r.get("body").map(body_of).unwrap_or_default(),
    }
}

#[test]
fn helpers_match_ts() {
    let t = table();
    let cases = arr(&t, "headerOf");
    assert!(!cases.is_empty());
    for c in cases {
        assert_eq!(
            header_of(&headers_of(&c["headers"]), c["name"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
    for c in arr(&t, "headerHas") {
        assert_eq!(
            header_has(&headers_of(&c["headers"]), c["name"].as_str().unwrap()),
            c["expect"].as_bool().unwrap()
        );
    }
    for c in arr(&t, "envInt") {
        let env = headers_of(&c["env"]);
        assert_eq!(
            env_int(
                &env,
                c["name"].as_str().unwrap(),
                c["def"].as_i64().unwrap()
            ),
            c["expect"].as_i64().unwrap(),
            "{} / {}",
            c["env"],
            c["name"]
        );
    }
    for c in arr(&t, "jsonResponse") {
        let out = json_response(
            c["code"].as_i64().unwrap(),
            &load(c["input"].as_str().unwrap()),
        );
        resp_eq(&out, &c["expect"], "jsonResponse");
    }
    for c in arr(&t, "checkAuth") {
        let gw = gw_of(&serde_json::json!({ "apiKey": c["key"] }));
        let r = check_auth(
            &gw,
            &req_of(&serde_json::json!({ "path": "/v1/models", "headers": c["headers"] })),
        );
        match c["expect"].as_str() {
            None => assert!(r.is_none()),
            Some(_) => assert_eq!(r.unwrap().status, 401),
        }
    }
    for c in arr(&t, "streamEmptyGuardOn") {
        assert_eq!(
            stream_empty_guard_on(&headers_of(&c["env"])),
            c["expect"].as_bool().unwrap()
        );
    }
    for c in arr(&t, "lane") {
        assert_eq!(
            agent_lane_mode(&headers_of(&c["env"])),
            c["expect"].as_str().unwrap()
        );
    }
    for c in arr(&t, "clean") {
        assert_eq!(
            clean_time_mode(&headers_of(&c["env"])),
            c["expect"].as_str().unwrap()
        );
    }
    for c in arr(&t, "fmtEvents") {
        let v: Value = serde_json::from_str(c["input"].as_str().unwrap()).unwrap();
        let pairs: Vec<(String, String)> = v
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let a = p.as_array().unwrap();
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        assert_eq!(fmt_stream_events(&pairs), c["expect"].as_str().unwrap());
    }
}

#[test]
fn handle_get_matches_ts() {
    let t = table();
    for c in arr(&t, "handleGet") {
        let mut gw = gw_of(&c["gw"]);
        let deps = deps_of(&c["deps"]);
        let resp = handle_get(&mut gw, &req_of(&c["req"]), &deps);
        resp_eq(&resp, &c["expect"], c["label"].as_str().unwrap());
    }
}

#[test]
fn handle_post_early_matches_ts() {
    let t = table();
    for c in arr(&t, "handlePostEarly") {
        let gw = gw_of(&serde_json::json!({ "apiKey": c["apiKey"] }));
        let req = Request {
            method: "POST".into(),
            path: c["path"].as_str().unwrap().to_owned(),
            headers: headers_of(&c["headers"]),
            body: body_of(&c["body"]),
        };
        let out = handle_post_early(&gw, &req).expect("这份 fixture 不含非法 Content-Length");
        let want = &c["expect"];
        match want["resp"].as_object() {
            None => assert!(out.resp.is_none(), "{}", c["label"]),
            Some(_) => resp_eq(
                out.resp.as_ref().unwrap(),
                &want["resp"],
                c["label"].as_str().unwrap(),
            ),
        }
        match want["req"].as_str() {
            None => assert!(out.req.is_none(), "{}", c["label"]),
            Some(w) => assert_eq!(
                dumps(&PyVal::Dict(out.req.unwrap())),
                w,
                "{}（req）",
                c["label"]
            ),
        }
        match want["logFields"].as_str() {
            None => assert!(out.log_fields.is_none(), "{}", c["label"]),
            Some(w) => assert_eq!(
                dumps(&PyVal::Dict(out.log_fields.unwrap())),
                w,
                "{}（logFields）",
                c["label"]
            ),
        }
    }
}
