//! 判据：Rust 的 `gateway/select` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_select_vectors.mjs` 直接 import
//! `src/gateway/select.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};

use polymas::gateway::select::{
    MatchResult, SelectIo, UpstreamCodes, alias_table, build_static_aliases, catalog_assemble,
    kg_assistant_models, match_model_code, resolve_match, resolve_target, split_model,
    upstream_model_codes, upstream_models,
};
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/gateway_select_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_gateway_select_vectors.mjs --write）")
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

fn dict_of(v: PyVal) -> PyDict {
    match v {
        PyVal::Dict(d) => d,
        other => panic!("应是 dict：{other:?}"),
    }
}

fn codes_of(v: &Value) -> Option<BTreeSet<String>> {
    v.as_array()
        .map(|a| a.iter().map(|x| x.as_str().unwrap().to_owned()).collect())
}

#[derive(Default)]
struct Calls {
    agent: usize,
    map: usize,
    models: usize,
}

struct Io {
    agents: BTreeMap<String, PyVal>,
    map_info: BTreeMap<String, PyVal>,
    models: BTreeMap<String, PyVal>,
    calls: RefCell<Calls>,
}

impl SelectIo for Io {
    fn agent_of_course(&self, cid: &str) -> PyVal {
        self.calls.borrow_mut().agent += 1;
        self.agents.get(cid).cloned().unwrap_or(PyVal::None)
    }
    fn map_info(&self, cid: &str) -> Result<PyVal, polymas::catalog::CatalogPyError> {
        self.calls.borrow_mut().map += 1;
        Ok(self.map_info.get(cid).cloned().unwrap_or(PyVal::None))
    }
    fn models(&self, app_code: &PyVal) -> PyVal {
        self.calls.borrow_mut().models += 1;
        let key = polymas::catalog::str_of(app_code);
        self.models.get(&key).cloned().unwrap_or(PyVal::None)
    }
}

fn io_of(t: &Value) -> Io {
    io_of_key(t, "io")
}

fn io_of_key(t: &Value, key: &str) -> Io {
    let io = &t[key];
    let mut agents = BTreeMap::new();
    for (k, v) in io["agents"].as_object().unwrap() {
        agents.insert(k.clone(), load(v.as_str().unwrap()));
    }
    let mut map_info = BTreeMap::new();
    for (k, v) in io["mapInfo"].as_object().unwrap() {
        map_info.insert(k.clone(), load(v.as_str().unwrap()));
    }
    let mut models = BTreeMap::new();
    for (k, v) in io["models"].as_object().unwrap() {
        models.insert(k.clone(), load(v.as_str().unwrap()));
    }
    Io {
        agents,
        map_info,
        models,
        calls: RefCell::new(Calls::default()),
    }
}

fn assert_err<T>(got: Result<T, polymas::catalog::CatalogPyError>, c: &Value, ctx: &str) {
    match got {
        Ok(_) => panic!("{ctx}：TS 抛 {} 而 Rust 成功", c["pyName"]),
        Err(e) => {
            assert_eq!(e.py_name, c["pyName"].as_str().unwrap(), "{ctx}（类名）");
            assert_eq!(e.message, c["message"].as_str().unwrap(), "{ctx}（消息）");
        }
    }
}

#[test]
fn static_tables_match_ts() {
    let t = table();
    assert_eq!(
        py_dumps(&PyVal::Dict(build_static_aliases())).unwrap(),
        t["staticAliases"].as_str().unwrap()
    );
    let models = PyVal::List(kg_assistant_models());
    assert_eq!(py_dumps(&models).unwrap(), t["kgModels"].as_str().unwrap());
}

#[test]
fn alias_table_matches_ts() {
    let t = table();
    for c in arr(&t, "aliasTable") {
        let base = dict_of(load(c["base"].as_str().unwrap()));
        let cat = c["cat"].as_str().map(load);
        let got = alias_table(&base, cat.as_ref());
        assert_eq!(
            py_dumps(&PyVal::Dict(got)).unwrap(),
            c["expect"].as_str().unwrap(),
            "{} / {}",
            c["base"],
            c["cat"]
        );
    }
}

