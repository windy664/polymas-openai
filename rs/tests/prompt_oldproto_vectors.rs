//! 判据：Rust 的 `prompt/oldproto` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_oldproto_vectors.mjs` 直接 import
//! `src/prompt/oldproto.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_prompt_oldproto_vectors.mjs --write`；校验：`--check`。
//!
//! ⚠️ 消息输入存 **JSON 文本**（dict 键序参与 `pyDumps` 输出），Rust 侧用 `py_loads` 还原。

use polymas::prompt::oldproto::{strip_old_protocol, strip_old_protocol_messages};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_oldproto_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_oldproto_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

#[test]
fn strip_text_matches_ts() {
    let t = table();
    let cases = arr(&t, "text");
    assert!(cases.len() >= 23, "用例被删了（应 ≥23）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let (out, n) = strip_old_protocol(s);
        assert_eq!(
            out,
            c["expect"]["out"].as_str().unwrap(),
            "{}（out）",
            c["label"]
        );
        assert_eq!(
            n as i64,
            c["expect"]["n"].as_i64().unwrap(),
            "{}（n）",
            c["label"]
        );
    }
}

#[test]
fn strip_messages_matches_ts() {
    let t = table();
    let cases = arr(&t, "messages");
    assert!(cases.len() >= 11, "用例被删了（应 ≥11）");
    for c in cases {
        let v = py_loads(c["input"].as_str().unwrap()).expect("消息输入应能解析");
        let PyVal::List(msgs) = v else {
            panic!("消息输入应是数组");
        };
        let (out, n, native) = strip_old_protocol_messages(&msgs);
        let got: Vec<String> = out
            .iter()
            .map(|m| py_dumps(m).expect("dumps 不该失败"))
            .collect();
        let want: Vec<&str> = c["expect"]["msgs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(got, want, "{}（msgs）", c["label"]);
        assert_eq!(
            n as i64,
            c["expect"]["n"].as_i64().unwrap(),
            "{}（n）",
            c["label"]
        );
        assert_eq!(
            native as i64,
            c["expect"]["native"].as_i64().unwrap(),
            "{}（native）",
            c["label"]
        );
    }
}
