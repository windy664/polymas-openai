//! 判据：Rust 的 `gateway/runtime` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_runtime_vectors.mjs` 直接 import
//! `src/gateway/runtime.ts` 产出；时钟与 io 全部注入。

use std::cell::RefCell;
use std::collections::BTreeMap;

use polymas::catalog::CatalogPyError;
use polymas::gateway::runtime::{
    BreakerState, ConfigLike, GatewayCfg, TlsBox, TraceIo, TraceOpts, breaker_error_msg,
    breaker_fail, breaker_ok, breaker_open, cfg_timeout_for, forward_clean_time,
    gateway_timeout_for, long_ctx, new_breaker, new_tls_box, note_stream_event, py_ge_int,
    py_int_of, py_len_of, py_type_name, reset_stream_events, set_clean_time, take_clean_time,
    take_stream_events, trace_max_bytes, trace_write,
};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/gateway_runtime_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_gateway_runtime_vectors.mjs --write）")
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
fn type_and_len_match_ts() {
    let t = table();
    let cases = arr(&t, "typeName");
    assert!(cases.len() >= 13, "typeName 用例被删了（应 ≥13）");
    for c in cases {
        assert_eq!(
            py_type_name(&load(c["input"].as_str().unwrap())),
            c["expect"].as_str().unwrap()
        );
    }
    for c in arr(&t, "lenOf") {
        let got = py_len_of(&load(c["input"].as_str().unwrap()));
        let ctx = c["input"].as_str().unwrap();
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.unwrap() as u64, c["expect"].as_u64().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, ctx);
        }
    }
}