#[test]
fn match_model_code_matches_ts() {
    let t = table();
    for c in arr(&t, "matchCode") {
        let s = load(c["input"].as_str().unwrap());
        let codes = codes_of(&c["codes"]);
        let got = match_model_code(&s, codes.as_ref());
        let ctx = format!("{} / {}", c["input"], c["codes"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.unwrap(), c["expect"].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

#[test]
fn split_model_matches_ts() {
    let t = table();
    let static_tbl = dict_of(load(t["staticAliases"].as_str().unwrap()));
    for c in arr(&t, "splitModel") {
        let tbl = if c["tbl"].as_str().unwrap() == "static" {
            static_tbl.clone()
        } else {
            // custom 表在生成器里内联：从任一 static 之外重建
            let mut d = PyDict::new();
            d.set("netsec-glm", PyVal::Str("国家安全教育/glm-5.3".to_owned()));
            d.set(
                "bad",
                PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
            );
            d.set("x/y", PyVal::Str("程序设计基础/kg-kimi".to_owned()));
            d
        };
        let s = load(c["input"].as_str().unwrap());
        let codes = codes_of(&c["codes"]);
        let got = split_model(&s, &tbl, codes.as_ref());
        let ctx = format!("{} / {}", c["input"], c["tbl"]);
        if c["ok"].as_bool().unwrap() {
            let want = c["expect"].as_array().unwrap();
            let (a, b) = got.unwrap();
            assert_eq!(a, want[0].as_str().unwrap(), "{ctx}");
            assert_eq!(b, want[1].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

#[test]
fn resolve_match_matches_ts() {
    let t = table();
    for c in arr(&t, "resolveMatch") {
        let course = load(c["course"].as_str().unwrap());
        let cs = load(c["cs"].as_str().unwrap());
        let got = resolve_match(&course, &cs);
        let ctx = format!("{} / {}", c["course"], c["cs"]);
        if c["ok"].as_bool().unwrap() {
            let MatchResult { hit, cid } = got.unwrap();
            match c["expect"]["hit"].as_str() {
                None => assert!(hit.is_none(), "{ctx}"),
                Some(w) => assert_eq!(py_dumps(&hit.unwrap()).unwrap(), w, "{ctx}"),
            }
            assert_eq!(cid, c["expect"]["cid"].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

fn check_cache(agents: &BTreeMap<String, PyDict>, want: &Value, ctx: &str) {
    let want = want.as_array().unwrap();
    assert_eq!(agents.len(), want.len(), "{ctx}（缓存条数）");
    for pair in want {
        let p = pair.as_array().unwrap();
        let cid = p[0].as_str().unwrap();
        let got = agents
            .get(cid)
            .unwrap_or_else(|| panic!("{ctx}：缓存缺 {cid}"));
        assert_eq!(
            py_dumps(&PyVal::Dict(got.clone())).unwrap(),
            p[1].as_str().unwrap(),
            "{ctx}（{cid}）"
        );
    }
}

fn check_calls(io: &Io, want: &Value, ctx: &str) {
    let calls = io.calls.borrow();
    assert_eq!(
        calls.agent,
        want["agent"].as_u64().unwrap() as usize,
        "{ctx}（agent 调用次数）"
    );
    assert_eq!(
        calls.map,
        want["map"].as_u64().unwrap() as usize,
        "{ctx}（map 调用次数）"
    );
    assert_eq!(
        calls.models,
        want["models"].as_u64().unwrap() as usize,
        "{ctx}（models 调用次数）"
    );
}

#[test]
fn resolve_target_matches_ts() {
    let t = table();
    let courses = load(&t["courses"].to_string());
    for c in arr(&t, "resolveTarget") {
        let course = load(c["course"].as_str().unwrap());
        let io = io_of(&t);
        let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
        let got = resolve_target(&course, &courses, &mut agents, &io);
        let ctx = c["course"].as_str().unwrap().to_owned();
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                py_dumps(&PyVal::Dict(got.unwrap())).unwrap(),
                c["expect"].as_str().unwrap(),
                "{ctx}"
            );
        } else {
            assert_err(got, c, &ctx);
        }
        check_calls(&io, &c["calls"], &ctx);
        check_cache(&agents, &c["cache"], &ctx);
    }
}

#[test]
fn upstream_model_codes_matches_ts() {
    let t = table();
    for c in arr(&t, "upstreamModelCodes") {
        let cs = load(c["cs"].as_str().unwrap());
        let io = io_of_key(&t, "ioSafe");
        let got = upstream_model_codes(&cs, &io);
        let ctx = c["cs"].as_str().unwrap().to_owned();
        if c["ok"].as_bool().unwrap() {
            let UpstreamCodes { out, per } = got.unwrap();
            let want = &c["expect"];
            let want_out: Vec<&str> = want["out"]
                .as_array()
                .unwrap()
                .iter()
                .map(|x| x.as_str().unwrap())
                .collect();
            assert_eq!(out, want_out, "{ctx}");
            let want_per = want["per"].as_array().unwrap();
            assert_eq!(per.len(), want_per.len(), "{ctx}（per 条数）");
            for pair in want_per {
                let p = pair.as_array().unwrap();
                let name = p[0].as_str().unwrap();
                let want_arr: Vec<&str> = p[1]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|x| x.as_str().unwrap())
                    .collect();
                let got_arr = per
                    .iter()
                    .find(|(k, _)| k == name)
                    .map(|(_, v)| v.clone())
                    .unwrap_or_default();
                assert_eq!(got_arr, want_arr, "{ctx}（{name}）");
            }
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

#[test]
fn upstream_models_matches_ts() {
    let t = table();
    let courses = load(&t["courses"].to_string());
    for c in arr(&t, "upstreamModels") {
        let course = load(c["course"].as_str().unwrap());
        let io = io_of_key(&t, "ioSafe");
        let mut agents: BTreeMap<String, PyDict> = BTreeMap::new();
        let got = upstream_models(&course, &courses, &mut agents, &io);
        let ctx = c["course"].as_str().unwrap().to_owned();
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                py_dumps(&PyVal::List(got.unwrap())).unwrap(),
                c["expect"].as_str().unwrap(),
                "{ctx}"
            );
        } else {
            assert_err(got, c, &ctx);
        }
        check_calls(&io, &c["calls"], &ctx);
        check_cache(&agents, &c["cache"], &ctx);
    }
}

#[test]
fn catalog_assemble_matches_ts() {
    let t = table();
    for c in arr(&t, "catalogAssemble") {
        let courses = load(c["courses"].as_str().unwrap());
        let codes: Option<Vec<String>> = c["codes"]
            .as_array()
            .map(|a| a.iter().map(|x| x.as_str().unwrap().to_owned()).collect());
        let got = catalog_assemble(&courses, codes.as_deref(), 12345.0);
        let ctx = format!("{} / {}", c["courses"], c["codes"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                py_dumps(&PyVal::Dict(got)).unwrap(),
                c["expect"].as_str().unwrap(),
                "{ctx}"
            );
        } else {
            panic!("{ctx}：TS 抛异常而 Rust 的 catalogAssemble 不抛");
        }
    }
}
