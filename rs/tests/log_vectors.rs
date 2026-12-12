//! 判据：Rust 的日志层纯文本部分必须与 **TS 实现**（生产在跑的那份）逐字节一致。
//!
//! 期望表由 `tools/gen_log_vectors.mjs` 用 TS 实现产出。
//! ⚠️ 整行 / 摘要一律 hex 或 pyDumps 字符串；时间戳在期望里是 `@HMS@`（时区不进表），
//!    时区那一段由 Intl（ICU 时区库）当**独立判据**单独钉。

use num_bigint::BigInt;
use polymas::log::format::{
    py_as_float, py_fixed1, py_int_from_str, py_int_or_zero, py_round_to, py_scale, py_strftime_hms,
};
use polymas::log::human::human;
use polymas::log::paths::{
    Env, content_enabled, default_path, expanduser, full_enabled, incoming_path,
};
use polymas::log::summarize::{shape, summarize_body};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;
use std::str::FromStr;

const TABLE: &str = "../tools/fixtures/log_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_log_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn hex(s: &str) -> String {
    s.as_bytes().iter().map(|b| format!("{b:02x}")).collect()
}

fn env_of(v: &Value) -> Env {
    let mut env = Env::new();
    if let Some(o) = v.as_object() {
        for (k, val) in o {
            env.insert(
                k.clone(),
                val.as_str().expect("env 值必须是字符串").to_owned(),
            );
        }
    }
    env
}

fn val_of(c: &Value, key: &str) -> PyVal {
    py_loads(c[key].as_str().unwrap()).expect("表里的值应当能 py_loads")
}

// ── 开关与路径 ──────────────────────────────────────────────────────────

#[test]
fn paths_match_ts() {
    let t = table();
    for c in t["paths"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let env = env_of(&c["env"]);
        assert_eq!(
            default_path(&env),
            c["default_path"].as_str().unwrap(),
            "{id}：default_path"
        );
        assert_eq!(
            incoming_path(&env),
            c["incoming_path"].as_str().unwrap(),
            "{id}：incoming_path"
        );
        assert_eq!(
            content_enabled(&env),
            c["content_enabled"].as_bool().unwrap(),
            "{id}：content_enabled"
        );
        assert_eq!(
            full_enabled(&env),
            c["full_enabled"].as_bool().unwrap(),
            "{id}：full_enabled"
        );
    }
}

#[test]
fn expanduser_matches_ts() {
    let t = table();
    for c in t["expand"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let env = env_of(&c["env"]);
        assert_eq!(
            expanduser(c["p"].as_str().unwrap(), &env),
            c["out"].as_str().unwrap(),
            "{id}"
        );
    }
}

// ── 数字 / 字符串格式化 ─────────────────────────────────────────────────

#[test]
fn fixed1_matches_ts() {
    let t = table();
    for c in t["fixed1"].as_array().unwrap() {
        let n = c["n"].as_f64().unwrap();
        let n = if c["neg_zero"].as_bool().unwrap_or(false) {
            -0.0
        } else {
            n
        };
        assert_eq!(py_fixed1(n), c["out"].as_str().unwrap(), "%.1f of {n}");
    }
    // 反向对照：这里必须是**银行家舍入**，1.25 只能得 1.2（toFixed 会给 1.3）
    assert_eq!(py_fixed1(1.25), "1.2", "1.25 应当成双");
    assert_ne!(py_fixed1(1.25), "1.3", "不是四舍五入");
}

#[test]
fn round_to_matches_ts() {
    let t = table();
    for c in t["round"].as_array().unwrap() {
        let x = c["x"].as_f64().unwrap();
        let d = c["digits"].as_u64().unwrap() as u32;
        assert_eq!(
            py_round_to(x, d).to_bits(),
            c["out"].as_f64().unwrap().to_bits(),
            "round({x}, {d})"
        );
    }
}

#[test]
fn int_from_str_matches_ts() {
    let t = table();
    for c in t["int_str"].as_array().unwrap() {
        let s = c["s"].as_str().unwrap();
        match py_int_from_str(s) {
            Ok(v) => assert_eq!(
                v.to_string(),
                c["ok"].as_str().unwrap_or_else(|| panic!("{s:?} 应当报错")),
                "{s:?}"
            ),
            Err(e) => {
                assert_eq!(
                    e.py_name,
                    c["py_name"].as_str().expect("应当有 py_name"),
                    "{s:?}"
                );
                assert_eq!(e.msg, c["msg"].as_str().unwrap(), "{s:?}：报错文案");
            }
        }
    }
}

#[test]
fn int_or_zero_matches_ts() {
    let t = table();
    for c in t["int_or_zero"].as_array().unwrap() {
        let v = val_of(c, "json");
        match py_int_or_zero(&v) {
            Ok(got) => assert_eq!(
                got.to_string(),
                c["ok"]
                    .as_str()
                    .unwrap_or_else(|| panic!("{:?} 应当报错", c["json"])),
                "{:?}",
                c["json"]
            ),
            Err(e) => {
                assert_eq!(e.py_name, c["py_name"].as_str().expect("应当有 py_name"));
                assert_eq!(e.msg, c["msg"].as_str().unwrap());
            }
        }
    }
}

#[test]
fn as_float_matches_ts() {
    let t = table();
    for c in t["as_float"].as_array().unwrap() {
        let v = val_of(c, "json");
        match py_as_float(&v) {
            Ok(got) => assert_eq!(
                got.to_bits(),
                c["ok"].as_f64().unwrap().to_bits(),
                "{:?}",
                c["json"]
            ),
            Err(e) => {
                assert_eq!(e.py_name, c["py_name"].as_str().expect("应当有 py_name"));
                assert_eq!(e.msg, c["msg"].as_str().unwrap());
            }
        }
    }
}

