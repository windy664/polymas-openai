//! 判据：Rust 的 `catalog` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_catalog_vectors.mjs` 直接 import `src/catalog/catalog.ts` 产出。
//! tier 选路用**虚拟文件系统**（不碰真盘），调用次数与缓存内容都逐条对拍。

use std::cell::RefCell;
use std::collections::BTreeMap;

use polymas::catalog::{
    CatalogIo, CatalogPyError, CourseItem, build_combined_aliases, build_course_aliases,
    build_course_index, build_model_aliases, course_items, course_stable_key, load_tiers,
    model_tier, new_tier_cache, pick_flagship, pick_model, pinyin_initial, pinyin_initials,
    py_is_digit, py_iter, py_iter_strict, split_by_tier, split_model_code, str_of, str_or,
    strip_term, tier_file_path, truthy,
};
use polymas::config::MapEnv;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/catalog_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_catalog_vectors.mjs --write）")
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

fn list_dumps(items: &[PyVal]) -> String {
    dumps(&PyVal::List(items.to_vec()))
}

fn env_of(obj: &Value) -> MapEnv {
    let mut e = MapEnv::new();
    for (k, v) in obj.as_object().unwrap() {
        e = e.with(k, v.as_str().unwrap());
    }
    e
}

fn assert_err<T>(got: Result<T, CatalogPyError>, c: &Value, ctx: &str) {
    match got {
        Ok(_) => panic!("{ctx}：TS 抛 {} 而 Rust 成功", c["pyName"]),
        Err(e) => {
            assert_eq!(e.py_name, c["pyName"].as_str().unwrap(), "{ctx}（类名）");
            assert_eq!(e.message, c["message"].as_str().unwrap(), "{ctx}（消息）");
        }
    }
}

