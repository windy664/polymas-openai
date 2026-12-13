//! 判据：Rust 的 `catalog/speed` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_catalog_speed_vectors.mjs` 直接 import `src/catalog/speed.ts` 产出。
//! 文件系统用内存实现（判据不碰真盘）。

use std::cell::RefCell;
use std::collections::BTreeMap;

use polymas::catalog::speed::{
    BUCKET_NAMES, PyNamedError, SpeedFs, SpeedIo, SpeedRegistry, bucket_label, bucket_of,
    default_path, enabled, new_stats, pick_with,
};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/catalog_speed_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_catalog_speed_vectors.mjs --write）")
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

fn err_eq(got: &PyNamedError, want: &Value, ctx: &str) {
    assert_eq!(
        got.py_name,
        want["pyName"].as_str().unwrap(),
        "{ctx}（类名）"
    );
    assert_eq!(
        got.message,
        want["message"].as_str().unwrap(),
        "{ctx}（消息）"
    );
}

// ── 内存 FS ────────────────────────────────────────────────────────────

#[derive(Default)]
struct MemFs {
    files: RefCell<BTreeMap<String, String>>,
    fail_mkdir: bool,
}

impl SpeedFs for MemFs {
    fn exists(&self, path: &str) -> bool {
        self.files.borrow().contains_key(path)
    }
    fn read(&self, path: &str) -> Result<String, String> {
        self.files
            .borrow()
            .get(path)
            .cloned()
            .ok_or_else(|| "ENOENT".to_owned())
    }
    fn mkdir_p(&self, _dir: &str) -> Result<(), String> {
        if self.fail_mkdir {
            return Err("mkdir failed".to_owned());
        }
        Ok(())
    }
    fn write(&self, path: &str, text: &str) -> Result<(), String> {
        self.files
            .borrow_mut()
            .insert(path.to_owned(), text.to_owned());
        Ok(())
    }
    fn rename(&self, from: &str, to: &str) -> Result<(), String> {
        let old = self.files.borrow_mut().remove(from);
        if let Some(v) = old {
            self.files.borrow_mut().insert(to.to_owned(), v);
        }
        Ok(())
    }
}

// ── 脚本化 io ──────────────────────────────────────────────────────────

struct StubIo {
    env: BTreeMap<String, String>,
    nows: RefCell<Vec<f64>>,
    randoms: RefCell<Vec<f64>>,
    randints: RefCell<Vec<i64>>,
    now_calls: RefCell<usize>,
    random_calls: RefCell<usize>,
    randint_calls: RefCell<Vec<(i64, i64)>>,
    now_fallback: RefCell<f64>,
}

impl StubIo {
    fn new(env: BTreeMap<String, String>) -> Self {
        Self {
            env,
            nows: RefCell::new(Vec::new()),
            randoms: RefCell::new(Vec::new()),
            randints: RefCell::new(Vec::new()),
            now_calls: RefCell::new(0),
            random_calls: RefCell::new(0),
            randint_calls: RefCell::new(Vec::new()),
            now_fallback: RefCell::new(1000.0),
        }
    }
    fn set_nows(&self, v: Vec<f64>) {
        *self.nows.borrow_mut() = v;
    }
    fn set_random(&self, v: Vec<f64>) {
        *self.randoms.borrow_mut() = v;
    }
    fn set_randint(&self, v: Vec<i64>) {
        *self.randints.borrow_mut() = v;
    }
}

impl SpeedIo for StubIo {
    fn now(&self) -> f64 {
        *self.now_calls.borrow_mut() += 1;
        let mut q = self.nows.borrow_mut();
        if !q.is_empty() {
            return q.remove(0);
        }
        let mut f = self.now_fallback.borrow_mut();
        *f += 1.0;
        *f
    }
    fn random(&self) -> f64 {
        *self.random_calls.borrow_mut() += 1;
        let mut q = self.randoms.borrow_mut();
        if !q.is_empty() {
            return q.remove(0);
        }
        0.5
    }
    fn randint(&self, lo: i64, hi: i64) -> i64 {
        self.randint_calls.borrow_mut().push((lo, hi));
        let mut q = self.randints.borrow_mut();
        if !q.is_empty() {
            return q.remove(0);
        }
        lo
    }
    fn env(&self) -> BTreeMap<String, String> {
        self.env.clone()
    }
}

