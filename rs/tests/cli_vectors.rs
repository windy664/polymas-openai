//! 判据：`cli.ts` 第一刀（纯助手 + `--parse` / `--batch` / `--env-facts` /
//! `--upstream-batch`）必须与 TS 实现逐字一致。
//!
//! 期望表由 `tools/gen_cli_vectors.mjs` **真跑 TS CLI** 产出（不是复刻实现）。

use std::collections::BTreeMap;

use polymas::cli::{
    CLI_DEFAULT_ALLOWED, batch, catalog_cases, chat_cases, deep_copy, dump_ascii, env_facts,
    frames_cases, http_cases, log_cases, parse_file, prompt_batch, py_dict_to_str_map, quote_ascii,
    read_text, reasoning_cases, run_one, runtime_cases, select_cases, speed_cases, stream_cases,
    tokens_cases, upstream_batch, upstream_cases,
};
use polymas::config::MapEnv;
use polymas::protocol::pyjson::{PyDict, PyVal, py_dumps, py_loads};
use serde_json::{Value, json};

const TABLE: &str = "../tools/fixtures/cli_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_cli_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn arr<'a>(t: &'a Value, key: &str) -> &'a Vec<Value> {
    t[key]
        .as_array()
        .unwrap_or_else(|| panic!("期望表缺 {key}"))
}

fn dumps(v: &PyVal) -> String {
    py_dumps(v).expect("dumps 不该失败")
}

fn as_str(v: &Value) -> &str {
    v.as_str().expect("期望值应是字符串")
}

/// 逐字对拍；不一致时只打印**第一处差异**的上下文（大 JSON 里好定位）。
fn assert_dump_eq(got: &str, want: &str, ctx: &str) {
    if got == want {
        return;
    }
    let mut i = 0;
    for (a, b) in got.chars().zip(want.chars()) {
        if a != b {
            break;
        }
        i += a.len_utf8();
    }
    let lo = i.saturating_sub(120);
    let hi_g = (i + 120).min(got.len());
    let hi_w = (i + 120).min(want.len());
    panic!(
        "{ctx} 第一处差异在第 {i} 字节\n  got: …{}\n want: …{}",
        &got[lo..hi_g],
        &want[lo..hi_w]
    );
}

fn allowed_of(c: &Value) -> Vec<String> {
    c["allowed"]
        .as_array()
        .unwrap()
        .iter()
        .map(|x| x.as_str().unwrap().to_owned())
        .collect()
}

/// `--parse` / 单条：`runOne(readText(text), allowed)` 的 JSON 文本。
#[test]
fn run_one_matches_ts() {
    let t = table();
    for c in arr(&t, "runOne") {
        let got = dumps(&PyVal::Dict(run_one(
            &read_text(as_str(&c["text"])),
            &allowed_of(c),
        )));
        assert_eq!(got, as_str(&c["expect"]), "{}（runOne）", c["id"]);
    }

    let p = &t["parse"];
    let got = parse_file(as_str(&p["text"]));
    assert_eq!(got, as_str(&p["expect"]), "parse_file");
    // 默认白名单就是 TS 里那份 13 个工具
    assert_eq!(CLI_DEFAULT_ALLOWED.len(), 13);
    assert_eq!(CLI_DEFAULT_ALLOWED[0], "edit");
}

/// `--batch`：index + 文件集合 ⇒ `{id: runOne}`；`file: null` 跳过。
#[test]
fn batch_matches_ts() {
    let t = table();
    let cases = arr(&t, "runOne");
    let mut files: BTreeMap<String, String> = BTreeMap::new();
    let mut items: Vec<Value> = Vec::new();
    for c in cases {
        let name = format!("{}.txt", as_str(&c["id"]));
        files.insert(name.clone(), as_str(&c["text"]).to_owned());
        items.push(json!({"id": as_str(&c["id"]), "file": name}));
    }
    items.push(json!({"id": "nofile", "file": null}));
    let index = json!({"allowed": cases[0]["allowed"], "items": items}).to_string();

    let out = batch(&index, &files).expect("batch 不该失败");
    let parsed = py_loads(&out).expect("batch 输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("batch 输出不是 dict")
    };
    assert!(d.get("nofile").is_none(), "file=null 应被跳过");
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（batch）");
    }
    // 索引不是 dict ⇒ 报错
    assert!(batch("[]", &files).is_err());
    // 文件缺失 ⇒ 报错（不是静默跳过）
    let missing =
        json!({"allowed": ["read"], "items": [{"id": "x", "file": "nope.txt"}]}).to_string();
    assert!(batch(&missing, &files).is_err());
}