#[test]
fn truthy_str_matches_ts() {
    let t = table();
    for c in arr(&t, "truthy") {
        assert_eq!(
            truthy(&load(c["input"].as_str().unwrap())),
            c["expect"].as_bool().unwrap(),
            "{}",
            c["input"]
        );
    }
    for c in arr(&t, "strOf") {
        assert_eq!(
            str_of(&load(c["input"].as_str().unwrap())),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
    for c in arr(&t, "strOr") {
        assert_eq!(
            str_or(&load(c["input"].as_str().unwrap())),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn iter_matches_ts() {
    let t = table();
    for c in arr(&t, "iter") {
        let v = load(c["input"].as_str().unwrap());
        let got = py_iter(&v);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                list_dumps(&got.unwrap()),
                c["expect"].as_str().unwrap(),
                "{}",
                c["input"]
            );
        } else {
            assert_err(got, c, c["input"].as_str().unwrap());
        }
    }
    for c in arr(&t, "iterStrict") {
        let v = load(c["input"].as_str().unwrap());
        let got = py_iter_strict(&v);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                list_dumps(&got.unwrap()),
                c["expect"].as_str().unwrap(),
                "{}",
                c["input"]
            );
        } else {
            assert_err(got, c, c["input"].as_str().unwrap());
        }
    }
}

#[test]
fn digits_and_pinyin_match_ts() {
    let t = table();
    for c in arr(&t, "isDigit") {
        assert_eq!(
            py_is_digit(c["input"].as_str().unwrap()),
            c["expect"].as_bool().unwrap(),
            "{}",
            c["input"]
        );
    }
    for c in arr(&t, "pinyinInitial") {
        let s = c["input"].as_str().unwrap();
        let got = s.chars().next().map(pinyin_initial).unwrap_or_default();
        assert_eq!(got, c["expect"].as_str().unwrap(), "{s:?}");
    }
    for c in arr(&t, "pinyinInitials") {
        let s = c["input"].as_str().unwrap();
        assert_eq!(pinyin_initials(s), c["expect"].as_str().unwrap(), "{s:?}");
    }
}

#[test]
fn term_and_stable_key_match_ts() {
    let t = table();
    for c in arr(&t, "stripTerm") {
        let v = PyVal::Str(c["input"].as_str().unwrap().to_owned());
        assert_eq!(
            strip_term(&v),
            c["expect"].as_str().unwrap(),
            "{:?}",
            c["input"]
        );
    }
    for c in arr(&t, "stableKey") {
        let v = PyVal::Str(c["input"].as_str().unwrap().to_owned());
        assert_eq!(
            course_stable_key(&v),
            c["expect"].as_str().unwrap(),
            "{:?}",
            c["input"]
        );
    }
}

fn item_val(it: &CourseItem) -> PyVal {
    let mut d = PyDict::new();
    d.set("key", PyVal::Str(it.key.clone()));
    d.set("name", PyVal::Str(it.name.clone()));
    d.set("cid", PyVal::Str(it.cid.clone()));
    PyVal::Dict(d)
}

#[test]
fn course_aliases_match_ts() {
    let t = table();
    let courses = load(t["courses"].as_str().unwrap());
    match course_items(&courses) {
        Ok(items) => {
            let vals: Vec<PyVal> = items.iter().map(item_val).collect();
            assert_eq!(
                list_dumps(&vals),
                t["courseItems"]["expect"].as_str().unwrap(),
                "courseItems"
            );
        }
        Err(e) => {
            assert!(!t["courseItems"]["ok"].as_bool().unwrap(), "{e:?}");
        }
    }
    let got = build_course_aliases(&courses);
    if t["courseAliases"]["ok"].as_bool().unwrap() {
        assert_eq!(
            dumps(&PyVal::Dict(got.unwrap())),
            t["courseAliases"]["expect"].as_str().unwrap()
        );
    } else {
        assert_err(got, &t["courseAliases"], "courseAliases");
    }
    let got = build_course_index(&courses);
    if t["courseIndex"]["ok"].as_bool().unwrap() {
        assert_eq!(
            dumps(&PyVal::Dict(got.unwrap())),
            t["courseIndex"]["expect"].as_str().unwrap()
        );
    } else {
        assert_err(got, &t["courseIndex"], "courseIndex");
    }
}

#[test]
fn model_aliases_match_ts() {
    let t = table();
    for c in arr(&t, "splitModelCode") {
        let v = PyVal::Str(c["input"].as_str().unwrap().to_owned());
        let (fam, ver, vari) = split_model_code(&v);
        let want = c["expect"].as_array().unwrap();
        assert_eq!(fam, want[0].as_str().unwrap(), "{:?}", c["input"]);
        assert_eq!(ver, want[1].as_str().unwrap(), "{:?}（ver）", c["input"]);
        assert_eq!(vari, want[2].as_str().unwrap(), "{:?}（vari）", c["input"]);
    }
    for c in arr(&t, "buildModelAliases") {
        let v = load(c["input"].as_str().unwrap());
        let got = build_model_aliases(&v);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                dumps(&PyVal::Dict(got.unwrap())),
                c["expect"].as_str().unwrap(),
                "{}",
                c["input"]
            );
        } else {
            assert_err(got, c, c["input"].as_str().unwrap());
        }
    }
    for c in arr(&t, "combined") {
        let courses = load(c["courses"].as_str().unwrap());
        let codes = load(c["codes"].as_str().unwrap());
        let got = build_combined_aliases(&courses, &codes);
        let ctx = format!("{} / {}", c["courses"], c["codes"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(
                dumps(&PyVal::Dict(got.unwrap())),
                c["expect"].as_str().unwrap(),
                "{ctx}"
            );
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

// ── tier：虚拟文件系统 ────────────────────────────────────────────────

#[derive(Default)]
struct Counts {
    get: usize,
    read: usize,
}

struct Vio {
    fs: BTreeMap<String, String>,
    mtimes: BTreeMap<String, f64>,
    counts: RefCell<Counts>,
}

impl Vio {
    fn of(fs: &Value, mtimes: &Value) -> Self {
        let fs = fs
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        let mtimes = mtimes
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_f64().unwrap()))
            .collect();
        Self {
            fs,
            mtimes,
            counts: RefCell::new(Counts::default()),
        }
    }
}

impl CatalogIo for Vio {
    fn getmtime(&self, path: &str) -> Result<f64, String> {
        self.counts.borrow_mut().get += 1;
        self.mtimes
            .get(path)
            .copied()
            .ok_or_else(|| "ENOENT".to_owned())
    }
    fn read_text(&self, path: &str) -> Result<String, String> {
        self.counts.borrow_mut().read += 1;
        self.fs
            .get(path)
            .cloned()
            .ok_or_else(|| "ENOENT".to_owned())
    }
}

fn check_cache(cache: &polymas::catalog::TierCache, want: &Value, ctx: &str) {
    assert_eq!(
        cache.mtime,
        want["mtime"].as_f64().unwrap(),
        "{ctx}（mtime）"
    );
    let want_smart: Option<Vec<&str>> = want["smart"]
        .as_array()
        .map(|a| a.iter().map(|x| x.as_str().unwrap()).collect());
    assert_eq!(
        cache
            .smart
            .as_ref()
            .map(|v| v.iter().map(String::as_str).collect::<Vec<_>>()),
        want_smart,
        "{ctx}（smart）"
    );
    let want_fast: Option<Vec<&str>> = want["fast"]
        .as_array()
        .map(|a| a.iter().map(|x| x.as_str().unwrap()).collect());
    assert_eq!(
        cache
            .fast
            .as_ref()
            .map(|v| v.iter().map(String::as_str).collect::<Vec<_>>()),
        want_fast,
        "{ctx}（fast）"
    );
    assert_eq!(
        cache.swallowed,
        want["swallowed"].as_u64().unwrap() as usize,
        "{ctx}（swallowed）"
    );
}

fn list_of(v: &Value) -> Vec<&str> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_str().unwrap())
        .collect()
}