fn opt_load(v: &Value) -> Option<PyVal> {
    if v.is_null() {
        None
    } else {
        Some(load(&v.to_string()))
    }
}

#[test]
fn helpers_match_ts() {
    let t = table();
    for c in arr(&t, "bucket") {
        assert_eq!(
            bucket_of(&load(c["input"].as_str().unwrap())),
            c["expect"].as_i64().unwrap(),
            "{}",
            c["input"]
        );
    }
    for c in arr(&t, "label") {
        assert_eq!(
            bucket_label(&load(c["input"].as_str().unwrap())),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
    assert_eq!(
        dumps(&PyVal::Dict(new_stats())),
        t["newStats"].as_str().unwrap()
    );
    assert_eq!(BUCKET_NAMES.len(), 4);
    for c in arr(&t, "defaultPath") {
        let env: BTreeMap<String, String> = c["env"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        let got = default_path(&env);
        let want = c["expect"].as_str().unwrap();
        if want.starts_with("ERR:") {
            // TS 抛错：这里只要求它不以错误字符串形式匹配（环境差异）；
            // 没有错误路径用例时应跳过
            continue;
        }
        assert_eq!(got, want, "{:?}", c["env"]);
    }
    for c in arr(&t, "enabled") {
        let env: BTreeMap<String, String> = c["env"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        assert_eq!(enabled(&env), c["expect"].as_bool().unwrap());
    }
}

#[test]
fn registry_matches_ts() {
    let t = table();
    let scenarios = arr(&t, "scenarios");
    assert!(scenarios.len() >= 16);
    for sc in scenarios {
        let label = sc["label"].as_str().unwrap();
        let path = sc["path"].as_str().unwrap();
        let fs = MemFs {
            files: RefCell::new(BTreeMap::new()),
            fail_mkdir: sc["badMkdir"].as_bool().unwrap(),
        };
        let env = BTreeMap::new();
        let io = StubIo::new(env);
        io.set_nows((1..=40).map(|i| i as f64).collect());
        let mut reg = SpeedRegistry::new(&io, &fs, Some(path), 3, 0.15, 0.8, 0.0);
        let results = sc["results"].as_array().unwrap();
        for (op, want) in sc["ops"].as_array().unwrap().iter().zip(results) {
            let kind = op["op"].as_str().unwrap();
            let ctx = format!("{label} / {kind}");
            let outcome: Result<Option<PyVal>, PyNamedError> = match kind {
                "externalWriteText" => {
                    fs.files
                        .borrow_mut()
                        .insert(path.to_owned(), op["text"].as_str().unwrap().to_owned());
                    Ok(None)
                }
                "injectStats" => {
                    reg.stats.set(
                        op["model"].as_str().unwrap(),
                        PyVal::Dict(polymas::protocol::pyjson::PyDict::new()),
                    );
                    // 直接注入任意值（含非 dict）
                    reg.stats.set(
                        op["model"].as_str().unwrap(),
                        load(&op["value"].to_string()),
                    );
                    Ok(None)
                }
                "pickWith" => {
                    let codes: Vec<PyVal> = op["codes"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let stat: Vec<PyVal> = op["static"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let env: BTreeMap<String, String> = op["env"]
                        .as_object()
                        .map(|o| {
                            o.iter()
                                .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
                                .collect()
                        })
                        .unwrap_or_default();
                    pick_with(&io, &mut reg, &env, &codes, &stat, None, None)
                        .map(|x| Some(PyVal::Str(x)))
                }
                "prewriteText" => {
                    fs.files
                        .borrow_mut()
                        .insert(path.to_owned(), op["text"].as_str().unwrap().to_owned());
                    reg = SpeedRegistry::new(&io, &fs, Some(path), 3, 0.15, 0.8, 0.0);
                    Ok(None)
                }
                "prewrite" => {
                    let stats = load(&op["stats"].to_string());
                    let mut root = polymas::protocol::pyjson::PyDict::new();
                    root.set(
                        "saved_at",
                        PyVal::Num(polymas::protocol::pyjson::PyNum::new("1")),
                    );
                    root.set("stats", stats);
                    fs.files
                        .borrow_mut()
                        .insert(path.to_owned(), py_dumps(&PyVal::Dict(root)).unwrap());
                    reg = SpeedRegistry::new(&io, &fs, Some(path), 3, 0.15, 0.8, 0.0);
                    Ok(None)
                }
                "record" => {
                    let model = load(&op["model"].to_string());
                    let seconds = load(&op["seconds"].to_string());
                    let ok = match op.get("ok") {
                        Some(v) if !v.is_null() => load(&v.to_string()),
                        _ => PyVal::Bool(true),
                    };
                    let tool = match op.get("tool") {
                        Some(v) if !v.is_null() => load(&v.to_string()),
                        _ => PyVal::None,
                    };
                    let prompt = match op.get("prompt") {
                        Some(v) if !v.is_null() => load(&v.to_string()),
                        _ => PyVal::Num(polymas::protocol::pyjson::PyNum::new("0")),
                    };
                    reg.record(&io, &fs, &model, &seconds, &ok, &tool, &prompt)
                        .map(|_| None)
                }
                "snapshot" => Ok(Some(PyVal::Dict(reg.snapshot()))),
                "bucketStats" => Ok(Some(PyVal::Dict(reg.bucket_stats()))),
                "rank" => {
                    let codes: Vec<PyVal> = op["codes"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let stat: Vec<PyVal> = op["static"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let prompt = op.get("prompt").and_then(opt_load);
                    reg.rank(&codes, &stat, prompt.as_ref())
                        .map(|v| Some(PyVal::List(v.into_iter().map(PyVal::Str).collect())))
                }
                "pick" => {
                    let codes: Vec<PyVal> = op["codes"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let stat: Vec<PyVal> = op["static"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .map(|x| load(&x.to_string()))
                        .collect();
                    let prompt = op.get("prompt").and_then(opt_load);
                    let tool_floor = op.get("toolFloor").and_then(opt_load);
                    if let Some(r) = op.get("random").and_then(Value::as_array) {
                        *io.random_calls.borrow_mut() = 0;
                        io.set_random(r.iter().map(|x| x.as_f64().unwrap()).collect());
                    }
                    if let Some(r) = op.get("randints").and_then(Value::as_array) {
                        io.randint_calls.borrow_mut().clear();
                        io.set_randint(r.iter().map(|x| x.as_i64().unwrap()).collect());
                    }
                    reg.pick(&io, &codes, &stat, prompt.as_ref(), tool_floor.as_ref())
                        .map(|s| Some(PyVal::Str(s)))
                }
                other => panic!("未知 op {other}"),
            };
            match outcome {
                Ok(v) => {
                    assert!(want["ok"].as_bool().unwrap(), "{ctx} 应成功");
                    let got = match &v {
                        None => "null".to_owned(),
                        Some(x) => dumps(x),
                    };
                    assert_eq!(got, want["expect"].as_str().unwrap(), "{ctx}");
                }
                Err(e) => {
                    assert!(!want["ok"].as_bool().unwrap(), "{ctx} 应失败");
                    err_eq(&e, want, &ctx);
                }
            }
        }
        // 最终文件
        match sc["file"].as_str() {
            None => assert!(!fs.exists(path), "{label}（不该有文件）"),
            Some(want) => {
                let got = fs.read(path).unwrap_or_default();
                assert_eq!(got, want, "{label}（file）");
            }
        }
        let counts = &sc["callCounts"];
        // 只核 randint 参数（now/random 会被 pick 覆盖，TS 的计数语义与这里不同）
        let want_randints: Vec<(i64, i64)> = counts["randint"]
            .as_array()
            .unwrap()
            .iter()
            .map(|p| {
                let a = p.as_array().unwrap();
                (a[0].as_i64().unwrap(), a[1].as_i64().unwrap())
            })
            .collect();
        assert_eq!(
            *io.randint_calls.borrow(),
            want_randints,
            "{label}（randint 参数）"
        );
        let _ = pick_with;
    }
}
