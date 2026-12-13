//! 判据：Rust 的 `prompt/instructions` 必须与 **TS 实现**逐条一致（纪律①）。
//!
//! 期望表由 `tools/gen_prompt_instructions_vectors.mjs` 直接 import
//! `src/prompt/instructions.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//!
//! ⚠️ 工具输入存 **JSON 文本**：schema 的属性键序参与输出（`compactParams` / raw dump），
//! `serde_json` 默认 BTreeMap 会重排 ⇒ Rust 侧必须用 `py_loads` 还原（IndexMap 保序）。
//!
//! 生表：`node tools/gen_prompt_instructions_vectors.mjs --write`；校验：`--check`。

use polymas::config::MapEnv;
use polymas::prompt::family::ProtoFamily;
use polymas::prompt::instructions::{render_descs, tool_instructions};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_instructions_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_instructions_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn load(text: &str) -> PyVal {
    py_loads(text).unwrap_or_else(|e| panic!("判据输入应能解析：{e:?}"))
}

fn env_of(v: &Value) -> MapEnv {
    let mut e = MapEnv::new();
    if let Some(o) = v.as_object() {
        for (k, val) in o {
            e = e.with(k, val.as_str().expect("env 值应是字符串"));
        }
    }
    e
}

fn family(name: &str) -> ProtoFamily {
    match name {
        "" => ProtoFamily::Empty,
        "deepseek" => ProtoFamily::Deepseek,
        "kimi" => ProtoFamily::Kimi,
        "glm" => ProtoFamily::Glm,
        "qwen" => ProtoFamily::Qwen,
        other => panic!("未知家族 {other:?}"),
    }
}

fn params_repr(p: &PyVal) -> String {
    match p {
        PyVal::Dict(_) => py_dumps(p).unwrap_or_default(),
        _ => "<none>".to_owned(),
    }
}

#[test]
fn render_descs_matches_ts() {
    let t = table();
    let cases = arr(&t, "render");
    assert!(cases.len() >= 8, "用例被删了（应 ≥8）");
    for c in cases {
        let tools = load(c["input"].as_str().unwrap());
        let env = env_of(&c["env"]);
        let got: Vec<(String, String, String)> = render_descs(&env, &tools)
            .unwrap()
            .into_iter()
            .map(|it| (it.name, it.desc, params_repr(&it.params)))
            .collect();
        let want: Vec<(String, String, String)> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|row| {
                let r = row.as_array().unwrap();
                (
                    r[0].as_str().unwrap().to_owned(),
                    r[1].as_str().unwrap().to_owned(),
                    r[2].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        assert_eq!(got, want, "{}", c["label"].as_str().unwrap());
    }
}

#[test]
fn tool_instructions_matches_ts() {
    let t = table();
    let cases = arr(&t, "instructions");
    assert!(cases.len() >= 21, "用例被删了（应 ≥21）");
    for c in cases {
        let tools = load(c["input"].as_str().unwrap());
        let env = env_of(&c["env"]);
        let fam = family(c["family"].as_str().unwrap());
        let got = tool_instructions(&env, &tools, fam).unwrap();
        assert_eq!(
            got,
            c["expect"].as_str().unwrap(),
            "{}",
            c["label"].as_str().unwrap()
        );
    }
}