#[test]
fn tier_file_path_matches_ts() {
    let t = table();
    for c in arr(&t, "tierFilePath") {
        assert_eq!(
            tier_file_path(&env_of(&c["env"])),
            c["expect"].as_str().unwrap(),
            "{:?}",
            c["env"]
        );
    }
}

#[test]
fn load_tiers_matches_ts() {
    let t = table();
    for c in arr(&t, "loadTiers") {
        let env = env_of(&c["env"]);
        let steps = c["steps"].as_u64().unwrap() as usize;
        let mut cache = new_tier_cache();
        let mut res = (Vec::new(), Vec::new());
        let io;
        if let Some(fs0) = c.get("fs0") {
            // mtime 变化用例：第 1 次用初始状态，之后用最终状态
            let io0 = Vio::of(
                fs0,
                c["mtimes0"].as_object().map(|_| &c["mtimes0"]).unwrap(),
            );
            let _ = load_tiers(&mut cache, &env, &io0);
            io = Vio::of(&c["fs"], &c["mtimes"]);
            for _ in 1..steps {
                res = load_tiers(&mut cache, &env, &io);
            }
            let counts = io.counts.borrow();
            assert_eq!(
                counts.get as u64,
                c["expect"]["counts"]["get"].as_u64().unwrap() - io0.counts.borrow().get as u64,
                "{}（get 增量）",
                c["label"]
            );
        } else {
            io = Vio::of(&c["fs"], &c["mtimes"]);
            for _ in 0..steps {
                res = load_tiers(&mut cache, &env, &io);
            }
            let counts = io.counts.borrow();
            assert_eq!(
                counts.get,
                c["expect"]["counts"]["get"].as_u64().unwrap() as usize,
                "{}（get）",
                c["label"]
            );
            assert_eq!(
                counts.read,
                c["expect"]["counts"]["read"].as_u64().unwrap() as usize,
                "{}（read）",
                c["label"]
            );
        }
        assert_eq!(
            res.0,
            list_of(&c["expect"]["res"][0]),
            "{}（res.smart）",
            c["label"]
        );
        assert_eq!(
            res.1,
            list_of(&c["expect"]["res"][1]),
            "{}（res.fast）",
            c["label"]
        );
        check_cache(&cache, &c["expect"]["cache"], c["label"].as_str().unwrap());
    }
}

#[test]
fn tier_selection_matches_ts() {
    let t = table();
    let env = env_of(&t["tierEnv"]);
    for c in arr(&t, "modelTier") {
        let io = Vio::of(&t["tierFs"], &t["tierMtimes"]);
        let mut cache = new_tier_cache();
        let got = model_tier(&load(c["input"].as_str().unwrap()), &mut cache, &env, &io);
        assert_eq!(got, c["expect"].as_str().unwrap(), "{}", c["input"]);
        check_cache(&cache, &c["cache"], c["input"].as_str().unwrap());
    }
    for c in arr(&t, "splitByTier") {
        let io = Vio::of(&t["tierFs"], &t["tierMtimes"]);
        let mut cache = new_tier_cache();
        let got = split_by_tier(&load(c["input"].as_str().unwrap()), &mut cache, &env, &io);
        if c["ok"].as_bool().unwrap() {
            let (s, f) = got.unwrap();
            assert_eq!(
                list_dumps(&s),
                c["expect"][0].as_str().unwrap(),
                "{}",
                c["input"]
            );
            assert_eq!(
                list_dumps(&f),
                c["expect"][1].as_str().unwrap(),
                "{}",
                c["input"]
            );
        } else {
            assert_err(got, c, c["input"].as_str().unwrap());
        }
        check_cache(&cache, &c["cache"], c["input"].as_str().unwrap());
    }
    for c in arr(&t, "pickModel") {
        let codes = load(c["codes"].as_str().unwrap());
        let pri = c["pri"].as_str().map(load);
        let got = pick_model(&codes, pri.as_ref());
        let ctx = format!("{} / {}", c["codes"], c["pri"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(dumps(&got.unwrap()), c["expect"].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
    for c in arr(&t, "pickFlagship") {
        let codes = load(c["codes"].as_str().unwrap());
        let got = pick_flagship(&codes);
        let ctx = c["codes"].as_str().unwrap().to_owned();
        if c["ok"].as_bool().unwrap() {
            assert_eq!(dumps(&got.unwrap()), c["expect"].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
    // newTierCache 初值
    let c0 = new_tier_cache();
    assert_eq!(c0.mtime, 0.0);
    assert_eq!(c0.smart, None);
    assert_eq!(c0.fast, None);
    assert_eq!(c0.swallowed, 0);
}