/// `--env-facts`：facts 键序必须保住（insertion order，不是字典序）。
#[test]
fn env_facts_matches_ts() {
    let t = table();
    let cases = arr(&t, "envFacts");
    let input = json!({"cases": cases.iter().map(|c| {
        json!({"id": as_str(&c["id"]), "facts": c["facts"], "extra": as_str(&c["extra"])})
    }).collect::<Vec<_>>()})
    .to_string();
    let out = env_facts(&input).expect("env_facts 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（env-facts）");
    }
    assert!(env_facts("[]").is_err());
}

fn env_of(v: &Value) -> MapEnv {
    let mut env = MapEnv::new();
    for (k, x) in v.as_object().unwrap() {
        env = env.with(k, x.as_str().unwrap());
    }
    env
}

/// `--upstream-batch`：requestShape 的十个字段逐字一致。
#[test]
fn upstream_batch_matches_ts() {
    let t = table();
    let up = &t["upstream"];
    let env = env_of(&up["env"]);
    let mut files: BTreeMap<String, String> = BTreeMap::new();
    let mut items: Vec<Value> = Vec::new();
    for c in arr(up, "cases") {
        let name = format!("{}.json", as_str(&c["id"]));
        files.insert(name.clone(), json!({"want": c["want"]}).to_string());
        items.push(json!({"id": as_str(&c["id"]), "file": name}));
    }
    let index = json!({"items": items}).to_string();
    let out = upstream_batch(
        &env,
        &index,
        &files,
        "app",
        "m",
        "",
        1_700_000_000,
        "0001234567890123456789012",
    )
    .expect("upstream_batch 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in arr(up, "cases") {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（upstream）");
    }
    // 缺文件 ⇒ 报错
    let missing = json!({"items": [{"id": "x", "file": "nope.json"}]}).to_string();
    assert!(upstream_batch(&env, &missing, &files, "app", "m", "", 0, "1").is_err());
}

/// `--tokens-cases`：3 种 kind + 未知 kind ⇒ `Error: 未知用例 kind: …`。
#[test]
fn tokens_cases_match_ts() {
    let t = table();
    let cases = arr(&t, "tokens");
    let input =
        json!({"cases": cases.iter().map(|c| c["case"].clone()).collect::<Vec<_>>()}).to_string();
    let out = tokens_cases(&input).expect("tokens_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（tokens）");
    }
    assert!(tokens_cases("[]").is_err());
}

/// `--frames-cases`：9 种 kind（含 heartbeat 的注入队列/时钟）+ 3 种错误形态。
#[test]
fn frames_cases_match_ts() {
    let t = table();
    let fx = &t["frames"];
    let cases = fx["cases"].as_array().unwrap();
    let input = json!({
        "now": fx["now"],
        "cases": cases.iter().map(|c| c["case"].clone()).collect::<Vec<_>>(),
    })
    .to_string();
    let out = frames_cases(&input).expect("frames_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（frames）");
    }
    assert!(frames_cases("[]").is_err());
}

/// `--http-cases`：GET 分派 / POST 早退 / 非法 Content-Length 的「异常」形态。
#[test]
fn http_cases_match_ts() {
    let t = table();
    let http = &t["http"];
    // ⚠️ 输入必须以**原文**传入（serde_json 会把对象键排序，丢掉插入序 ⇒ 与 TS 不同）
    let out = http_cases(as_str(&http["fixture_json"])).expect("http_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in http["cases"].as_array().unwrap() {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（http）");
    }
    assert!(http_cases("[]").is_err());
}

