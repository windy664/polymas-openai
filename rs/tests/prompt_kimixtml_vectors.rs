//! 判据：Rust 的 `prompt/kimixtml`（第一刀：模板常量 + 基础装配）必须与 **TS 实现**逐条一致。
//!
//! 期望表由 `tools/gen_prompt_kimixtml_vectors.mjs` 直接 import
//! `src/prompt/kimixtml.ts` 产出（只调 TS 实现，不读 `rs/` 任何代码）。
//! 生表：`node tools/gen_prompt_kimixtml_vectors.mjs --write`；校验：`--check`。
//!
//! ⚠️ 值输入存 **JSON 文本**，Rust 侧用 `py_loads` 还原（IndexMap 保序），
//! 因为 `jsonCompact` 的输出键序是契约。

use polymas::prompt::kimixtml::{
    RenderCall, XTML_CLOSE, XTML_EOM, XTML_OPEN, XTML_SEP, close_tag, deep_sort_value,
    escape_attr_value, json_compact, kimi_system_note, message_block, normalize_tool_arguments,
    normalize_tool_result_messages, open_tag, parse_arguments_object, render_kimi_native_history,
    render_tool_declare, render_tools_block, tool_call_id_index, xtml_type, xtml_value,
};
use polymas::protocol::index::JsonDiag;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use polymas::protocol::tags::tool_specs;
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/prompt_kimixtml_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_prompt_kimixtml_vectors.mjs --write）")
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

