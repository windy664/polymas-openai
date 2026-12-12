//! 判据：Rust 的 openai 兼容层纯函数必须与 **TS 实现**（生产在跑的那份）逐字节一致。
//!
//! 期望表由 `tools/gen_openai_vectors.mjs` 用 TS 实现产出 ⇒ 期望值独立于被测 Rust 代码。
//! ⚠️ 表里文本一律 UTF-8 hex、字典存 pyDumps 字符串（保插入序）——都是为了让
//!    「字节」成为唯一判准，而不是某一边的格式化偏好。

use polymas::openai::frames::{
    FRAME_ID, FRAME_MODEL, FRAME_OBJECT, STREAM_CHUNK_CHARS, chunk_by_code_points, openai_chunk,
    openai_done, openai_error_frame, openai_finish, openai_tool_call_chunk, openai_usage_chunk,
    to_openai_stream,
};
use polymas::openai::heartbeat::{HbErr, HbEvent, HbParts, Heartbeat};
use polymas::openai::pydump::{py_dump_indent, py_int_num, py_utf8_len};
use polymas::openai::tokens::{
    CHARS_PER_TOKEN, estimate_tokens, estimate_tokens_of, py_round_half_even, usage_for,
};
use polymas::protocol::pyjson::{PyVal, py_dumps, py_loads};
use serde_json::Value;
use std::cell::RefCell;
use std::rc::Rc;

const TABLE: &str = "../tools/fixtures/openai_vectors.json";

fn table() -> Value {
    let raw = std::fs::read_to_string(TABLE).unwrap_or_else(|e| {
        panic!("读不到 {TABLE}：{e}（跑 node tools/gen_openai_vectors.mjs --write）")
    });
    serde_json::from_str(&raw).expect("期望表不是合法 JSON")
}

fn unhex(s: &str) -> Vec<u8> {
    assert!(s.len().is_multiple_of(2), "hex 长度必须是偶数：{s:?}");
    (0..s.len() / 2)
        .map(|i| u8::from_str_radix(&s[i * 2..i * 2 + 2], 16).expect("非法 hex"))
        .collect()
}