#[test]
fn scale_matches_ts() {
    let t = table();
    for c in t["scale"].as_array().unwrap() {
        let v = val_of(c, "json");
        assert_eq!(
            py_scale(&v).unwrap(),
            c["out"].as_str().unwrap(),
            "{:?}",
            c["json"]
        );
    }
}

#[test]
fn hms_matches_icu() {
    let t = table();
    for c in t["hms"].as_array().unwrap() {
        let epoch = c["epoch"].as_f64().unwrap();
        let offset = c["offset"].as_i64().unwrap();
        assert_eq!(
            py_strftime_hms(epoch, offset),
            c["hms"].as_str().unwrap(),
            "hms({epoch}, {offset}) [{}]",
            c["tz"].as_str().unwrap()
        );
    }
}

// ── 给人看的一行 ────────────────────────────────────────────────────────

#[test]
fn human_matches_ts() {
    let t = table();
    for c in t["human"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let rec = val_of(c, "rec_json");
        let rec = rec.as_dict().expect("rec 必须是 dict");
        let cap = BigInt::from_str(c["cap"].as_str().unwrap()).unwrap();
        let mut cap_fn = {
            let cap = cap.clone();
            move || cap.clone()
        };
        // ⚠️ hms 传占位符：期望行里的时间戳位置就是 @HMS@（时区不进表）
        match human(rec, "@HMS@", &mut cap_fn) {
            Ok(line) => {
                let want = c
                    .get("expect_hex")
                    .and_then(|x| x.as_str())
                    .unwrap_or_else(|| panic!("{id}：TS 抛了 {:?}，Rust 却成功", c["py_name"]));
                assert_eq!(hex(&line), want, "{id}：整行字节");
            }
            Err(e) => {
                assert_eq!(
                    e.py_name,
                    c["py_name"]
                        .as_str()
                        .unwrap_or_else(|| panic!("{id}：TS 成功，Rust 却抛 {}", e)),
                    "{id}：异常类名"
                );
                assert_eq!(e.msg, c["msg"].as_str().unwrap(), "{id}：报错文案");
            }
        }
    }
}

// ── 隐私摘要 ────────────────────────────────────────────────────────────

#[test]
fn summarize_matches_ts() {
    let t = table();
    for c in t["summarize"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let body = val_of(c, "body_json");
        let env = env_of(&c["env"]);
        let got = summarize_body(&body, &env);
        // ⚠️ 键序是机读契约 ⇒ 比 pyDumps 字符串
        assert_eq!(
            py_dumps(&PyVal::Dict(got)).unwrap(),
            c["expect"].as_str().unwrap(),
            "{id}：摘要"
        );
    }
}

#[test]
fn summarize_never_leaks_message_body() {
    // ⭐⭐ 隐私底线：摘要里**不许**出现任何消息正文。
    //    这条不用表：直接拿一句独一无二的正文喂进去，再在输出里找它。
    let marker = "这是不该出现在日志里的正文标记ZLQ";
    let body = py_loads(&format!(
        r#"{{"model":"m","messages":[{{"role":"user","content":"{marker}"}}]}}"#
    ))
    .unwrap();
    let mut env = Env::new();
    env.insert("POLYMAS_LOG_CONTENT".to_owned(), "0".to_owned());
    let got = py_dumps(&PyVal::Dict(summarize_body(&body, &env))).unwrap();
    assert!(!got.contains(marker), "摘要泄露了正文：{got}");
    // 但开了预览开关时，预览**允许**带正文（这是设计，不是泄露）。
    // ⚠️ 开关的缺省是**关**（未设 ⇒ "" ⇒ contentEnabled 为 false）—— 与 TS 一致，
    //    也就是说「默认不记正文」；要写正文必须显式 POLYMAS_LOG_CONTENT=1。
    let mut env2 = Env::new();
    env2.insert("POLYMAS_LOG_CONTENT".to_owned(), "1".to_owned());
    let with_preview = py_dumps(&PyVal::Dict(summarize_body(&body, &env2))).unwrap();
    assert!(
        with_preview.contains(marker),
        "预览开关打开时应当有正文预览"
    );
}

#[test]
fn shape_matches_ts() {
    let t = table();
    for c in t["shape"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let v = val_of(c, "value_json");
        assert_eq!(shape(&v), c["out"].as_str().unwrap(), "{id}");
    }
}

// ── 表自洽 ──────────────────────────────────────────────────────────────

#[test]
fn table_is_self_consistent() {
    let t = table();
    let m = &t["meta"];
    for key in [
        "paths",
        "expand",
        "fixed1",
        "round",
        "int_str",
        "int_or_zero",
        "as_float",
        "scale",
        "hms",
        "human",
        "summarize",
        "shape",
    ] {
        assert_eq!(
            m[key].as_u64().unwrap() as usize,
            t[key].as_array().unwrap().len(),
            "meta.{key} 与实际条数不符"
        );
    }
    // 表里必须既有「成功」也有「报错」的用例，否则异常路径没被验
    assert!(
        t["human"]
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c.get("py_name").is_some()),
        "human 表里必须有抛异常的用例"
    );
    assert!(
        t["int_str"]
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c.get("py_name").is_some()),
        "int_str 表里必须有报错用例"
    );
}