fn attrs_of(v: &Value) -> Vec<(String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|p| {
            let a = p.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

#[test]
fn consts_match_ts() {
    let t = table();
    assert_eq!(XTML_OPEN, t["consts"]["XTML_OPEN"].as_str().unwrap());
    assert_eq!(XTML_CLOSE, t["consts"]["XTML_CLOSE"].as_str().unwrap());
    assert_eq!(XTML_SEP, t["consts"]["XTML_SEP"].as_str().unwrap());
    assert_eq!(XTML_EOM, t["consts"]["XTML_EOM"].as_str().unwrap());
}

#[test]
fn json_compact_matches_ts() {
    let t = table();
    let cases = arr(&t, "jsonCompact");
    assert!(cases.len() >= 17, "用例被删了（应 ≥17）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            json_compact(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn deep_sort_matches_ts() {
    let t = table();
    let cases = arr(&t, "deepSort");
    assert!(cases.len() >= 17, "用例被删了（应 ≥17）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            json_compact(&deep_sort_value(&v)),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn tool_declare_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolDeclare");
    assert!(cases.len() >= 6, "用例被删了（应 ≥6）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            render_tool_declare(&v),
            c["expect"].as_str().map(str::to_owned),
            "{}",
            c["input"]
        );
    }
}

#[test]
fn escape_matches_ts() {
    let t = table();
    let cases = arr(&t, "escape");
    assert!(cases.len() >= 7, "用例被删了（应 ≥7）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        assert_eq!(escape_attr_value(s), c["expect"].as_str().unwrap(), "{s:?}");
    }
}

#[test]
fn tags_match_ts() {
    let t = table();
    let opens = arr(&t, "openTags");
    assert!(opens.len() >= 4, "openTags 用例被删了（应 ≥4）");
    for c in opens {
        let attrs = attrs_of(&c["attrs"]);
        let refs: Vec<(&str, &str)> = attrs
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        assert_eq!(
            open_tag(c["tag"].as_str().unwrap(), &refs),
            c["expect"].as_str().unwrap()
        );
    }
    let closes = arr(&t, "closeTags");
    assert!(closes.len() >= 4, "closeTags 用例被删了（应 ≥4）");
    for c in closes {
        assert_eq!(
            close_tag(c["tag"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
}

#[test]
fn blocks_and_notes_match_ts() {
    let t = table();
    let blocks = arr(&t, "blocks");
    assert!(blocks.len() >= 4, "blocks 用例被删了（应 ≥4）");
    for c in blocks {
        let attrs = attrs_of(&c["attrs"]);
        let refs: Vec<(&str, &str)> = attrs
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        assert_eq!(
            message_block(&refs, c["body"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
    let notes = arr(&t, "notes");
    assert!(notes.len() >= 3, "notes 用例被删了（应 ≥3）");
    for c in notes {
        assert_eq!(
            kimi_system_note(c["input"].as_str().unwrap()),
            c["expect"].as_str().unwrap()
        );
    }
}

#[test]
fn xtml_value_and_type_match_ts() {
    let t = table();
    let types = arr(&t, "xtmlType");
    assert!(types.len() >= 17, "xtmlType 用例被删了（应 ≥17）");
    for c in types {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            xtml_type(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
    let values = arr(&t, "xtmlValue");
    assert!(values.len() >= 17, "xtmlValue 用例被删了（应 ≥17）");
    for c in values {
        let v = load(c["input"].as_str().unwrap());
        assert_eq!(
            xtml_value(&v),
            c["expect"].as_str().unwrap(),
            "{}",
            c["input"]
        );
    }
}

fn triples(v: &Value) -> Vec<(String, String, String)> {
    v.as_array()
        .unwrap()
        .iter()
        .map(|x| {
            let a = x.as_array().unwrap();
            (
                a[0].as_str().unwrap().to_owned(),
                a[1].as_str().unwrap().to_owned(),
                a[2].as_str().unwrap().to_owned(),
            )
        })
        .collect()
}

#[test]
fn parse_arguments_matches_ts() {
    let t = table();
    let cases = arr(&t, "parse");
    assert!(cases.len() >= 25, "parse 用例被删了（应 ≥25）");
    for c in cases {
        let s = c["input"].as_str().unwrap();
        let got = parse_arguments_object(s);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.ok(), Some(triples(&c["args"])), "{s:?}");
        } else {
            assert!(got.is_err(), "{s:?} 应解析失败");
        }
    }
}

#[test]
fn normalize_arguments_matches_ts() {
    let t = table();
    let cases = arr(&t, "norm");
    assert!(cases.len() >= 11, "norm 用例被删了（应 ≥11）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let got = normalize_tool_arguments(&v);
        if c["ok"].as_bool().unwrap() {
            let na = got.expect("应成功");
            assert_eq!(na.args, triples(&c["args"]), "{}", c["input"]);
            assert_eq!(
                na.json_block.as_deref(),
                c["jsonBlock"].as_str(),
                "{}（jsonBlock）",
                c["input"]
            );
        } else {
            assert!(got.is_err(), "{} 应报类型错误", c["input"]);
        }
    }
}

#[test]
fn id_index_matches_ts() {
    let t = table();
    let cases = arr(&t, "idIndex");
    assert!(cases.len() >= 12, "idIndex 用例被删了（应 ≥12）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let m = tool_call_id_index(&v);
        let mut got: Vec<(String, u64, Option<String>)> = m
            .into_iter()
            .map(|(k, (pos, name))| (k, pos as u64, name))
            .collect();
        got.sort_by(|a, b| a.0.cmp(&b.0));
        let mut want: Vec<(String, u64, Option<String>)> = c["expect"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| {
                let kv = e.as_array().unwrap();
                let pos = kv[1].as_array().unwrap()[0].as_u64().unwrap();
                let name = kv[1].as_array().unwrap()[1].as_str().map(str::to_owned);
                (kv[0].as_str().unwrap().to_owned(), pos, name)
            })
            .collect();
        want.sort_by(|a, b| a.0.cmp(&b.0));
        assert_eq!(got, want, "{}", c["input"]);
    }
}

#[test]
fn reorder_matches_ts() {
    let t = table();
    let cases = arr(&t, "reorder");
    assert!(cases.len() >= 11, "reorder 用例被删了（应 ≥11）");
    for c in cases {
        let v = load(c["input"].as_str().unwrap());
        let PyVal::List(msgs) = v else {
            panic!("reorder 输入应是数组");
        };
        let r = normalize_tool_result_messages(&msgs);
        let got: Vec<String> = r
            .msgs
            .iter()
            .map(|m| py_dumps(m).expect("dumps 不该失败"))
            .collect();
        let want: Vec<&str> = c["expect"]["msgs"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap())
            .collect();
        assert_eq!(got, want, "{}", c["label"]);
        assert_eq!(
            r.aligned as i64,
            c["expect"]["aligned"].as_i64().unwrap(),
            "{}（aligned）",
            c["label"]
        );
    }
}

#[test]
fn tools_block_matches_ts() {
    let t = table();
    let cases = arr(&t, "toolsBlock");
    assert!(cases.len() >= 6, "toolsBlock 用例被删了（应 ≥6）");
    for c in cases {
        let v = load(c["calls"].as_str().unwrap());
        let PyVal::List(items) = v else {
            panic!("calls 应是数组");
        };
        let calls: Vec<RenderCall> = items
            .iter()
            .map(|it| {
                let PyVal::Dict(d) = it else {
                    panic!("call 应是 dict");
                };
                let PyVal::Str(name) = d.get("name").unwrap() else {
                    panic!("name 应是字符串");
                };
                RenderCall {
                    name: name.clone(),
                    args: d.get("args").cloned().unwrap_or(PyVal::None),
                }
            })
            .collect();
        let got = render_tools_block(&calls);
        if c["ok"].as_bool().unwrap() {
            assert_eq!(got.ok().as_deref(), c["expect"].as_str(), "{}", c["calls"]);
        } else {
            assert!(got.is_err(), "{} 应报类型错误", c["calls"]);
        }
    }
}

#[test]
fn history_matches_ts() {
    let t = table();
    let cases = arr(&t, "history");
    assert!(cases.len() >= 33, "history 用例被删了（应 ≥33）");
    let tools_v = load(t["histTools"].as_str().unwrap());
    let specs = tool_specs(&tools_v);
    let allowed: Vec<String> = ["shell", "write", "probe_tool", "anytool"]
        .iter()
        .map(|s| (*s).to_owned())
        .collect();
    for c in cases {
        let label = c["label"].as_str().unwrap();
        let msgs = load(c["messages"].as_str().unwrap());
        let PyVal::List(list) = msgs else {
            panic!("{label}: messages 应是数组");
        };
        let decl = c["tools"].as_str().map(load);
        let mut diag = JsonDiag::new();
        let got = render_kimi_native_history(
            &list,
            c["lastUser"].as_i64().unwrap(),
            c["forwardSystem"].as_bool().unwrap(),
            &allowed,
            &specs,
            &mut diag,
            decl.as_ref(),
        );
        let want_diag = load(c["diag"].as_str().unwrap());
        let mut got_diag = PyDict::new();
        for (k, v) in diag.0.iter() {
            got_diag.set(k.clone(), v.clone());
        }
        assert_eq!(PyVal::Dict(got_diag), want_diag, "{label}（diag）");
        match c["err"].as_str() {
            Some(msg) => assert!(got.is_err(), "{label} 应抛异常：{msg}"),
            None => {
                let blocks = got.expect("不该抛异常");
                match c["blocks"].as_array() {
                    None => assert!(blocks.is_none(), "{label}: TS 返回 null 而 Rust 返回了数组"),
                    Some(want) => {
                        let got = blocks
                            .unwrap_or_else(|| panic!("{label}: TS 返回了数组，Rust 却返回 None"));
                        let want: Vec<&str> = want.iter().map(|b| b.as_str().unwrap()).collect();
                        assert_eq!(got, want, "{label}");
                    }
                }
            }
        }
    }
}
