//! 判据：Rust 的 upstream 纯函数层必须与 **TS 实现**逐条一致。
//!
//! 覆盖 headers（含 urllib 两处改写）/ body（键序=字节序）/ sse（分块边界、CR、坏 JSON、非 dict）。

use polymas::config::MapEnv;
use polymas::upstream::body::{ChatBodyInput, build_chat_body};
use polymas::upstream::config::UpstreamConfig;
use polymas::upstream::headers::{build_headers, wire_headers};
use polymas::upstream::sse::{SseParser, chat_once, parse_sse_chunks};
use serde_json::Value;

const TABLE: &str = "../tools/fixtures/upstream_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_upstream_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn pairs(v: &Value) -> Vec<(String, String)> {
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

fn cfg_from(v: &Value) -> UpstreamConfig {
    // 判据只需要这三项（headers 只读它们）
    UpstreamConfig {
        cookie: v["cookie"].as_str().unwrap_or("").to_owned(),
        token: v["token"].as_str().unwrap_or("").to_owned(),
        zhsuid: v["zhsuid"].as_str().unwrap_or("").to_owned(),
        ..Default::default()
    }
}

#[test]
fn headers_match_ts() {
    let t = table();
    let cases = t["headers"].as_array().unwrap();
    assert!(cases.len() >= 4);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let cfg = cfg_from(&c["cfg"]);
        let sse = c["sse"].as_bool().unwrap();
        let built = build_headers(&cfg, sse);
        assert_eq!(built, pairs(&c["built"]), "{id}：header 列表不一致");
        assert_eq!(
            wire_headers(&built),
            pairs(&c["wire"]),
            "{id}：上线 header 不一致"
        );
    }
}

#[test]
fn bodies_match_ts() {
    let t = table();
    let cases = t["bodies"].as_array().unwrap();
    assert!(cases.len() >= 6);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let i = &c["input"];
        let mut env = MapEnv::new();
        if let Some(map) = c["env"].as_object() {
            for (k, v) in map {
                env = env.with(k, v.as_str().unwrap_or(""));
            }
        }
        let input = ChatBodyInput {
            app_code: i["appCode"].as_str().unwrap().to_owned(),
            question: i["question"].as_str().unwrap().to_owned(),
            model: i["model"].as_str().unwrap().to_owned(),
            user_nid: i["userNid"].as_str().unwrap().to_owned(),
            clean_time: i
                .get("cleanTime")
                .and_then(|v| v.as_str())
                .map(|s| s.to_owned()),
            now: i["now"].as_i64().unwrap(),
            rand: i["rand"].as_str().unwrap().to_owned(),
            file_ids: Vec::new(),
        };
        let got = build_chat_body(&input, &env);
        assert_eq!(
            got.json,
            c["json"].as_str().unwrap(),
            "{id}：body JSON 不一致"
        );
        assert_eq!(
            got.msg_id,
            c["msg_id"].as_str().unwrap(),
            "{id}：msgId 不一致"
        );
    }
}

#[test]
fn sse_matches_ts() {
    let t = table();
    let cases = t["sse"].as_array().unwrap();
    assert!(cases.len() >= 12);
    for c in cases {
        let id = c["id"].as_str().unwrap();
        let chunks: Vec<Vec<u8>> = c["chunks"]
            .as_array()
            .unwrap()
            .iter()
            .map(|arr| {
                arr.as_array()
                    .unwrap()
                    .iter()
                    .map(|b| b.as_u64().unwrap() as u8)
                    .collect()
            })
            .collect();
        let refs: Vec<&[u8]> = chunks.iter().map(|c| c.as_slice()).collect();
        let (events, error) = parse_sse_chunks(&refs);
        let want: Vec<(String, String)> = c["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| {
                let a = e.as_array().unwrap();
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        assert_eq!(events, want, "{id}：事件不一致");
        assert_eq!(error.as_deref(), c["error"].as_str(), "{id}：错误不一致");
    }
}

/// 分块喂法的等价性：同一段字节随便怎么切，事件必须一致（这是「拼回一行」的核心判据）
#[test]
fn sse_chunking_is_equivalent() {
    let text = "event: ANSWER\ndata: {\"text\": \"中文 abc\"}\n\nevent: REASONING\ndata: {\"text\": \"r\"}\n\n";
    let bytes = text.as_bytes();
    let whole = {
        let (e, err) = parse_sse_chunks(&[bytes]);
        assert!(err.is_none());
        e
    };
    for step in 1..=bytes.len() {
        let chunks: Vec<&[u8]> = bytes.chunks(step).collect();
        let (e, err) = parse_sse_chunks(&chunks);
        assert!(err.is_none(), "step={step}");
        assert_eq!(e, whole, "step={step}：切法改变了事件");
    }
}

#[test]
fn fold_matches_ts() {
    let t = table();
    for c in t["folds"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let events: Vec<(String, String)> = c["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| {
                let a = e.as_array().unwrap();
                (
                    a[0].as_str().unwrap().to_owned(),
                    a[1].as_str().unwrap().to_owned(),
                )
            })
            .collect();
        let got = chat_once(&events);
        let want = &c["result"];
        assert_eq!(got.answer, want["answer"].as_str().unwrap(), "{id}：answer");
        assert_eq!(
            got.reasoning,
            want["reasoning"].as_str().unwrap(),
            "{id}：reasoning"
        );
        let want_evs: Vec<String> = want["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_owned())
            .collect();
        assert_eq!(got.events, want_evs, "{id}：events");
    }
}

/// 解析器对象本身：snapshot 反映累积状态，drain 之后清空
#[test]
fn parser_snapshot_and_drain() {
    let mut p = SseParser::new();
    // ⚠️ data 行必须以换行结尾才算「一行」——只喂到内容不算（这是行切分语义本身）
    p.feed(b"event: ANSWER\ndata: {\"text\": \"a\"}\n").unwrap();
    let (ev, data) = p.snapshot();
    assert_eq!(ev.as_deref(), Some("ANSWER"));
    assert_eq!(data, vec!["{\"text\": \"a\"}".to_owned()]);
    p.feed(b"\n").unwrap(); // 空行才触发
    let events = p.drain();
    assert_eq!(events, vec![("answer".to_owned(), "a".to_owned())]);
    assert!(p.drain().is_empty(), "drain 之后必须清空");
    let (ev2, data2) = p.snapshot();
    assert_eq!(ev2, None);
    assert!(data2.is_empty());
}

#[test]
fn table_is_self_consistent() {
    let t = table();
    let m = &t["meta"];
    assert_eq!(
        m["headers"].as_u64().unwrap() as usize,
        t["headers"].as_array().unwrap().len()
    );
    assert_eq!(
        m["bodies"].as_u64().unwrap() as usize,
        t["bodies"].as_array().unwrap().len()
    );
    assert_eq!(
        m["sse"].as_u64().unwrap() as usize,
        t["sse"].as_array().unwrap().len()
    );
    assert_eq!(
        m["folds"].as_u64().unwrap() as usize,
        t["folds"].as_array().unwrap().len()
    );
}
