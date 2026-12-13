//! 判据：Rust 的 `gateway/presets` 必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_gateway_presets_vectors.mjs` 直接 import
//! `src/gateway/presets.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。

use std::collections::BTreeMap;

use polymas::gateway::presets::{
    CLIENT_PRESETS, ClientClass, DEFAULT_MODEL_INFO, MODEL_INFO, ModelInfo, detect_client,
    effort_list_of, enrich_model_dict, model_info_of, preset_of,
};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/gateway_presets_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_gateway_presets_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn info_of(v: &Value) -> ModelInfo {
    ModelInfo {
        context: v["context"].as_i64().unwrap(),
        input: v["input"].as_i64().unwrap(),
        output: v["output"].as_i64().unwrap(),
        tools: v["tools"].as_bool().unwrap(),
        multimodal: v["multimodal"].as_bool().unwrap(),
    }
}

fn class_of(s: &str) -> ClientClass {
    match s {
        "opencode" => ClientClass::Opencode,
        "kimi-code" => ClientClass::KimiCode,
        "mcode" => ClientClass::Mcode,
        "anthropic-sdk" => ClientClass::AnthropicSdk,
        other => panic!("未知客户端 {other}"),
    }
}

#[test]
fn model_info_matches_ts() {
    let t = table();
    for c in arr(&t, "codes") {
        let code = c["code"].as_str().unwrap();
        assert_eq!(model_info_of(code), info_of(&c["expect"]), "{code:?}");
    }
    assert_eq!(DEFAULT_MODEL_INFO, info_of(&t["defaultInfo"]));
}

#[test]
fn model_table_matches_ts() {
    let t = table();
    let want = t["modelTable"].as_object().unwrap();
    assert_eq!(MODEL_INFO.len(), want.len(), "模型条数不一致");
    for (name, info) in MODEL_INFO {
        let w = want
            .get(*name)
            .unwrap_or_else(|| panic!("期望表缺模型 {name}"));
        assert_eq!(*info, info_of(w), "{name}");
    }
}

#[test]
fn presets_match_ts() {
    let t = table();
    let want = arr(&t, "presets");
    assert_eq!(CLIENT_PRESETS.len(), want.len(), "预设条数不一致");
    for (p, w) in CLIENT_PRESETS.iter().zip(want) {
        assert_eq!(p.id.as_str(), w["id"].as_str().unwrap());
        assert_eq!(p.name, w["name"].as_str().unwrap());
        assert_eq!(p.models_shape.as_str(), w["modelsShape"].as_str().unwrap());
        assert_eq!(p.preferred_output, w["preferredOutput"].as_i64().unwrap());
        assert_eq!(
            p.context_channel.as_str(),
            w["contextChannel"].as_str().unwrap()
        );
        assert_eq!(p.context_field, w["contextField"].as_str().unwrap());
        assert_eq!(p.config_path, w["configPath"].as_str().unwrap());
        assert_eq!(p.compact_rule, w["compactRule"].as_str().unwrap());
    }
}

#[test]
fn preset_of_matches_ts() {
    let t = table();
    for c in arr(&t, "presetOf") {
        let id = c["id"].as_str().unwrap();
        let got = preset_of(class_of(id));
        assert_eq!(got.id.as_str(), id);
        assert_eq!(got.name, c["expect"]["name"].as_str().unwrap());
    }
}

#[test]
fn detect_client_matches_ts() {
    let t = table();
    for c in arr(&t, "detect") {
        let mut headers: BTreeMap<String, String> = BTreeMap::new();
        for (k, v) in c["headers"]
            .as_str()
            .map(|s| serde_json::from_str::<Value>(s).unwrap())
            .unwrap()
            .as_object()
            .unwrap()
        {
            headers.insert(k.clone(), v.as_str().unwrap().to_owned());
        }
        let got = detect_client(c["path"].as_str().unwrap(), &headers);
        let want = c["expect"].as_str().unwrap();
        if want == "unknown" {
            assert!(got.is_none(), "{} / {:?}", c["path"], c["headers"]);
        } else {
            assert_eq!(
                got.expect("应识别出客户端").as_str(),
                want,
                "{} / {:?}",
                c["path"],
                c["headers"]
            );
        }
    }
}

#[test]
fn effort_list_matches_ts() {
    let t = table();
    for c in arr(&t, "effort") {
        let v = py_loads(c["input"].as_str().unwrap()).unwrap();
        let want: Vec<&str> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(effort_list_of(&v), want, "{}", c["input"]);
    }
}

#[test]
fn enrich_model_matches_ts() {
    let t = table();
    for c in arr(&t, "enrich") {
        let v = py_loads(c["input"].as_str().unwrap()).unwrap();
        let PyVal::Dict(d) = v else {
            panic!("输入应是 dict");
        };
        let got = py_dumps(&PyVal::Dict(enrich_model_dict(&d))).unwrap();
        assert_eq!(got, c["expect"].as_str().unwrap(), "{}", c["input"]);
    }
}
