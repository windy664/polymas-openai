//! 判据：Rust 的 server 层（会话指纹 / 空闲判定 / 开关解析）必须与
//! **TS 实现**（`src/server/idle.ts`，生产在跑的那份）逐值一致。
//!
//! 期望表由 `tools/gen_server_vectors.mjs` 用 TS 实现 + node:crypto 产出：
//!   · `sha1`     —— node:crypto 的完整 40 位十六进制（我手写的 FIPS 180-4 要逐字节对上）
//!   · `sessions` —— TS `sessionKeyOf` 的前 16 位
//!   · `minutes`  —— TS `idleResetMinutesOf` 的返回值（含 BOM / NEL / 阿拉伯数字等边界）
//!   · `decisions`—— TS `decideIdleReset` 的逐步结果 + 表大小（钉住剪枝时机）
//!
//! ⚠️ 判据不共表（纪律①）：本文件**不引用** `idle.rs` 里的 `PRUNE_AT`、
//!   `RESET_ENV` 等常量，开关名从表的 `envVars` 键里取，阈值从 steps 里取。

use polymas::log::paths::Env;
use polymas::server::idle::{IdleStore, decide_idle_reset, idle_reset_minutes_of, session_key_of};
use polymas::server::sha1::{sha1_hex, sha1_hex16};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/server_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_server_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn from_hex(s: &str) -> Vec<u8> {
    assert!(s.len().is_multiple_of(2), "hex 长度必须是偶数：{}", s.len());
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).expect("hex 里有非法字符"))
        .collect()
}

fn opt_str(v: &Value) -> Option<&str> {
    v.as_str()
}

fn env_of(v: &Value) -> Env {
    let mut env = Env::new();
    if let Some(map) = v.as_object() {
        for (k, val) in map {
            env.insert(
                k.clone(),
                val.as_str().expect("envVars 的值必须是字符串").to_owned(),
            );
        }
    }
    env
}

/// node:crypto 的 SHA-1 是独立实现 ⇒ 我手写的只要错一个常数就红。
#[test]
fn sha1_matches_node_crypto() {
    let t = table();
    let cases = t["sha1"].as_array().expect("sha1 必须是数组");
    assert!(cases.len() >= 6, "向量太少：{}", cases.len());
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let input = from_hex(c["inputHex"].as_str().unwrap());
        let expect = c["expectHex"].as_str().unwrap();
        assert_eq!(expect.len(), 40, "case {id}：SHA-1 十六进制必须是 40 位");
        assert_eq!(sha1_hex(&input), expect, "case {id}");
        assert_eq!(sha1_hex16(&input), &expect[..16], "case {id}（hex16）");
    }
}

/// 三段之间必须插 `\u0000`：不插时 ("ab","c") 与 ("a","bc") 会撞同一个键。
#[test]
fn session_keys_match_ts() {
    let t = table();
    let cases = t["sessions"].as_array().expect("sessions 必须是数组");
    assert!(cases.len() >= 6);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let got = session_key_of(
            opt_str(&c["course"]),
            opt_str(&c["model"]),
            opt_str(&c["firstUser"]),
        );
        assert_eq!(got, c["expect"].as_str().unwrap(), "case {id}");
        assert_eq!(got.len(), 16, "case {id}：指纹必须是 16 位");
    }
}

/// 开关解析：缺省/非法一律 0；BOM 要当空白、NEL 不能当空白。
#[test]
fn idle_minutes_match_ts() {
    let t = table();
    let cases = t["minutes"].as_array().expect("minutes 必须是数组");
    assert!(cases.len() >= 12);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let got = idle_reset_minutes_of(&env_of(&c["envVars"]));
        let want = c["expect"].as_f64().expect("expect 必须是数字");
        assert_eq!(got, want, "case {id}");
    }
}

/// 判定序列：首次不清 / 正好等于阈值要清 / 关着时不碰表 / 剪枝只删过期的。
#[test]
fn idle_decisions_match_ts() {
    let t = table();
    let cases = t["decisions"].as_array().expect("decisions 必须是数组");
    assert!(cases.len() >= 6);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let steps = c["steps"].as_array().unwrap();
        let expect = c["expect"].as_array().unwrap();
        assert_eq!(
            steps.len(),
            expect.len(),
            "case {id}：steps 与 expect 长度必须相等"
        );

        let mut store = IdleStore::new();
        for (i, (step, exp)) in steps.iter().zip(expect.iter()).enumerate() {
            if let Some(n) = step.get("bulk").and_then(Value::as_u64) {
                let prefix = step["prefix"].as_str().unwrap();
                let now = step["now"].as_f64().unwrap();
                let minutes = step["minutes"].as_f64().unwrap();
                for j in 0..n {
                    decide_idle_reset(&mut store, &format!("{prefix}{j}"), now, minutes);
                }
            } else {
                let key = step["key"].as_str().unwrap();
                let now = step["now"].as_f64().unwrap();
                let minutes = step["minutes"].as_f64().unwrap();
                let got = decide_idle_reset(&mut store, key, now, minutes);

                assert_eq!(
                    got.reset,
                    exp["reset"].as_bool().unwrap(),
                    "case {id} step {i}（reset）"
                );
                assert_eq!(
                    got.first_seen,
                    exp["firstSeen"].as_bool().unwrap(),
                    "case {id} step {i}（first_seen）"
                );
                match exp["gapSec"].as_f64() {
                    Some(want) => assert_eq!(got.gap_sec, Some(want), "case {id} step {i}（gap）"),
                    None => assert_eq!(got.gap_sec, None, "case {id} step {i}（gap 应为 None）"),
                }
            }

            assert_eq!(
                store.last_seen.len() as u64,
                exp["storeSize"].as_u64().unwrap(),
                "case {id} step {i}（表大小 ⇒ 剪枝时机）"
            );
        }
    }
}