#[test]
fn int_and_ge_match_ts() {
    let t = table();
    let cases = arr(&t, "intOf");
    assert!(cases.len() >= 25, "intOf 用例被删了（应 ≥25）");
    for c in cases {
        let input = c["input"].as_str().unwrap();
        let v = match input {
            "NaN" => PyVal::Num(polymas::protocol::pyjson::PyNum::new("NaN")),
            "Infinity" => PyVal::Num(polymas::protocol::pyjson::PyNum::new("Infinity")),
            "-Infinity" => PyVal::Num(polymas::protocol::pyjson::PyNum::new("-Infinity")),
            "float_int" => PyVal::Num(polymas::protocol::pyjson::PyNum::new("3.0")),
            other => load(other),
        };
        let got = py_int_of(&v);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.unwrap(), c["expect"].as_f64().unwrap(), "{input}");
        } else {
            assert_err(got, c, input);
        }
    }
    for c in arr(&t, "geInt") {
        let got = py_ge_int(
            c["n"].as_f64().unwrap(),
            &load(c["input"].as_str().unwrap()),
        );
        let ctx = format!("{} / {}", c["n"], c["input"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.unwrap(), c["expect"].as_bool().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

struct StubCfg {
    ret: PyVal,
    throw_it: bool,
    long_chars: PyVal,
}

impl GatewayCfg for StubCfg {
    fn timeout_for(&self, _p: &PyVal) -> PyVal {
        if self.throw_it {
            panic!("boom");
        }
        self.ret.clone()
    }
    fn timeout_long_chars(&self) -> PyVal {
        self.long_chars.clone()
    }
}

#[test]
fn timeouts_match_ts() {
    let t = table();
    let cases = arr(&t, "gatewayTimeoutFor");
    assert!(cases.len() >= 6, "gatewayTimeoutFor 用例被删了（应 ≥6）");
    // 重新构造 stub：期望表只记了 label + expect，这里按标号上已知分支
    let stubs = [
        StubCfg {
            ret: PyVal::Num(polymas::protocol::pyjson::PyNum::new("30")),
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
        StubCfg {
            ret: PyVal::Str("7".into()),
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
        StubCfg {
            ret: PyVal::Num(polymas::protocol::pyjson::PyNum::new("7.9")),
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
        StubCfg {
            ret: PyVal::None,
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
        StubCfg {
            ret: PyVal::None,
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
        StubCfg {
            ret: PyVal::Bool(true),
            throw_it: false,
            long_chars: PyVal::Num(polymas::protocol::pyjson::PyNum::new("5")),
        },
    ];
    for (c, stub) in cases.iter().zip(stubs.iter()) {
        assert_eq!(
            dumps(&gateway_timeout_for(stub, &load("\"abc\""))),
            c["expect"].as_str().unwrap(),
            "{}",
            c["label"]
        );
    }
    for c in arr(&t, "longCtx") {
        let lc = c["longChars"]
            .as_str()
            .unwrap_or_else(|| c["longChars"].as_i64().unwrap().to_string().leak());
        let stub = StubCfg {
            ret: PyVal::None,
            throw_it: false,
            long_chars: load(&serde_json::to_string(&c["longChars"]).unwrap()),
        };
        let _ = lc;
        assert_eq!(
            long_ctx(&stub, &load(c["q"].as_str().unwrap())),
            c["expect"].as_bool().unwrap(),
            "{} / {}",
            c["longChars"],
            c["q"]
        );
    }
}

fn cfg_of(c: &Value) -> ConfigLike {
    ConfigLike {
        timeout: load(&c["timeout"].to_string()),
        timeout_long: load(&c["timeoutLong"].to_string()),
        timeout_long_chars: load(&c["timeoutLongChars"].to_string()),
    }
}

#[test]
fn cfg_timeout_and_trace_bytes_match_ts() {
    let t = table();
    for c in arr(&t, "cfgTimeoutFor") {
        let got = cfg_timeout_for(&cfg_of(&c["cfg"]), &load(c["q"].as_str().unwrap()));
        let ctx = format!("{} / {}", c["cfg"], c["q"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(dumps(&got.unwrap()), c["expect"].as_str().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
    for c in arr(&t, "traceMaxBytes") {
        let raw = c["input"].as_str();
        let got = trace_max_bytes(raw);
        let ctx = format!("{}", c["input"]);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.unwrap(), c["expect"].as_f64().unwrap(), "{ctx}");
        } else {
            assert_err(got, c, &ctx);
        }
    }
}

fn state_of(v: &Value) -> BreakerState {
    BreakerState {
        up_fails: v["upFails"].as_i64().unwrap(),
        up_timeouts: v["upTimeouts"].as_i64().unwrap(),
        up_fail_at: v["upFailAt"].as_f64().unwrap(),
    }
}

#[test]
fn breaker_matches_ts() {
    let t = table();
    let b = &t["breaker"];
    let mut s = new_breaker();
    assert_eq!(s, state_of(&b["initial"]));
    for step in b["steps"].as_array().unwrap() {
        if let Some(op) = step["op"].as_str() {
            match op {
                "open" => assert_eq!(
                    breaker_open(&s, step["now"].as_f64().unwrap()),
                    step["expect"].as_bool().unwrap()
                ),
                "ok" => breaker_ok(&mut s),
                "fail" => breaker_fail(
                    &mut s,
                    step["now"].as_f64().unwrap(),
                    &load(&step["timeout"].to_string()),
                    &load(&step["soft"].to_string()),
                ),
                other => panic!("未知 step {other}"),
            }
        }
        if let Some(st) = step.get("state")
            && !st.is_null()
        {
            assert_eq!(s, state_of(st));
        }
    }
    assert_eq!(
        breaker_error_msg(&BreakerState {
            up_fails: 3,
            up_timeouts: 6,
            up_fail_at: 0.0
        }),
        b["errMsg"].as_str().unwrap()
    );
}

fn tls_view(box_: &TlsBox) -> PyVal {
    let mut d = polymas::protocol::pyjson::PyDict::new();
    match &box_.tls {
        None => return PyVal::None,
        Some(t) => {
            d.set("hasClean", PyVal::Bool(t.clean_time.is_some()));
            d.set("hasEvents", PyVal::Bool(t.stream_events.is_some()));
        }
    }
    PyVal::Dict(d)
}

#[test]
fn clean_time_matches_ts() {
    let t = table();
    for c in arr(&t, "cleanTime") {
        let mut box_ = new_tls_box();
        let out = c["out"].as_array().unwrap();
        let mut idx = 0usize;
        for op in c["ops"].as_array().unwrap() {
            match op[0].as_str().unwrap() {
                "set" => {
                    set_clean_time(&mut box_, &load(&op[1].to_string()));
                    idx += 1;
                }
                "take" => {
                    let got = take_clean_time(&mut box_);
                    assert_eq!(dumps(&got), out[idx]["expect"].as_str().unwrap());
                    idx += 1;
                }
                other => panic!("未知 op {other}"),
            }
            assert_eq!(tls_view(&box_), load(&out[idx]["tls"].to_string()));
            idx += 1;
        }
        assert_eq!(idx, out.len());
    }
}

#[test]
fn stream_events_match_ts() {
    let t = table();
    for c in arr(&t, "streamEvents") {
        let mut box_ = new_tls_box();
        let out = c["out"].as_array().unwrap();
        for (i, op) in c["ops"].as_array().unwrap().iter().enumerate() {
            let expect = &out[i];
            match op[0].as_str().unwrap() {
                "reset" => reset_stream_events(&mut box_),
                "note" => {
                    let got = note_stream_event(
                        &mut box_,
                        &load(&op[1].to_string()),
                        &load(&op[2].to_string()),
                    );
                    if expect["ok"].as_bool().unwrap_or(false) {
                        got.expect("note 应成功");
                    } else {
                        assert_err(got, expect, "note");
                    }
                }
                "take" => {
                    let got = PyVal::List(take_stream_events(&mut box_));
                    assert_eq!(dumps(&got), expect["expect"].as_str().unwrap());
                }
                "inject" => {
                    let tls = box_.tls.get_or_insert_with(Default::default);
                    tls.stream_events = Some(load(&op[1].to_string()));
                }
                other => panic!("未知 op {other}"),
            }
        }
    }
}

struct MockIo {
    files: RefCell<BTreeMap<String, String>>,
    dirs: RefCell<Vec<String>>,
    mk_err: bool,
    size_err: bool,
    append_err: bool,
}

impl TraceIo for MockIo {
    fn makedirs(&self, dir: &str) -> Result<(), String> {
        if self.mk_err {
            return Err("mk".into());
        }
        self.dirs.borrow_mut().push(dir.to_owned());
        Ok(())
    }
    fn exists(&self, path: &str) -> Result<bool, String> {
        Ok(self.files.borrow().contains_key(path))
    }
    fn getsize(&self, path: &str) -> Result<i64, String> {
        if self.size_err {
            return Err("sz".into());
        }
        Ok(self
            .files
            .borrow()
            .get(path)
            .map(|v| v.len() as i64)
            .unwrap_or(0))
    }
    fn replace(&self, src: &str, dst: &str) -> Result<(), String> {
        let old = self.files.borrow_mut().remove(src);
        if let Some(v) = old {
            self.files.borrow_mut().insert(dst.to_owned(), v);
        }
        Ok(())
    }
    fn append_utf8(&self, path: &str, text: &str) -> Result<(), String> {
        if self.append_err {
            return Err("ap".into());
        }
        self.files
            .borrow_mut()
            .entry(path.to_owned())
            .or_default()
            .push_str(text);
        Ok(())
    }
}

fn opts_of(o: &Value) -> TraceOpts {
    TraceOpts {
        trace_dir: load(&o["traceDir"].to_string()),
        now: o["now"].as_f64().unwrap(),
        kind: load(&o["kind"].to_string()),
        text: load(&o["text"].to_string()),
        extra: match o["extra"].as_str() {
            Some(s) => load(s),
            None => PyVal::None,
        },
        max_bytes: o["maxBytes"].as_f64().unwrap(),
    }
}

#[test]
fn forward_clean_time_matches_ts() {
    let mut calls: Vec<PyVal> = Vec::new();
    forward_clean_time(
        Some(|v: &PyVal| calls.push(v.clone())),
        &PyVal::Str("a".to_owned()),
    );
    forward_clean_time(
        Some(|v: &PyVal| calls.push(v.clone())),
        &PyVal::Str(String::new()),
    );
    // 没有 setter ⇒ 静默返回
    forward_clean_time(None::<fn(&PyVal)>, &PyVal::Str("x".to_owned()));
    // Python `clean_time or ""`：0 也是假值 ⇒ 转成空串
    forward_clean_time(
        Some(|v: &PyVal| calls.push(v.clone())),
        &PyVal::Num(polymas::protocol::pyjson::PyNum::new("0")),
    );
    let got = PyVal::List(calls);
    assert_eq!(dumps(&got), r#"["a", "", ""]"#);
}

#[test]
fn trace_write_matches_ts() {
    let t = table();
    for c in arr(&t, "traceWrite") {
        let files: BTreeMap<String, String> = c["files"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        let io = MockIo {
            files: RefCell::new(files),
            dirs: RefCell::new(Vec::new()),
            mk_err: c["mkErr"].as_bool().unwrap(),
            size_err: c["sizeErr"].as_bool().unwrap(),
            append_err: c["appendErr"].as_bool().unwrap(),
        };
        trace_write(&io, &opts_of(&c["opts"]));
        let want_files: BTreeMap<String, String> = c["expect"]["files"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
            .collect();
        assert_eq!(*io.files.borrow(), want_files, "{}（files）", c["label"]);
        let want_dirs: Vec<&str> = c["expect"]["dirs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(*io.dirs.borrow(), want_dirs, "{}（dirs）", c["label"]);
    }
}