fn unhex_str(s: &str) -> String {
    String::from_utf8(unhex(s)).expect("表里的文本不是合法 UTF-8")
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn opt_hex(v: &Value) -> Option<String> {
    v.as_str().map(unhex_str)
}

// ── 常量 ────────────────────────────────────────────────────────────────

#[test]
fn consts_match_ts() {
    let t = table();
    let c = &t["consts"];
    assert_eq!(FRAME_ID, c["FRAME_ID"].as_str().unwrap());
    assert_eq!(FRAME_OBJECT, c["FRAME_OBJECT"].as_str().unwrap());
    assert_eq!(FRAME_MODEL, c["FRAME_MODEL"].as_str().unwrap());
    assert_eq!(
        STREAM_CHUNK_CHARS as u64,
        c["STREAM_CHUNK_CHARS"].as_u64().unwrap()
    );
    assert_eq!(
        CHARS_PER_TOKEN as u64,
        c["CHARS_PER_TOKEN"].as_u64().unwrap()
    );
}

// ── token 估算 ──────────────────────────────────────────────────────────

#[test]
fn tokens_match_ts() {
    let t = table();
    for c in t["tokens"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let text = unhex_str(c["text_hex"].as_str().unwrap());
        assert_eq!(
            estimate_tokens(Some(&text)),
            c["estimate"].as_i64().unwrap(),
            "{id}：estimate_tokens"
        );
        // Python 的 len() 数**码点** ⇒ Rust 必须用 chars().count()
        assert_eq!(
            polymas::openai::tokens::estimate_tokens(None),
            0,
            "{id}：None 是 0"
        );
    }
}

#[test]
fn round_half_even_matches_ts() {
    let t = table();
    for c in t["round"].as_array().unwrap() {
        let n = c["n"].as_f64().unwrap();
        assert_eq!(
            py_round_half_even(n) as i64,
            c["out"].as_i64().unwrap(),
            "round({n})"
        );
    }
    // 两条反向对照：普通四舍五入与银行家舍入在这里**必须**给出不同答案，
    // 否则说明上面那张表根本没验到舍入口径。
    assert_eq!(py_round_half_even(2.5) as i64, 2, "2.5 应当成双");
    assert_ne!(py_round_half_even(2.5) as i64, 3, "不是四舍五入");
}

#[test]
fn tokens_of_matches_ts() {
    let t = table();
    for c in t["tokens_of"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let parts: Vec<Option<String>> = c["parts_hex"]
            .as_array()
            .unwrap()
            .iter()
            .map(opt_hex)
            .collect();
        let refs: Vec<Option<&str>> = parts.iter().map(|p| p.as_deref()).collect();
        assert_eq!(
            estimate_tokens_of(&refs),
            c["sum"].as_i64().unwrap(),
            "{id}：estimate_tokens_of"
        );
    }
}

#[test]
fn usage_matches_ts() {
    let t = table();
    for c in t["usage"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let prompt = opt_hex(&c["prompt_hex"]);
        let completion = opt_hex(&c["completion_hex"]);
        let d = usage_for(prompt.as_deref(), completion.as_deref());
        // ⚠️ 键序是契约 ⇒ 必须比 pyDumps 字符串，不能比「解析后的对象」
        assert_eq!(
            py_dumps(&PyVal::Dict(d)).unwrap(),
            c["dump"].as_str().unwrap(),
            "{id}：usage 的键序 / 数字"
        );
    }
}

// ── pydump：indent / int / utf8 ─────────────────────────────────────────

#[test]
fn dump_indent_matches_ts() {
    let t = table();
    for c in t["indent"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let v = py_loads(c["json"].as_str().unwrap()).expect("表里的值应当能 py_loads");
        let indent = c["indent"].as_u64().unwrap() as usize;
        let got = py_dump_indent(&v, indent).unwrap();
        assert_eq!(
            hex(got.as_bytes()),
            c["out_hex"].as_str().unwrap(),
            "{id}：indent={indent} 的字节"
        );
    }
}

#[test]
fn dump_indent_leaf_is_identical_to_py_dumps() {
    // 交叉检查（TS 版也有一条）：indent 版与紧凑版的差别**只在**容器分隔符，
    // 叶子值必须逐字节相同 —— 否则等于两份序列化器在漂移。
    for leaf in [
        PyVal::None,
        PyVal::Bool(true),
        PyVal::Bool(false),
        PyVal::Str("a\"b\\c\n你😀".to_owned()),
        PyVal::Num(polymas::protocol::pyjson::PyNum::new("1.5")),
        PyVal::Num(polymas::protocol::pyjson::PyNum::new("-0.0")),
        PyVal::Num(polymas::protocol::pyjson::PyNum::new(
            "123456789012345678901234567890",
        )),
        PyVal::Num(polymas::protocol::pyjson::PyNum::new("1e+16")),
    ] {
        let a = py_dumps(&leaf).unwrap();
        let b = py_dump_indent(&leaf, 4).unwrap();
        assert_eq!(a, b, "叶子值两种序列化应当相同：{a}");
    }
    // 空容器不换行（Python 的行为），这是 indent 版最容易被写错的一处
    assert_eq!(
        py_dump_indent(&PyVal::List(Vec::new()), 4).unwrap(),
        "[]",
        "空 list"
    );
    assert_eq!(
        py_dump_indent(&PyVal::Dict(polymas::protocol::pyjson::PyDict::new()), 4).unwrap(),
        "{}",
        "空 dict"
    );
}

#[test]
fn int_num_matches_ts() {
    let t = table();
    for c in t["int_num"].as_array().unwrap() {
        let n = c["n"].as_f64().unwrap();
        assert_eq!(
            py_int_num(n),
            c["out"].as_i64().unwrap(),
            "int({n})：必须截断向零（不是 floor）"
        );
    }
    // 负数的方向性：int(-1.9) == -1，floor(-1.9) == -2
    assert_eq!(py_int_num(-1.9), -1, "向零截断");
    assert_ne!(py_int_num(-1.9), -2, "不是 floor");
}

#[test]
fn utf8_len_matches_ts() {
    let t = table();
    for c in t["utf8"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let text = unhex_str(c["text_hex"].as_str().unwrap());
        assert_eq!(
            py_utf8_len(&text),
            c["len"].as_u64().unwrap() as usize,
            "{id}：UTF-8 字节数"
        );
    }
}

// ── 响应帧 ──────────────────────────────────────────────────────────────

fn frame_bytes_of(c: &Value) -> Vec<u8> {
    let kind = c["kind"].as_str().unwrap();
    let a = &c["args"];
    let created = c["created"].as_f64().unwrap();
    match kind {
        "chunk" => openai_chunk(
            &unhex_str(a["piece_hex"].as_str().unwrap()),
            a["reasoning"].as_bool().unwrap(),
            created,
        ),
        "done" => openai_done(created),
        "finish" => openai_finish(a["reason"].as_str().unwrap(), created),
        "usage" => {
            let usage = py_loads(a["usage"].as_str().unwrap()).expect("usage 应当能 py_loads");
            openai_usage_chunk(&usage, created)
        }
        "tool_call" => openai_tool_call_chunk(
            a["index"].as_i64().unwrap(),
            a["call_id"].as_str().unwrap(),
            a["name"].as_str().unwrap(),
            a["args"].as_str().unwrap(),
            created,
        ),
        other => panic!("未知的帧类型：{other}"),
    }
}

#[test]
fn frames_match_ts_byte_for_byte() {
    let t = table();
    for c in t["frames"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        assert_eq!(
            hex(&frame_bytes_of(c)),
            c["hex"].as_str().unwrap(),
            "{id}：帧的字节"
        );
        // 每一帧都必须以 "data: " 开头、以两个换行结束（SSE 的形状）
        let bytes = frame_bytes_of(c);
        assert!(bytes.starts_with(b"data: "), "{id}：SSE 前缀");
        assert!(bytes.ends_with(b"\n\n"), "{id}：SSE 结尾");
    }
}

#[test]
fn streams_match_ts_byte_for_byte() {
    let t = table();
    for c in t["streams"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let answer = unhex_str(c["answer_hex"].as_str().unwrap());
        let created = 1797071820.62_f64;
        // ① 切块（Python re.findall(r"[\s\S]{1,40}")：按码点、含换行）
        let chunks = chunk_by_code_points(&answer, STREAM_CHUNK_CHARS);
        let want_chunks: Vec<String> = c["chunks"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| unhex_str(x.as_str().unwrap()))
            .collect();
        assert_eq!(chunks, want_chunks, "{id}：切块");
        // ② 整条流
        let frames = to_openai_stream(&answer, created);
        let want: Vec<String> = c["frames_hex"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_str().unwrap().to_owned())
            .collect();
        let got: Vec<String> = frames.iter().map(|f| hex(f)).collect();
        assert_eq!(got, want, "{id}：整条流的帧");
        // ③ 最后两帧恒为 done + [DONE]
        assert!(frames.len() >= 2, "{id}：至少 done + [DONE]");
        assert_eq!(
            frames.last().unwrap(),
            b"data: [DONE]\n\n",
            "{id}：结尾哨兵"
        );
    }
}

#[test]
fn empty_answer_still_emits_one_chunk() {
    // Python: `re.findall(...) or [answer]` ⇒ 空串退化成 [""]，仍然是「1 个 content 帧」
    let frames = to_openai_stream("", 1797071820.62);
    assert_eq!(frames.len(), 3, "空串 ⇒ content + done + [DONE]");
    let first = String::from_utf8(frames[0].clone()).unwrap();
    assert!(
        first.contains("\"content\": \"\""),
        "空 content 帧：{first}"
    );
}

#[test]
fn error_frames_match_ts() {
    let t = table();
    for c in t["errors"].as_array().unwrap() {
        let code = c["code"].as_str().unwrap();
        let message = c["message"].as_str().unwrap();
        assert_eq!(
            hex(&openai_error_frame(code, message)),
            c["hex"].as_str().unwrap(),
            "error 帧 {code}"
        );
    }
    // ⚠️ JS 的 JSON.stringify 不带空格 ⇒ 这里必须用紧凑分隔符
    let one = String::from_utf8(openai_error_frame("401", "上游返回 401")).unwrap();
    assert!(!one.contains("\": "), "不许有空格分隔：{one}");
    assert!(
        one.contains("\"type\":\"upstream_error\""),
        "类型字段：{one}"
    );
}

// ── 心跳 ────────────────────────────────────────────────────────────────

/// 表里的队列事件（`Timeout` ⇒ 这一次 `q.get` 超时 = Python 的 queue.Empty）
///
/// ⚠️ 不能直接用 `HbEvent`：它装着 `Box<dyn Error>`，不是 `Clone`，
///    而闭包与闭包之间要共享同一份脚本。
#[derive(Clone, Debug)]
enum Ev {
    Item(String),
    Err(String),
    Eof,
    Timeout,
}

fn events_of(c: &Value) -> Vec<Ev> {
    c["events"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| {
            if e.is_null() {
                return Ev::Timeout;
            }
            match e["k"].as_str().unwrap() {
                "i" => Ev::Item(unhex_str(e["v"].as_str().unwrap())),
                "e" => Ev::Err(e["v"].as_str().unwrap().to_owned()),
                "eof" => Ev::Eof,
                other => panic!("未知事件 {other}"),
            }
        })
        .collect()
}

#[test]
fn heartbeat_matches_ts() {
    let t = table();
    for c in t["heartbeat"].as_array().unwrap() {
        let id = c["id"].as_str().unwrap();
        let interval = c["interval"].as_f64().unwrap();
        let direct_items: Option<Vec<String>> = c["direct_hex"].as_array().map(|a| {
            a.iter()
                .map(|x| unhex_str(x.as_str().unwrap()))
                .collect::<Vec<_>>()
        });
        let direct_err = c["direct_error"].as_str().map(|s| s.to_owned());
        let evs = events_of(c);
        let clock_seq: Vec<f64> = c["clock"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_f64().unwrap())
            .collect();

        // 共享的观测点（闭包所有权都靠 Rc 转交，测试结尾统一比对）
        let clock_calls = Rc::new(RefCell::new(Vec::<f64>::new()));
        let hb_fires = Rc::new(RefCell::new(Vec::<f64>::new()));
        let poll_args = Rc::new(RefCell::new(Vec::<f64>::new()));

        // 假时钟：用完后停在最后一个值（与 TS 的 fixture 同一条规则）
        let now = {
            let clock_calls = clock_calls.clone();
            let ci = Rc::new(RefCell::new(0usize));
            move || -> f64 {
                let i = *ci.borrow();
                *ci.borrow_mut() = i + 1;
                let v = clock_seq[i.min(clock_seq.len() - 1)];
                clock_calls.borrow_mut().push(v);
                v
            }
        };

        // 直通分支：如果这个用例是队列驱动的，一碰就 panic（反向证明没走直通）
        let direct = {
            let di = Rc::new(RefCell::new(0usize));
            let items = direct_items.clone();
            let derr = direct_err.clone();
            move || -> Result<Option<String>, HbErr> {
                let items = items.clone().expect("interval<=0 的用例必须给 direct 输入");
                let i = *di.borrow();
                *di.borrow_mut() = i + 1;
                if i < items.len() {
                    return Ok(Some(items[i].clone()));
                }
                if let Some(m) = &derr {
                    return Err(Box::<dyn std::error::Error + Send + Sync>::from(m.clone()));
                }
                Ok(None)
            }
        };

        // 队列分支：同理，直通用例一碰就 panic
        let queue = {
            let qi = Rc::new(RefCell::new(0usize));
            let evs = evs.clone();
            let polls = poll_args.clone();
            move |poll: f64| -> Option<HbEvent<String>> {
                if direct_items.is_some() && interval <= 0.0 {
                    panic!("interval<=0 时**不许**碰队列");
                }
                polls.borrow_mut().push(poll);
                let i = *qi.borrow();
                *qi.borrow_mut() = i + 1;
                if i >= evs.len() {
                    return None;
                }
                match evs[i].clone() {
                    Ev::Timeout => None,
                    Ev::Item(s) => Some(HbEvent::Item(s)),
                    Ev::Err(m) => Some(HbEvent::Err(
                        Box::<dyn std::error::Error + Send + Sync>::from(m),
                    )),
                    Ev::Eof => Some(HbEvent::Eof),
                }
            }
        };

        let on_hb: Option<Box<dyn FnMut()>> = if c["on_heartbeat"].as_bool().unwrap() {
            let hb_fires = hb_fires.clone();
            let clock_calls = clock_calls.clone();
            Some(Box::new(move || {
                let at = clock_calls.borrow().last().copied().unwrap_or(f64::NAN);
                hb_fires.borrow_mut().push(at);
            }))
        } else {
            None
        };

        let mut hb = Heartbeat::new(
            HbParts {
                direct: Box::new(direct),
                queue: Box::new(queue),
            },
            on_hb,
            interval,
            Box::new(now),
        );
        if let Some(p) = c["poll"].as_f64() {
            hb = hb.with_poll(p);
        }

        let mut yields: Vec<String> = Vec::new();
        let mut thrown: Option<String> = None;
        // ⚠️ 看门狗：实现写坏时不能把 cargo test 挂死在这儿
        for _ in 0..10_000 {
            match hb.next_item() {
                Ok(Some(v)) => yields.push(v),
                Ok(None) => break,
                Err(e) => {
                    thrown = Some(e.to_string());
                    break;
                }
            }
        }
        assert!(yields.len() < 10_000, "{id}：疑似死循环");

        let want_yields: Vec<String> = c["yields_hex"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| unhex_str(x.as_str().unwrap()))
            .collect();
        assert_eq!(yields, want_yields, "{id}：产出的 item");
        assert_eq!(
            thrown,
            c["error"].as_str().map(|s| s.to_owned()),
            "{id}：异常必须原样抛出"
        );
        assert_eq!(
            hb_fires.borrow().len() as u64,
            c["hb_count"].as_u64().unwrap(),
            "{id}：心跳次数"
        );
        // ⭐ 调了多少次 now()、每次拿到什么值，都必须与 TS 完全一致
        //    （这条钉住了「interval<=0 时一次都不取时钟」这种细节）
        let want_clock: Vec<f64> = c["clock_calls"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_f64().unwrap())
            .collect();
        assert_eq!(*clock_calls.borrow(), want_clock, "{id}：时钟调用序列");
        let want_polls: Vec<f64> = c["poll_args"]
            .as_array()
            .unwrap()
            .iter()
            .map(|x| x.as_f64().unwrap())
            .collect();
        assert_eq!(*poll_args.borrow(), want_polls, "{id}：poll 参数");
    }
}

#[test]
fn heartbeat_does_not_touch_queue_when_interval_is_zero() {
    // 独立于表的第二条防线：队列闭包直接 panic，直通必须完整跑完
    let items = ["a".to_owned(), "b".to_owned()];
    let mut i = 0usize;
    let got = polymas::openai::heartbeat::collect_with_heartbeat(
        HbParts {
            direct: Box::new(move || {
                let v = items.get(i).cloned();
                i += 1;
                Ok(v)
            }),
            queue: Box::new(|_: f64| -> Option<HbEvent<String>> {
                panic!("interval<=0 时不许碰队列")
            }),
        },
        Some(Box::new(|| panic!("interval<=0 时不许发心跳"))),
        0.0,
        Box::new(|| panic!("interval<=0 时不许取时钟")),
    )
    .expect("不该抛错");
    assert_eq!(got, vec!["a".to_owned(), "b".to_owned()]);
}

// ── 表自洽 ──────────────────────────────────────────────────────────────

#[test]
fn table_is_self_consistent() {
    let t = table();
    let m = &t["meta"];
    for (key, field) in [
        ("tokens", "tokens"),
        ("tokens_of", "tokens_of"),
        ("usage", "usage"),
        ("indent", "indent"),
        ("frames", "frames"),
        ("streams", "streams"),
        ("errors", "errors"),
        ("heartbeat", "heartbeat"),
    ] {
        assert_eq!(
            m[key].as_u64().unwrap() as usize,
            t[field].as_array().unwrap().len(),
            "meta.{key} 与实际条数不符"
        );
    }
    assert!(
        t["heartbeat"]
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c["interval"].as_f64().unwrap() <= 0.0),
        "表里必须至少有一条 interval<=0 的用例"
    );
    assert!(
        t["heartbeat"]
            .as_array()
            .unwrap()
            .iter()
            .any(|c| c["error"].is_string()),
        "表里必须至少有一条异常透传用例"
    );
}