/// `--reasoning-cases`：strip / sanitize / gate / tool_calls；未知 kind 让整批中止。
#[test]
fn reasoning_cases_match_ts() {
    let t = table();
    let cases = arr(&t, "reasoning");
    let input = json!({
        "cases": cases.iter().map(|c| c["case"].clone()).collect::<Vec<_>>(),
    })
    .to_string();
    let out = reasoning_cases(&input).expect("reasoning_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（reasoning）");
    }
    // TS 的 runReasoningCase 不 catch ⇒ 未知 kind 直接让进程非零退出
    assert!(reasoning_cases(r#"{"cases":[{"id":"x","kind":"nope"}]}"#).is_err());
}

/// `--prompt-batch`：compact / forward_system / tools / 多轮 / 工具轨迹；缺文件报错。
#[test]
fn prompt_batch_matches_ts() {
    let t = table();
    let p = &t["prompt"];
    let index = as_str(&p["index_json"]);
    let cases = arr(p, "cases");
    let mut files = BTreeMap::new();
    for c in cases {
        files.insert(
            format!("{}.json", as_str(&c["id"])),
            as_str(&c["rec_json"]).to_owned(),
        );
    }
    // ⚠️ 干净环境：生成器用只带 PATH 的 env 跑 TS ⇒ Rust 用空 MapEnv 对齐
    let out = prompt_batch(&MapEnv::new(), index, &files).expect("prompt_batch 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    for c in cases {
        let id = as_str(&c["id"]);
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_eq!(dumps(got), as_str(&c["expect"]), "{id}（prompt）");
    }
    assert!(prompt_batch(&MapEnv::new(), index, &BTreeMap::new()).is_err());
}

/// `--upstream-cases`：16 种 kind；分组切换 env（env 凭证 / cookie 文件 / sidecar）。
#[test]
fn upstream_cases_match_ts() {
    let t = table();
    for g in arr(&t, "upstreamGroups") {
        let tmp = as_str(&g["tmp"]);
        // 素材写到与 TS 相同的固定临时目录（fixture 里的 tmp 是固定值，不是随机路径）
        if let Some(files) = g["files"].as_object() {
            for (rel, text) in files {
                let p = format!("{tmp}/{rel}");
                if let Some(dir) = std::path::Path::new(&p).parent() {
                    std::fs::create_dir_all(dir).expect("建临时目录");
                }
                std::fs::write(&p, as_str(text)).expect("写临时素材");
            }
        }
        let mut env = MapEnv::new();
        for (k, v) in g["env"].as_object().unwrap() {
            env = env.with(k, v.as_str().unwrap());
        }
        let cases = g["cases"].as_array().unwrap();
        let input = json!({
            "cases": cases.iter().map(|c| c["case"].clone()).collect::<Vec<_>>(),
        })
        .to_string();
        let out = upstream_cases(&env, &input, tmp).expect("upstream_cases 不该失败");
        let parsed = py_loads(&out).expect("输出应是 JSON");
        let PyVal::Dict(d) = &parsed else {
            panic!("输出不是 dict")
        };
        for c in cases {
            let id = as_str(&c["id"]);
            let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
            assert_eq!(
                dumps(got),
                as_str(&c["expect"]),
                "{id}（upstream / {}）",
                g["name"]
            );
        }
    }
    // TS 的 runUpstreamCaseInner 抛出去 ⇒ 整批中止
    assert!(
        upstream_cases(
            &MapEnv::new(),
            r#"{"cases":[{"id":"x","kind":"nope"}]}"#,
            ""
        )
        .is_err()
    );
}

/// `--chat-cases`：114 个非流式全链用例（复用 `tools/fixtures/chat_cases.json`）。
#[test]
fn chat_cases_match_ts() {
    let t = table();
    let raw = std::fs::read_to_string("../tools/fixtures/chat_cases.json").expect("读 chat_cases");
    let out = chat_cases(&raw).expect("chat_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    let expect = t["chat"]["expect"].as_object().expect("chat.expect");
    assert_eq!(expect.len(), 114, "用例数变了 ⇒ 同步更新文档");
    for (id, want) in expect {
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_dump_eq(
            &dumps(got),
            want.as_str().unwrap(),
            &format!("{id}（chat）"),
        );
    }
}

/// `--stream-cases`：84 个流式用例；跳过 9 个（sink 写异常 / 中途抛 / 心跳写入）。
#[test]
fn stream_cases_match_ts() {
    let t = table();
    let raw =
        std::fs::read_to_string("../tools/fixtures/stream_cases.json").expect("读 stream_cases");
    let out = stream_cases(&raw).expect("stream_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    let expect = t["stream"]["expect"].as_object().expect("stream.expect");
    let skip: Vec<&str> = t["stream"]["skip"]
        .as_array()
        .expect("stream.skip")
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    assert_eq!(expect.len(), 84, "用例数变了 ⇒ 同步更新文档");
    let mut checked = 0;
    for (id, want) in expect {
        if skip.contains(&id.as_str()) {
            continue;
        }
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_dump_eq(
            &dumps(got),
            want.as_str().unwrap(),
            &format!("{id}（stream）"),
        );
        checked += 1;
    }
    assert_eq!(checked, 84 - skip.len(), "跳过数量与文档不符");
}

/// `--select-cases`：44 个纯选路用例（输出是 ensure_ascii 的 dumpAscii 文本）。
#[test]
fn select_cases_match_ts() {
    let t = table();
    let sel = &t["select"];
    let raw = std::fs::read_to_string(format!("../{}", as_str(&sel["fixture"])))
        .expect("读 select_cases");
    let got = select_cases(&raw).expect("select_cases 不该失败");
    assert_dump_eq(&got, as_str(&sel["text"]), "select");
}

/// `--speed-cases`：整段 pyDump 文本（含 NaN/Infinity）逐字对拍；文件系统用固定 tmp。
#[test]
fn speed_cases_match_ts() {
    let t = table();
    let sp = &t["speed"];
    let raw =
        std::fs::read_to_string(format!("../{}", as_str(&sp["fixture"]))).expect("读 speed_cases");
    let got = speed_cases(&raw, as_str(&sp["tmp"])).expect("speed_cases 不该失败");
    assert_dump_eq(&got, as_str(&sp["text"]), "speed");
}

/// `--log-cases`：54 个日志用例（真文件系统；TZ=UTC 对齐 human 的 hms）。
#[test]
fn log_cases_match_ts() {
    let t = table();
    let lg = &t["log"];
    let raw =
        std::fs::read_to_string(format!("../{}", as_str(&lg["fixture"]))).expect("读 log_cases");
    let out = log_cases(&raw, as_str(&lg["tmp"])).expect("log_cases 不该失败");
    let parsed = py_loads(&out).expect("输出应是 JSON");
    let PyVal::Dict(d) = &parsed else {
        panic!("输出不是 dict")
    };
    let expect = lg["expect"].as_object().expect("log.expect");
    assert_eq!(expect.len(), 54, "用例数变了 ⇒ 同步更新文档");
    for (id, want) in expect {
        let got = d.get(id).unwrap_or_else(|| panic!("缺 {id}"));
        assert_dump_eq(&dumps(got), want.as_str().unwrap(), &format!("{id}（log）"));
    }
}

/// `--runtime-cases`：83 个运行时用例（输出 dumpAscii 文本；trace 用真 tmp）。
#[test]
fn runtime_cases_match_ts() {
    let t = table();
    let rt = &t["runtime"];
    let raw = std::fs::read_to_string(format!("../{}", as_str(&rt["fixture"])))
        .expect("读 runtime_cases");
    let got = runtime_cases(&raw, as_str(&rt["tmp"])).expect("runtime_cases 不该失败");
    let skip: Vec<&str> = rt["skip"]
        .as_array()
        .expect("runtime.skip")
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let mut want = as_str(&rt["text"]).to_owned();
    let mut got2 = got.clone();
    for id in &skip {
        want = strip_json_member(&want, id);
        got2 = strip_json_member(&got2, id);
    }
    assert_dump_eq(&got2, &want, "runtime");
}

/// 从 dumpAscii 文本里删掉顶层成员 `"<id>": <value>`（用于跳过不可表达的用例）。
fn strip_json_member(text: &str, id: &str) -> String {
    let key = format!("\"{id}\": ");
    let Some(k) = text.find(&key) else {
        return text.to_owned();
    };
    let vstart = k + key.len();
    let bytes = text.as_bytes();
    let mut depth = 0i32;
    let mut in_str = false;
    let mut esc = false;
    let mut end = vstart;
    for (i, &b) in bytes.iter().enumerate().skip(vstart) {
        let c = b as char;
        if in_str {
            if esc {
                esc = false;
            } else if c == '\\' {
                esc = true;
            } else if c == '"' {
                in_str = false;
            }
            continue;
        }
        match c {
            '"' => in_str = true,
            '{' | '[' => depth += 1,
            '}' | ']' => {
                depth -= 1;
                if depth == 0 {
                    end = i + 1;
                    break;
                }
            }
            _ => {}
        }
    }
    let mut start = k;
    let mut finish = end;
    if text[finish..].starts_with(", ") {
        finish += 2;
    } else if k >= 2 && &text[k - 2..k] == ", " {
        start = k - 2;
    }
    format!("{}{}", &text[..start], &text[finish..])
}

/// `--catalog-cases`：72 个目录/档位用例（跳过 3 个孤立代理项用例）。
#[test]
fn catalog_cases_match_ts() {
    let t = table();
    let cat = &t["catalog"];
    let raw = std::fs::read_to_string(format!("../{}", as_str(&cat["fixture"])))
        .expect("读 catalog_cases");
    let got = catalog_cases(&raw, as_str(&cat["tmp"])).expect("catalog_cases 不该失败");
    let skip: Vec<&str> = cat["skip"]
        .as_array()
        .expect("catalog.skip")
        .iter()
        .map(|v| v.as_str().unwrap())
        .collect();
    let mut want = as_str(&cat["text"]).to_owned();
    let mut got2 = got.clone();
    for id in &skip {
        want = strip_json_member(&want, id);
        got2 = strip_json_member(&got2, id);
    }
    assert_dump_eq(&got2, &want, "catalog");
}

/// 纯助手：`quoteAscii` 的转义表（Python `json.dumps(ensure_ascii=True)`）。
#[test]
fn quote_ascii_escapes() {
    assert_eq!(quote_ascii("a\"b\\c"), r#""a\"b\\c""#);
    assert_eq!(quote_ascii("\n\r\t\x08\x0c"), r#""\n\r\t\b\f""#);
    assert_eq!(quote_ascii("中"), r#""\u4e2d""#);
    assert_eq!(quote_ascii("\u{7f}"), r#""\u007f""#);
    // 非 BMP 走代理对（与 Python 的 \uXXXX\uXXXX 一致）
    assert_eq!(quote_ascii("😀"), r#""\ud83d\ude00""#);
}

/// `dumpAscii`：Python `json.dumps(ensure_ascii=True)` 的容器形状
/// （键加引号、分隔符 `", "` / `": "`、保插入序）。
#[test]
fn dump_ascii_shapes() {
    let v = py_loads(r#"{"b": [1, "x"], "a": {"n": null, "t": true}}"#).unwrap();
    assert_eq!(
        dump_ascii(&v),
        r#"{"b": [1, "x"], "a": {"n": null, "t": true}}"#
    );
    assert_eq!(dump_ascii(&py_loads("[]").unwrap()), "[]");
    assert_eq!(dump_ascii(&py_loads("{}").unwrap()), "{}");
    assert_eq!(dump_ascii(&py_loads(r#""中""#).unwrap()), r#""\u4e2d""#);
}

/// `pyDictToStrMap` 保插入序且非字符串值按 `str()` 落串。
#[test]
fn dict_to_str_map_order_and_str() {
    let mut d = PyDict::new();
    d.set("b", PyVal::Num(polymas::protocol::pyjson::PyNum::new("1")));
    d.set("a", PyVal::Str("x".to_owned()));
    d.set("c", PyVal::Bool(true));
    let m = py_dict_to_str_map(&d);
    let keys: Vec<&String> = m.keys().collect();
    assert_eq!(keys, vec!["b", "a", "c"]);
    assert_eq!(m["b"], "1");
    assert_eq!(m["c"], "True");
}

/// `deepCopy`：深拷贝后改原值不影响副本（数字保留原始字面量）。
#[test]
fn deep_copy_is_independent() {
    let mut v = py_loads(r#"{"a": [1, {"b": 2.50}]}"#).unwrap();
    let c = deep_copy(&v);
    if let PyVal::Dict(d) = &mut v {
        d.set("a", PyVal::Num(polymas::protocol::pyjson::PyNum::new("9")));
    }
    assert_eq!(
        dumps(&c),
        dumps(&py_loads(r#"{"a": [1, {"b": 2.50}]}"#).unwrap())
    );
    assert_eq!(dumps(&v), r#"{"a": 9}"#);
}

/// `readText`：universal newlines（CRLF / CR ⇒ LF），不碰单独的 LF。
#[test]
fn read_text_newlines() {
    assert_eq!(read_text("a\r\nb\rc\nd"), "a\nb\nc\nd");
    assert_eq!(read_text("a\nb"), "a\nb");
}
